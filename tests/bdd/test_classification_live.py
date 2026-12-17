"""features/02_classification.feature, the `@live` scenario "Robustness on Bitext variations".

Marked `live`: `make check` deselects it (`-m "not live"`), and plain pytest skips it unless
`--live` / RUN_LIVE=1 (tests/conftest.py). Run as `pytest -m live --live`, the steps REPLAY the
committed Bitext TEST-sample cassettes through suite `bitext-test` (no network, no model,
no ledger) and assert the threshold named in the scenario. Recording them is
`make test-live SUITE=bitext-test`.
"""

from __future__ import annotations

import asyncio
import importlib
from typing import Any

import pytest
from pytest_bdd import given, parsers, scenario, then, when

from agent.classification import IntentId
from agent.llm.cassette import CassetteStore
from common.config import Settings
from fakes.eval_support import BITEXT_DIR, CASSETTE_ROOT, TEST_PATH, bitext_test_rows

FEATURE = "02_classification.feature"

pytestmark = pytest.mark.live


@scenario(FEATURE, "Robustness on Bitext variations")
def test_robustness_on_bitext_variations() -> None: ...


def _settings() -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
    )


@given(
    "the Bitext robustness slice mapped to Harborline intents",
    target_fixture="bitext_slice",
)
def _slice() -> list[dict[str, Any]]:
    assert TEST_PATH == BITEXT_DIR / "test.jsonl"  # the threshold applies to the TEST sample only
    rows = bitext_test_rows()
    assert rows, "evals/bitext/test.jsonl is empty"
    assert all(r["id"].startswith("bt-") for r in rows), "not the dev sample"
    assert {r["expected"] for r in rows} <= {i.value for i in IntentId}
    return rows


@when(
    "each utterance is classified with the production model",
    target_fixture="bitext_report",
)
def _classify(bitext_slice: list[dict[str, Any]]) -> Any:
    run = importlib.import_module("evals.run")
    report = asyncio.run(
        run.run_suite(
            run.SUITES["bitext-test"],
            mode="replay",  # recording is `make test-live SUITE=bitext-test`, never pytest
            store=CassetteStore(CASSETTE_ROOT),
            model_id=_settings().model_fast,
        )
    )
    assert report.cases == len(bitext_slice)
    assert report.misses == [], (
        f"re-record with: make test-live SUITE=bitext-test ({report.misses[:5]})"
    )
    return report


@then(parsers.re(r"mapped-intent accuracy is at least (?P<threshold>[0-9]*\.?[0-9]+)"))
def _accuracy(bitext_report: Any, threshold: str) -> None:
    assert float(threshold) == 0.85  # the number the scenario names
    accuracy = bitext_report.metrics["accuracy"]
    assert accuracy >= float(threshold), f"accuracy {accuracy:.3f} < {threshold}"
