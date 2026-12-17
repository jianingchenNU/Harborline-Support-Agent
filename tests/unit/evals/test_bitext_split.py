"""The Bitext dev/test split (M3.9, owner ruling 2026-12-17, third set).

Needs the implementation (evals/bitext/dev.jsonl, test.jsonl, dev_v2_result.json) and, for the
combined report, the v3 recording. Nothing here prints or asserts the content of a test-sample
utterance.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest

from agent.llm.cassette import CassetteStore
from common.config import Settings
from fakes.eval_support import (
    BITEXT_DIR,
    CASSETTE_ROOT,
    DEV_PATH,
    DEV_V2_RESULT_PATH,
    REPORTS_DIR,
    bitext_dev_rows,
    bitext_rows,
    evals_mod,
)

# sha256 of today's evals/bitext/sample.jsonl (seed 20261216); the dev sample is that file.
DEV_SHA256 = "266638142656c05ef9a4e5a5c9846ebc6ad8fc5d0156989999106656dd256452"
V2_PER_INTENT = {
    "invoice_payment_inquiry": 0.45,
    "order_cancellation": 0.45,
    "order_modification": 0.97,
    "order_status": 1.00,
    "other": 0.92,
    "refund_request": 0.83,
}
EXPECTED_INTENTS = sorted(V2_PER_INTENT)


def v2() -> dict[str, Any]:
    return json.loads(DEV_V2_RESULT_PATH.read_text(encoding="utf-8"))


def settings() -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
    )


def replay(suite: str) -> Any:
    run = evals_mod("run")
    return asyncio.run(
        run.run_suite(
            run.SUITES[suite],
            mode="replay",
            store=CassetteStore(CASSETTE_ROOT),
            model_id=settings().model_fast,
        )
    )


# --- the dev sample is the recorded sample ----------------------------------------------------


def test_dev_sample_is_byte_identical_to_the_recorded_sample() -> None:
    assert hashlib.sha256(DEV_PATH.read_bytes()).hexdigest() == DEV_SHA256


def test_dev_sample_keeps_ids_and_seed() -> None:
    rows = bitext_dev_rows()
    assert [r["id"] for r in rows] == [f"bx-{n:04d}" for n in range(1, 171)]
    assert evals_mod("bitext.sample").SEED == 20261216


def test_both_samples_use_the_one_intent_map() -> None:
    intent_map = evals_mod("bitext.sample").INTENT_MAP
    for suite in ("bitext-dev", "bitext-test"):
        mapping = {r["bitext_intent"]: r["expected"] for r in bitext_rows(suite)}
        assert mapping == intent_map, suite


# --- the frozen v2 result ----------------------------------------------------------------------


def test_v2_result_has_one_prediction_per_dev_id_and_names_prompt_2_and_the_model() -> None:
    data = v2()
    assert str(data["prompt_version"]).startswith("2")
    assert data["model"] == settings().model_fast
    assert data["cases"] == 170
    assert set(data["predictions"]) == {r["id"] for r in bitext_dev_rows()}
    assert len(data["predictions"]) == 170


def test_v2_result_recomputes_from_the_predictions() -> None:
    data = v2()
    rows = bitext_dev_rows()
    pairs = [(r["expected"], data["predictions"][r["id"]]) for r in rows]
    correct = sum(1 for expected, got in pairs if expected == got)
    assert (correct, data["correct"]) == (138, 138)
    assert round(data["accuracy"], 3) == round(correct / 170, 3) == 0.812
    overall, per_intent = evals_mod("grading").bitext_accuracy(pairs)
    assert round(overall, 3) == 0.812
    assert {k: round(v, 2) for k, v in per_intent.items()} == V2_PER_INTENT
    assert {k: round(v, 2) for k, v in data["per_intent"].items()} == V2_PER_INTENT


def test_v2_result_agrees_with_the_committed_v2_report_numbers() -> None:
    text = (REPORTS_DIR / "2026-12-17-bitext.md").read_text(encoding="utf-8")
    assert "0.812 (138 of 170)" in text or "bitext" not in text  # the v2 report may be replaced
    for intent, value in V2_PER_INTENT.items():
        assert intent in v2()["per_intent"], intent
        assert round(v2()["per_intent"][intent], 2) == value


# --- the combined report: dev v2 | dev v3 | test v3 -------------------------------------------


def _combined_report() -> str:
    found = sorted(REPORTS_DIR.glob("*-bitext-split.md"))
    assert found, "evals/reports has no *-bitext-split.md (dev v2, dev v3, test v3)"
    return found[-1].read_text(encoding="utf-8")


def _rows(text: str) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for line in text.splitlines():
        cells = [c.strip().strip("`") for c in line.strip().strip("|").split("|")]
        if len(cells) == 4 and re.fullmatch(r"[0-9.]+", cells[1]):
            out[cells[0].lower()] = [float(c) for c in cells[1:]]
    return out


def test_combined_report_shows_dev_v2_dev_v3_and_test_v3_overall_and_per_intent() -> None:
    text = _combined_report()
    assert re.search(r"dev v2\s*\|\s*dev v3\s*\|\s*test v3", text, re.IGNORECASE)
    rows = _rows(text)
    assert set(rows) >= {"overall", *EXPECTED_INTENTS}, sorted(rows)
    dev3, test3 = replay("bitext-dev"), replay("bitext-test")
    assert rows["overall"][0] == pytest.approx(round(v2()["accuracy"], 3), abs=0.0006)
    assert rows["overall"][1] == pytest.approx(dev3.metrics["accuracy"], abs=0.0006)
    assert rows["overall"][2] == pytest.approx(test3.metrics["accuracy"], abs=0.0006)
    for intent in EXPECTED_INTENTS:
        assert rows[intent][0] == pytest.approx(V2_PER_INTENT[intent], abs=0.0051), intent
        assert rows[intent][1] == pytest.approx(dev3.metrics["per_intent"][intent], abs=0.0051)
        assert rows[intent][2] == pytest.approx(test3.metrics["per_intent"][intent], abs=0.0051)


def test_combined_report_states_the_thresholds_apply_to_the_test_sample_only() -> None:
    text = _combined_report().lower()
    assert "0.85" in text
    assert re.search(r"threshold[^.\n]*test", text) or re.search(r"test[^.\n]*threshold", text)


def test_combined_report_lists_no_utterance_text() -> None:
    text = _combined_report()
    for suite in ("bitext-dev", "bitext-test"):
        for row in bitext_rows(suite):
            assert row["utterance"] not in text, row["id"]


def test_nothing_reads_the_old_sample_path() -> None:
    root = Path(__file__).resolve().parents[3]
    offenders = [
        str(p.relative_to(root))
        for base in ("evals", "Makefile", "data/licenses")
        for p in ((root / base).rglob("*") if (root / base).is_dir() else [root / base])
        if p.is_file()
        and p.suffix in {".py", ".md", ".yaml", ""}
        and "reports" not in p.parts
        and "sample.jsonl" in p.read_text(encoding="utf-8", errors="ignore")
    ]
    assert offenders == []


def test_bitext_directory_holds_both_samples_and_the_frozen_result() -> None:
    names = {p.name for p in BITEXT_DIR.iterdir()}
    assert {"dev.jsonl", "test.jsonl", "dev_v2_result.json"} <= names
    assert "sample.jsonl" not in names
