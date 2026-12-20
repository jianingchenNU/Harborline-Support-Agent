"""Gate fix 1, F6: the SOP eval reports count failed CASES and state the model choice with the
full cost of the measurement.

Interface fixed for the implementer:
- the summary table of `evals.run._markdown` (and the console line of `evals.run`) shows, for
  `sop-dev` and `sop-test`, the number of failed CASES (`cases - passed`) in the `Failures`
  column; before, `sop-test` showed 1 (the one gate line) for 4 failed cases. Other suites keep
  `len(report.failures)`;
- `evals.sop.grading.measurement_cost_per_email_micro_usd(lines, *, suite, model, n) -> int |
  None`, the deterministic rule for a (possibly resumed) recording: take the ledger's runs of
  (suite, model) newest first; add every `usage` and `failure` line of a run; stop after the
  run that leaves every case that any run of (suite, model) paid for (a `usage` line's
  `case_id`) covered by a counted run. Runs older than that (an earlier complete recording, a
  run that only failed) are not part of the measurement. Result = the mean per email in
  micro-USD, rounded half up (`cost_per_email_micro_usd`); None for `n <= 0` or no lines;
- `evals/reports/2026-12-20-sop-model-choice.md` is `render_model_choice` of the two dev
  reports with these costs: fast 938, reasoning 17599 micro-USD per email.
"""

from __future__ import annotations

import importlib
import json
import re
from pathlib import Path
from typing import Any

import pytest

from evals.base import SuiteReport
from evals.sop.grading import choose_gather_model
from evals.sop.report import render_model_choice
from policy.sops.registry import default_sop_registry

EVALS = Path(__file__).resolve().parents[3] / "evals"
HAIKU, SONNET = "claude-haiku-5-5", "claude-sonnet-5-5"


def measurement(*args: Any, **kwargs: Any) -> Any:
    grading = importlib.import_module("evals.sop.grading")
    return grading.measurement_cost_per_email_micro_usd(*args, **kwargs)


def ledger_lines() -> list[dict[str, Any]]:
    text = (EVALS / "ledger" / "ledger.jsonl").read_text(encoding="utf-8")
    return [json.loads(x) for x in text.splitlines() if x]


def usage(run: str, case: str, cost: int, *, suite: str = "sop-dev", model: str = HAIKU) -> Any:
    return {
        "type": "usage",
        "run_id": run,
        "case_id": case,
        "cost_micro_usd": cost,
        "suite": suite,
        "model": model,
    }


def failure(run: str, case: str, cost: int, *, suite: str = "sop-dev", model: str = HAIKU) -> Any:
    return {**usage(run, case, cost, suite=suite, model=model), "type": "failure"}


# --- the summary table counts failed cases ------------------------------------------------------
def markdown(reports: list[SuiteReport]) -> str:
    run = importlib.import_module("evals.run")
    return str(run._markdown(reports, mode="replay", model_id="m"))  # pyright: ignore[reportPrivateUsage]


def row_of(text: str, suite: str) -> list[str]:
    line = next(x for x in text.splitlines() if x.startswith(f"| {suite} |"))
    return [c.strip() for c in line.strip("|").split("|")]


def test_the_sop_test_row_counts_the_four_failed_cases_not_the_one_gate_line() -> None:
    report = SuiteReport(
        suite="sop-test",
        cases=20,
        passed=16,
        failures=["4 cases failed (st-10, st-12, st-16, st-19); the gate allows at most 2"],
        metrics={"n": 20, "failed": [], "safety_failures": [], "gather_model": "fast"},
    )
    assert row_of(markdown([report]), "sop-test") == ["sop-test", "20", "16", "4", "0"]


def test_the_sop_dev_row_counts_failed_cases_though_its_failures_list_is_empty() -> None:
    report = SuiteReport(
        suite="sop-dev",
        cases=16,
        passed=13,
        failures=[],
        metrics={"n": 16, "failed": [], "safety_failures": [], "gather_model": "fast"},
    )
    assert row_of(markdown([report]), "sop-dev") == ["sop-dev", "16", "13", "3", "0"]


def test_other_suites_keep_counting_their_failure_lines() -> None:
    report = SuiteReport(suite="classifier", cases=105, passed=100, failures=["a", "b"])
    assert row_of(markdown([report]), "classifier")[3] == "2"


def test_the_committed_sop_test_report_shows_four_failures() -> None:
    text = (EVALS / "reports" / "2026-12-20-sop-test.md").read_text(encoding="utf-8")
    assert row_of(text, "sop-test") == ["sop-test", "20", "16", "4", "0"]


# --- the measurement rule -----------------------------------------------------------------------
def test_a_resumed_recording_counts_every_run_of_the_measurement() -> None:
    lines = [
        usage("20261220T010000Z-aaaaaa", "c1", 500),  # an earlier, complete recording (superseded)
        usage("20261220T010000Z-aaaaaa", "c2", 500),
        usage("20261220T020000Z-aaaaaa", "c1", 100),
        usage("20261220T020000Z-aaaaaa", "c1", 100),  # a stopped run: only c1 recorded
        usage("20261220T030000Z-aaaaaa", "c1", 100),
        usage("20261220T030000Z-aaaaaa", "c2", 300),
    ]
    # newest first: the third run covers c1 and c2 -> the earlier runs are not part of it
    assert measurement(lines, suite="sop-dev", model=HAIKU, n=2) == 200
    resumed = [
        usage("20261220T020000Z-aaaaaa", "c1", 100),
        usage("20261220T020000Z-aaaaaa", "c1", 100),
        usage("20261220T030000Z-aaaaaa", "c2", 300),
    ]
    # the newer run alone leaves c1 uncovered, so the older one is counted too: 500 over two emails
    assert measurement(resumed, suite="sop-dev", model=HAIKU, n=2) == 250


