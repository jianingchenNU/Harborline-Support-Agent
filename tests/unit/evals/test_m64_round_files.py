# ruff: noqa: E501, PT018
"""M6.4 dev round 3: the replay compares with the latest round, and a round's report never
overwrites another round's.

Selection (`fakes.m64_env.latest_results`): the latest date, within it the highest round by
number (`-r10` after `-r9`); `<date>-<suite>.json` is round 1; another suite's files (also
`reply-dev` vs `reply-test`) never match.

Report path: `evals.reporting.report_path(reports_dir, date, suite, round_no=1)` follows
`result_path` (`-r<n>` from round 2), and when `evals.run` records an M6.4 suite with `--report
PATH` the report is written beside PATH under the stem of the results file written for that round
(round 2 -> `<date>-<suite>-r2.md`), so `make test-live` never overwrites round 1.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from common.config import Settings
from fakes.fake_chat_model import FakeChatModel
from fakes.m64_env import REPO, evals_module, latest_results

run: Any = evals_module("run")
SUITE = "reply-dev"


def touch(d: Path, *names: str) -> None:
    for n in names:
        (d / n).write_text("{}", encoding="utf-8")


def test_the_latest_round_of_the_latest_date_is_chosen(tmp_path: Path) -> None:
    touch(
        tmp_path,
        "2026-12-21-reply-dev.json",
        "2026-12-21-reply-dev-r2.json",
        "2026-12-21-reply-dev-r10.json",
        "2026-12-21-reply-dev-r9.json",
        "2026-12-20-reply-dev-r12.json",
        "2026-12-21-reply-test.json",
        "2026-12-22-reply-test-r3.json",
    )
    assert latest_results(tmp_path, "reply-dev").name == "2026-12-21-reply-dev-r10.json"
    assert latest_results(tmp_path, "reply-test").name == "2026-12-22-reply-test-r3.json"


def test_round_one_is_the_plain_name_and_a_later_date_wins_over_a_higher_round(
    tmp_path: Path,
) -> None:
    touch(tmp_path, "2026-12-21-reply-dev-r3.json", "2026-12-22-reply-dev.json")
    assert latest_results(tmp_path, "reply-dev").name == "2026-12-22-reply-dev.json"


def test_no_file_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="reply-dev"):
        latest_results(tmp_path, "reply-dev")


@given(rounds=st.sets(st.integers(1, 40), min_size=1, max_size=8))
def test_property_the_highest_round_number_wins(
    tmp_path_factory: pytest.TempPathFactory, rounds: set[int]
) -> None:
    d = tmp_path_factory.mktemp("r")
    touch(d, *(f"2026-12-21-reply-dev{'' if n == 1 else f'-r{n}'}.json" for n in rounds))
    want = max(rounds)
    assert (
        latest_results(d, "reply-dev").name
        == f"2026-12-21-reply-dev{'' if want == 1 else f'-r{want}'}.json"
    )


def test_the_replay_test_uses_the_selection_helper() -> None:
    source = (REPO / "tests" / "integration" / "test_m64_eval_replay.py").read_text(
        encoding="utf-8"
    )
    assert "latest_results(" in source and 'glob(f"????-??-??-{suite}.json")' not in source


# --- the report path -----------------------------------------------------------------------------------
def test_the_report_path_follows_the_round() -> None:
    rp = evals_module("reporting").report_path
    d = Path("evals/reports")
    assert rp(d, "2026-12-21", SUITE) == d / "2026-12-21-reply-dev.md"
    assert rp(d, "2026-12-21", SUITE, 1) == d / "2026-12-21-reply-dev.md"
    assert rp(d, "2026-12-21", SUITE, 2) == d / "2026-12-21-reply-dev-r2.md"
    assert rp(d, "2026-12-21", SUITE, 11) == d / "2026-12-21-reply-dev-r11.md"


def make_settings() -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
        anthropic_api_key="not-a-real-key",
    )


def test_recording_a_second_round_writes_a_second_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results = tmp_path / "results"
    results.mkdir()
    reports = tmp_path / "reports"

    async def fake_run(model: Any, **_k: Any) -> Any:
        return run.SuiteReport(suite=SUITE, cases=0, passed=0, failures=[], misses=[])

    monkeypatch.setattr(run.SUITES[SUITE], "run", fake_run)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    def record() -> int:
        return run.main(
            ["--suite", SUITE, "--record", "--report", str(reports / "2026-12-21-reply-dev.md")],
            settings=make_settings(),
            cassette_root=tmp_path / "c",
            ledger_path=tmp_path / "ledger.jsonl",
            inner_factory=lambda *a, **k: FakeChatModel(responses=[]),
            results_dir=results,
        )

    assert record() == 0
    (first_json,) = sorted(results.glob("*.json"))
    first_report = next(iter(reports.glob("*.md")))
    assert first_report.stem == first_json.stem, "round 1 report beside round 1 results"
    before = first_report.read_text(encoding="utf-8")
    assert record() == 0
    jsons = sorted(results.glob("*.json"), key=lambda p: ("-r" in p.stem, p.stem))
    assert len(jsons) == 2 and jsons[1].stem.endswith("-r2")
    assert first_report.read_text(encoding="utf-8") == before, "round 1's report was overwritten"
    assert (reports / f"{jsons[1].stem}.md").is_file(), "round 2 has its own report"
    assert len(list(reports.glob("*.md"))) == 2


def test_a_replay_report_keeps_the_path_it_was_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_run(model: Any, **_k: Any) -> Any:
        return run.SuiteReport(suite=SUITE, cases=0, passed=0, failures=[], misses=[])

    monkeypatch.setattr(run.SUITES[SUITE], "run", fake_run)
    target = tmp_path / "out" / "2026-12-21-reply-dev-replay.md"
    rc = run.main(
        ["--suite", SUITE, "--report", str(target)],
        settings=make_settings(),
        cassette_root=tmp_path / "c",
        ledger_path=tmp_path / "ledger.jsonl",
        inner_factory=lambda *a, **k: FakeChatModel(responses=[]),
        results_dir=tmp_path / "results",
    )
    assert rc in (0, 1) and target.is_file()
