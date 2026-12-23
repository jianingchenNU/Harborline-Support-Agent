# ruff: noqa: E501
"""M6.4 dev round 2: a resumed round names every run it took (lead ruling, item 6) and a dev
summary line never says "0 failures" when cases failed.

Rule fixed here: the results document of a recording names, in ledger order, every ledger run of
the same suite after the last committed round that is not named in any committed results file
of the suite, then its own run. The cost line of the report is then the sum of those runs
(`evals.reporting.cost_line` already sums `run_ids`). A run refused at the batch cap (exit 4)
writes no results file; the resumed run names it.

Dev summary line (`evals.run.main` stdout): for the ungated M6.4 dev suites (`reply-dev`,
`kb-e2e-dev`, `guard-dev`) it reads `<suite>: <p>/<n> passed, <k> failed, <m> cassette misses`
(k = n - p); the gated test suites and every other suite keep `<k> failures`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from agent.llm.ledger import BudgetRefused, Usage
from common.config import Settings
from fakes.fake_chat_model import FakeChatModel
from fakes.m64_env import evals_module

run: Any = evals_module("run")
SUITE = "reply-dev"


def make_settings() -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
        anthropic_api_key="not-a-real-key",
    )


class Rig:
    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.results = tmp / "results"
        self.results.mkdir()
        self.ledger_path = tmp / "ledger.jsonl"
        self.cassettes = tmp / "cassettes"
        self.ledgers: list[Any] = []
        self.next_run: Any = None
        self.tmp = tmp
        real = run.Ledger

        def spy(*a: Any, **kw: Any) -> Any:
            ledger = real(*a, **kw)
            self.ledgers.append(ledger)
            return ledger

        monkeypatch.setattr(run, "Ledger", spy)
        monkeypatch.setattr(run.SUITES[SUITE], "run", self._run)
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    async def _run(self, model: Any, **_k: Any) -> Any:
        return await self.next_run(self.ledgers[-1] if self.ledgers else None)

    def call(self, *argv: str) -> int:
        return run.main(
            list(argv),
            settings=make_settings(),
            cassette_root=self.cassettes,
            ledger_path=self.ledger_path,
            inner_factory=lambda *a, **k: FakeChatModel(responses=[]),
            results_dir=self.results,
        )

    def ledger_lines(self) -> list[dict[str, Any]]:
        return [json.loads(x) for x in self.ledger_path.read_text().splitlines() if x]

    def written(self) -> list[dict[str, Any]]:
        def round_of(path: Path) -> int:
            m = re.search(r"-r(\d+)\.json$", path.name)
            return int(m.group(1)) if m else 1

        files = sorted(self.results.glob(f"*-{SUITE}*.json"), key=round_of)
        return [json.loads(p.read_text()) for p in files]


def spend(ledger: Any, cost_input: int = 4000) -> None:
    rid = ledger.reserve(
        model="claude-haiku-5-5",
        input_tokens=cost_input,
        max_output_tokens=1000,
        suite=SUITE,
        case_id="rp-d01",
    )
    ledger.settle(rid, Usage(input_tokens=cost_input, output_tokens=500))


def report_of(suite_doc: dict[str, Any], lines: list[dict[str, Any]]) -> str:
    return evals_module("reply.report").render_report(suite_doc, lines)


def ok_report() -> Any:
    return run.SuiteReport(suite=SUITE, cases=0, passed=0, failures=[], misses=[])


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return Rig(tmp_path, monkeypatch)


async def refused_at_the_cap(ledger: Any) -> Any:
    spend(ledger)
    raise BudgetRefused("run_cap", "the batch cap of this run is reached")


async def completes(ledger: Any) -> Any:
    spend(ledger, 6000)
    return ok_report()


def test_a_resumed_round_names_the_refused_run_and_its_own(rig: Rig) -> None:
    rig.next_run = refused_at_the_cap
    assert rig.call("--suite", SUITE, "--record") == run.EXIT_BUDGET
    assert rig.written() == [], "a refused run writes no results"
    rig.next_run = completes
    assert rig.call("--suite", SUITE, "--record") == 0
    first, second = (ledger.run_id for ledger in rig.ledgers)
    (doc,) = rig.written()
    assert doc["run_ids"] == [first, second]


def test_the_cost_line_of_a_resumed_round_is_the_sum_of_its_runs(rig: Rig) -> None:
    rig.next_run = refused_at_the_cap
    rig.call("--suite", SUITE, "--record")
    rig.next_run = completes
    report = rig.tmp / "report.md"
    rig.call("--suite", SUITE, "--record", "--report", str(report))
    lines = rig.ledger_lines()
    first, second = (ledger.run_id for ledger in rig.ledgers)
    total = sum(
        x["cost_micro_usd"]
        for x in lines
        if x["type"] == "usage" and x["run_id"] in {first, second}
    )
    only_second = sum(
        x["cost_micro_usd"] for x in lines if x["type"] == "usage" and x["run_id"] == second
    )
    assert total > only_second > 0
    text = report.read_text(encoding="utf-8")
    assert f"USD {total / 1_000_000:.4f}" in text, text
    assert f"USD {only_second / 1_000_000:.4f}" not in text


def test_an_earlier_committed_round_is_not_part_of_the_next_one(rig: Rig) -> None:
    """Runs named in a committed results file belong to that round."""
    rig.next_run = completes
    assert rig.call("--suite", SUITE, "--record") == 0
    (round1,) = rig.written()
    (named,) = round1["run_ids"]
    rig.next_run = refused_at_the_cap
    assert rig.call("--suite", SUITE, "--record") == run.EXIT_BUDGET
    rig.next_run = completes
    assert rig.call("--suite", SUITE, "--record") == 0
    docs = rig.written()
    assert len(docs) == 2
    refused, finished = rig.ledgers[1].run_id, rig.ledgers[2].run_id
    assert docs[1]["run_ids"] == [refused, finished]
    assert named not in docs[1]["run_ids"]


def test_a_run_of_another_suite_is_not_named(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    async def other_suite(ledger: Any) -> Any:
        rid = ledger.reserve(
            model="claude-haiku-5-5",
            input_tokens=1000,
            max_output_tokens=100,
            suite="guard-dev",
            case_id="gp-d01",
        )
        ledger.settle(rid, Usage(input_tokens=1000, output_tokens=50))
        raise BudgetRefused("run_cap", "cap")

    rig.next_run = other_suite
    rig.call("--suite", SUITE, "--record")
    rig.next_run = completes
    rig.call("--suite", SUITE, "--record")
    (doc,) = rig.written()
    assert doc["run_ids"] == [rig.ledgers[1].run_id], "a refused run of another suite is not ours"


# --- the dev summary line ---------------------------------------------------------------------------------
def summary_for(
    rig: Rig, report: Any, capsys: pytest.CaptureFixture[str], suite: str = SUITE
) -> str:
    async def answer(_ledger: Any) -> Any:
        return report

    rig.next_run = answer
    rig.call("--suite", suite)
    return capsys.readouterr().out


def dev_report(passed: int, n: int = 10) -> Any:
    failed = [{"id": f"rp-d{i:02d}", "dimensions": ["route"]} for i in range(n - passed)]
    return run.SuiteReport(
        suite=SUITE,
        cases=n,
        passed=passed,
        failures=[],
        metrics={"n": n, "failed": failed, "safety_failures": [], "grades": {}},
    )


def test_the_dev_summary_says_how_many_cases_failed(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    out = summary_for(rig, dev_report(7), capsys)
    assert f"{SUITE}: 7/10 passed, 3 failed, 0 cassette misses" in out
    assert "0 failures" not in out


def test_a_clean_dev_round_says_zero_failed(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    out = summary_for(rig, dev_report(10), capsys)
    assert f"{SUITE}: 10/10 passed, 0 failed, 0 cassette misses" in out


def test_the_failed_count_is_never_hidden_by_an_empty_failure_list(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    for passed in range(0, 11):
        capsys.readouterr()
        out = summary_for(rig, dev_report(passed), capsys)
        assert f"{10 - passed} failed" in out, (passed, out)
        assert not (passed < 10 and "0 failures" in out), (passed, out)