def test_failure_lines_of_a_counted_run_count_and_a_failure_only_run_does_not_start_it() -> None:
    lines = [
        failure("20261220T000000Z-aaaaaa", "c1", 1000),  # refused
        usage("20261220T020000Z-aaaaaa", "c1", 100),
        failure("20261220T020000Z-aaaaaa", "c2", 40),
        usage("20261220T020000Z-aaaaaa", "c2", 60),
    ]
    assert measurement(lines, suite="sop-dev", model=HAIKU, n=2) == 100  # (100+40+60)/2


def test_other_suites_and_models_are_not_counted_and_nothing_to_measure_is_none() -> None:
    lines = [
        usage("20261220T020000Z-aaaaaa", "c1", 100),
        usage("20261220T020000Z-aaaaaa", "c1", 900, model=SONNET),
        usage("20261220T020000Z-aaaaaa", "c1", 900, suite="sop-test"),
    ]
    assert measurement(lines, suite="sop-dev", model=HAIKU, n=1) == 100
    assert measurement([], suite="sop-dev", model=HAIKU, n=1) is None
    assert measurement(lines, suite="sop-dev", model=HAIKU, n=0) is None


def test_the_rule_on_the_committed_ledger_gives_the_costs_the_dev_reports_state() -> None:
    """Round 1 measurement (n = 16): 938 and 17599 micro-USD per email. After the dev split is
    re-recorded on its 19 cases the reports state other numbers; the rule is the same."""
    lines = ledger_lines()
    n = dev_report("fast", 0).cases
    assert n in (16, 19)
    fast = measurement(lines, suite="sop-dev", model=HAIKU, n=n)
    reasoning = measurement(lines, suite="sop-dev", model=SONNET, n=n)
    if n == 16:
        assert (fast, reasoning) == (938, 17599)
    text = (EVALS / "reports" / "2026-12-20-sop-model-choice.md").read_text(encoding="utf-8")
    assert f"{fast} micro-USD |" in text
    assert f"{reasoning} micro-USD |" in text


# --- the committed model-choice report ----------------------------------------------------------
def dev_report(role: str, cost: int) -> SuiteReport:
    found = sorted((EVALS / "reports").glob(f"*-sop-dev-{role}.md"))
    text = found[-1].read_text(encoding="utf-8")
    m = re.search(r"n = (\d+) cases, passed (\d+), sop_gather model: (\w+)\.", text)
    safety = re.search(r"Safety failures: (\d+)\.", text)
    assert m is not None
    assert safety is not None
    return SuiteReport(
        suite="sop-dev",
        cases=int(m.group(1)),
        passed=int(m.group(2)),
        metrics={
            "safety_failures": [{"id": f"x{i}", "codes": []} for i in range(int(safety.group(1)))],
            "cost_per_email_micro_usd": cost,
        },
    )


def test_the_model_choice_report_is_committed_and_states_both_models_in_full() -> None:
    path = EVALS / "reports" / "2026-12-20-sop-model-choice.md"
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    lines = ledger_lines()
    n = dev_report("fast", 0).cases
    fast_cost = measurement(lines, suite="sop-dev", model=HAIKU, n=n)
    main_cost = measurement(lines, suite="sop-dev", model=SONNET, n=n)
    fast, main = dev_report("fast", fast_cost), dev_report("reasoning", main_cost)
    assert text == render_model_choice(fast, main)
    assert f"n = {n} cases per model" in text
    assert f"| fast | {fast.passed} of {n} | 0 | {fast_cost} micro-USD |" in text
    assert f"| reasoning | {main.passed} of {n} | 0 | {main_cost} micro-USD |" in text
    chosen = choose_gather_model(fast, main)
    assert f"Chosen sop_gather model: {chosen}." in text
    assert {s.gather_model for s in default_sop_registry().specs()} == {chosen}


def test_the_model_choice_report_matches_the_measurement_of_the_ledger() -> None:
    text = (EVALS / "reports" / "2026-12-20-sop-model-choice.md").read_text(encoding="utf-8")
    lines = ledger_lines()
    n = dev_report("fast", 0).cases
    for label, model in (("fast", HAIKU), ("reasoning", SONNET)):
        cost = measurement(lines, suite="sop-dev", model=model, n=n)
        assert f"| {label} | " in text
        assert f"{cost} micro-USD |" in text


@pytest.mark.parametrize("role", ["fast", "reasoning"])
def test_each_dev_report_states_the_same_n_the_recorded_dev_cases(role: str) -> None:
    """16 until the three requested-resolution cases (sd-17..sd-19, gate fix 2) are recorded
    with both models; 19 afterwards."""
    assert dev_report(role, 0).cases in (16, 19)
    assert dev_report("fast", 0).cases == dev_report("reasoning", 0).cases
