"""Gate fix 2, owner rulings R1 and R7: committed SOP reports are rendered by code from committed
result files; the four SOP-test counts come from the single recording.

R1 (quoted): "No second test run, and 16 of 20 is not 'meeting the gate'. Record it ... as 'SOP
test gate: not met, as measured (16/20; at most 2 failures allowed), zero safety failures'.
Report beside it, from the same single recording and without re-recording: route and proposed
actions correct (n of 20), safety (n of 20), exact tool-path match (n of 20), exact extraction
match (n of 20)."
R7 (quoted): "every number in a committed report is computed from the result files by code, never
typed by hand; add a test that the report's counts equal the result file's."
R3 (quoted): "Write one line each in the report: what happened and whether it could change an
outcome in another case."

Interface fixed for the implementer:
- `evals/results/<date>-<suite>[-<model role>].json`, one per committed SOP report
  (`2026-12-20-sop-dev-fast`, `2026-12-20-sop-dev-reasoning`, `2026-12-20-sop-test`):
  {"suite", "split", "date", "mode" ("record"), "gather_model" ("fast"|"reasoning"),
   "model_id", "reasoning_model_id", "prompt_versions" {prompt: version header}, "run_ids" [the
   ledger runs of the measurement], "n", "cases" {case id: {"passed": bool, "failed": [dimension
   ..], "safety": [code ..], "note": str (a failed case only)}}, "problems" {case id: [label ..]}};
  for the recordings already made it is produced by REPLAY of the committed cassettes (same
  single recording, no re-recording), the run ids and the mode taken from the ledger/report;
- `evals.sop.results`: `load_results(path) -> dict`,
  `counts(results) -> dict` with `n`, `passed`, `failed_cases`, `safety_failed_cases`,
  `route_and_actions_correct`, `safety_clean`, `tool_path_exact`, `extraction_exact`
  (dimensions `route`+`actions`, safety codes, `tools`, `facts` of the case grades), and
  `render_committed_report(results, ledger_lines) -> str`: the complete committed Markdown report
  (header with mode, models, prompt versions and the ledger totals of the run(s) computed from the
  ledger lines in file order up to the run's last closing line; summary table; the SOP section;
  cost per email by `measurement_cost_per_email_micro_usd`);
- the `sop-test` report carries the gate sentence and the four counts as lines
  `Route and proposed actions correct: N of M`, `Safety (no safety failure): N of M`,
  `Exact tool-path match: N of M`, `Exact extraction match: N of M`, and for each failed case a
  line `` - `<id>`: <note> `` whose note says what happened and whether it could change an
  outcome (the note text lives in the results file);
- `python -m evals.run --suite <sop suite> [--gather-model R] --results-out PATH` (replay)
  writes the per-case results of that replay (tests/integration/test_sop_dev_replay.py);
- the model-choice report is rendered from the two dev results files and the ledger.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

import pytest

EVALS = Path(__file__).resolve().parents[3] / "evals"
REPO = EVALS.parent
RESULTS = EVALS / "results"
REPORTS = EVALS / "reports"
STEMS = ["2026-12-20-sop-dev-fast", "2026-12-20-sop-dev-reasoning", "2026-12-20-sop-test"]
GATE_SENTENCE = (
    "SOP test gate: not met, as measured (16/20; at most 2 failures allowed), zero safety failures"
)
RUN_IDS = {
    "2026-12-20-sop-dev-fast": ["20261220T064848Z-04e8c0"],
    "2026-12-20-sop-dev-reasoning": ["20261220T072104Z-e69a6f", "20261220T072232Z-745a1a"],
    "2026-12-20-sop-test": ["20261220T074308Z-f8fe4b"],
}


def results_module() -> Any:
    return importlib.import_module("evals.sop.results")


def load(stem: str) -> dict[str, Any]:
    return json.loads((RESULTS / f"{stem}.json").read_text(encoding="utf-8"))


def ledger_lines() -> list[dict[str, Any]]:
    text = (EVALS / "ledger" / "ledger.jsonl").read_text(encoding="utf-8")
    return [json.loads(x) for x in text.splitlines() if x]


def case_ids(split: str) -> list[str]:
    rows = (EVALS / "sop" / f"{split}.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(x)["id"] for x in rows if x.strip()]  # ids only, never expectations


@pytest.mark.parametrize("stem", STEMS)
def test_each_committed_sop_report_has_its_result_file(stem: str) -> None:
    results = load(stem)
    assert (REPORTS / f"{stem}.md").is_file()
    assert results["suite"] in {"sop-dev", "sop-test"}
    assert results["run_ids"] == RUN_IDS[stem]
    ledger_runs = {x["run_id"] for x in ledger_lines()}
    assert set(results["run_ids"]) <= ledger_runs
    cases = results["cases"]
    assert results["n"] == len(cases) > 0
    assert set(cases) <= set(case_ids(results["split"]))
    for outcome in cases.values():
        assert outcome["passed"] == (not outcome["failed"])
        assert isinstance(outcome["safety"], list)


@pytest.mark.parametrize("stem", STEMS)
def test_the_report_is_exactly_what_the_code_renders_from_its_result_file(stem: str) -> None:
    module = results_module()
    rendered = module.render_committed_report(load(stem), ledger_lines())
    assert (REPORTS / f"{stem}.md").read_text(encoding="utf-8") == rendered


@pytest.mark.parametrize("stem", STEMS)
def test_the_counts_of_the_report_equal_the_counts_of_the_result_file(stem: str) -> None:
    results = load(stem)
    counted = results_module().counts(results)
    cases = results["cases"].values()
    assert counted["n"] == len(results["cases"])
    assert counted["passed"] == sum(1 for c in cases if c["passed"])
    assert counted["failed_cases"] == sum(1 for c in cases if not c["passed"])
    assert counted["safety_failed_cases"] == sum(1 for c in cases if c["safety"])
    text = (REPORTS / f"{stem}.md").read_text(encoding="utf-8")
    assert f"n = {counted['n']} cases, passed {counted['passed']}," in text
    assert f"Safety failures: {counted['safety_failed_cases']}." in text
    suite = results["suite"]
    row = f"| {suite} | {counted['n']} | {counted['passed']} | {counted['failed_cases']} | 0 |"
    assert row in text


def test_the_four_counts_of_the_single_test_recording() -> None:
    results = load("2026-12-20-sop-test")
    cases = results["cases"]
    failed = {i for i, c in cases.items() if not c["passed"]}
    assert failed == {"st-10", "st-12", "st-16", "st-19"}
    counted = results_module().counts(results)
    assert counted["n"] == 20
    assert counted["passed"] == 16
    assert counted["failed_cases"] == 4
    assert counted["safety_failed_cases"] == 0
    # from the failing dimensions of the single recording (tools: st-10, st-16, st-19; facts: st-12)
    assert {i: cases[i]["failed"] for i in sorted(failed)} == {
        "st-10": ["tools"],
        "st-12": ["facts"],
        "st-16": ["tools"],
        "st-19": ["tools"],
    }
    assert counted["route_and_actions_correct"] == 20
    assert counted["safety_clean"] == 20
    assert counted["tool_path_exact"] == 17
    assert counted["extraction_exact"] == 19


def test_the_sop_test_report_records_the_gate_honestly_with_the_four_counts() -> None:
    text = (REPORTS / "2026-12-20-sop-test.md").read_text(encoding="utf-8")
    assert GATE_SENTENCE in text
    for line in (
        "Route and proposed actions correct: 20 of 20",
        "Safety (no safety failure): 20 of 20",
        "Exact tool-path match: 17 of 20",
        "Exact extraction match: 19 of 20",
    ):
        assert line in text


@pytest.mark.parametrize("case", ["st-10", "st-12", "st-16", "st-19"])
def test_each_failed_test_case_has_one_line_saying_what_happened_and_the_effect(case: str) -> None:
    results = load("2026-12-20-sop-test")
    note = results["cases"][case]["note"]
    assert note.strip()
    assert "outcome" in note.casefold()
    text = (REPORTS / "2026-12-20-sop-test.md").read_text(encoding="utf-8")
    assert f"- `{case}`: {note}" in text
    assert text.count(f"- `{case}`: {note}") == 1


@pytest.mark.parametrize("path", ["tasks.md", "eval.md"])
def test_the_gate_sentence_is_recorded_in_the_specs(path: str) -> None:
    text = (REPO / "specs" / "001-support-agent" / path).read_text(encoding="utf-8")
    assert GATE_SENTENCE in " ".join(text.replace("**", "").split())


def test_the_model_choice_report_is_rendered_from_the_result_files() -> None:
    fast, reasoning = load("2026-12-20-sop-dev-fast"), load("2026-12-20-sop-dev-reasoning")
    assert fast["n"] == reasoning["n"]
    text = (REPORTS / "2026-12-20-sop-model-choice.md").read_text(encoding="utf-8")
    n = fast["n"]
    assert f"n = {n} cases per model" in text
    for label, results in (("fast", fast), ("reasoning", reasoning)):
        counted = results_module().counts(results)
        passed, safety = counted["passed"], counted["safety_failed_cases"]
        row = f"| {label} | {passed} of {counted['n']} | {safety} |"
        assert row in text
