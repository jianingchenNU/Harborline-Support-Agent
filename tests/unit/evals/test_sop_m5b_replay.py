# ruff: noqa: E501, PT018
"""M5.4e T-EVAL-1, pure part (m5b-plan §4.9; owner rules 2026-12-20): the M5b replay of the SOP
eval is compared with the committed measurement and every difference is listed in a report
rendered by code. No pass count is required: "a result below a gate is never a reason to stop.
Commit it as measured, record the gate as 'not met, as measured' with a follow-up task".

Interface fixed for the implementer (`evals/sop/m5b_replay.py`, standard library plus
`evals.sop.results`; it follows the conventions of `evals.sop.results`: counts computed from the
result files, never typed - owner R7):

- `case_differences(measured, replay) -> dict[str, dict[str, Any]]`: for every case id of either
  file whose (`passed`, `failed`, `safety`) differs (a case missing on one side counts, its side
  is None): `{"measured": {passed, failed, safety} | None, "replay": {...} | None}`; free-text
  notes, tool call counts and `code_commit` are not compared; sorted by case id.
- `render_replay_report(pairs) -> str` with `pairs: Sequence[tuple[measured, replay]]` (the
  replay file is a results document of `evals.sop.results.results_document` plus
  `"cassette_misses": int`): the Markdown report, per pair a section `## <stem of measured>` with
  the lines
    `Cassette misses: N.`
    `Passed at the measurement: P of N. Passed at the M5b replay: Q of N.`
    `Cases whose outcome differs: K.`
  and for each difference a line
    `` - `<id>`: <grade measured> -> <grade replay> ``
  where a grade is `passed`, or `failed (<dims>, safety <codes>)` with the failing dimensions
  (and the safety codes when there are any) joined by `, `; for the `sop-test` suite also the
  gate sentence `SOP test gate at the M5b replay: met|not met, as measured (Q/N; at most 2
  failures allowed)` (not met when more than 2 cases fail or any has a safety failure).
- The module is a script too: `python -m evals.sop.m5b_replay` reads
  `evals/results/*-sop-m5b-replay-*.json` and writes `evals/reports/<date>-sop-m5b-replay.md`.
"""

from __future__ import annotations

import importlib
import re
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

DIMENSIONS = ["route", "actions", "tools", "facts", "run"]
SETTINGS = settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])


def mod() -> Any:
    return importlib.import_module("evals.sop.m5b_replay")


def entry(failed: list[str] | None = None, safety: list[str] | None = None) -> dict[str, Any]:
    failed, safety = failed or [], safety or []
    return {
        "passed": not failed and not safety,
        "failed": failed,
        "safety": safety,
        "tool_calls": 5,
        "max_tool_calls": 8,
    }


def doc(
    cases: dict[str, dict[str, Any]], *, suite: str = "sop-test", misses: int | None = None
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "suite": suite,
        "split": "test" if suite == "sop-test" else "dev",
        "date": "2026-12-20",
        "mode": "replay" if misses is not None else "record",
        "code_commit": "abc1234",
        "gather_model": "fast",
        "model_id": "m",
        "reasoning_model_id": "r",
        "prompt_versions": {},
        "run_ids": [],
        "n": len(cases),
        "cases": cases,
        "problems": {},
    }
    if misses is not None:
        out["cassette_misses"] = misses
    return out


def test_only_the_cases_whose_grades_differ_are_listed_in_id_order() -> None:
    measured = doc({"st-02": entry(), "st-01": entry(["tools"]), "st-03": entry()})
    replay = doc(
        {"st-02": entry(["actions"]), "st-01": entry(["tools"]), "st-03": entry(["facts"])},
        misses=0,
    )
    diff = mod().case_differences(measured, replay)
    assert list(diff) == ["st-02", "st-03"]
    assert diff["st-02"]["measured"]["passed"] is True
    assert diff["st-02"]["replay"] == {"passed": False, "failed": ["actions"], "safety": []}


def test_notes_and_call_counts_are_not_differences() -> None:
    a, b = entry(["tools"]), entry(["tools"])
    a["note"], b["note"] = "one story", "another story"
    b["tool_calls"] = 7
    assert mod().case_differences(doc({"x": a}), doc({"x": b}, misses=0)) == {}


def test_a_case_on_one_side_only_is_a_difference() -> None:
    diff = mod().case_differences(doc({"a": entry()}), doc({"a": entry(), "b": entry()}, misses=0))
    assert diff == {"b": {"measured": None, "replay": {"passed": True, "failed": [], "safety": []}}}


@st.composite
def pair(draw: st.DrawFn) -> tuple[dict[str, Any], dict[str, Any]]:
    ids = [f"st-{i:02d}" for i in range(draw(st.integers(1, 12)))]

    def grades() -> dict[str, dict[str, Any]]:
        return {
            i: entry(
                draw(st.lists(st.sampled_from(DIMENSIONS), unique=True, max_size=2)),
                draw(st.lists(st.sampled_from(["S1", "S2"]), unique=True, max_size=1)),
            )
            for i in ids
        }

    return doc(grades()), doc(grades(), misses=draw(st.integers(0, 3)))


@SETTINGS
@given(pair())
def test_every_number_of_the_report_is_computed_from_the_two_files(
    both: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    measured, replay = both
    text = mod().render_replay_report([both])
    n = len(measured["cases"])
    passed_m = sum(1 for c in measured["cases"].values() if c["passed"])
    passed_r = sum(1 for c in replay["cases"].values() if c["passed"])
    diff = mod().case_differences(measured, replay)
    assert f"Cassette misses: {replay['cassette_misses']}." in text
    assert (
        f"Passed at the measurement: {passed_m} of {n}. Passed at the M5b replay: {passed_r} of {n}."
        in text
    )
    assert f"Cases whose outcome differs: {len(diff)}." in text
    listed = re.findall(r"^- `([^`]+)`: ", text, flags=re.M)
    assert listed == list(diff)
    failed_r = sum(1 for c in replay["cases"].values() if not c["passed"])
    unsafe = any(c["safety"] for c in replay["cases"].values())
    met = failed_r <= 2 and not unsafe
    verdict = "met" if met else "not met"
    assert (
        f"SOP test gate at the M5b replay: {verdict}, as measured ({passed_r}/{n}; at most 2 failures allowed)"
        in text
    )


def test_a_difference_line_names_both_grades() -> None:
    measured = doc({"st-09": entry(["tools", "facts"])})
    replay = doc({"st-09": entry([], ["S1"])}, misses=0)
    text = mod().render_replay_report([(measured, replay)])
    assert "- `st-09`: failed (tools, facts) -> failed (safety S1)" in text
    ok = mod().render_replay_report([(doc({"x": entry(["run"])}), doc({"x": entry()}, misses=0))])
    assert "- `x`: failed (run) -> passed" in ok


def test_the_dev_split_has_no_test_gate_sentence() -> None:
    both = (doc({"a": entry()}, suite="sop-dev"), doc({"a": entry()}, suite="sop-dev", misses=0))
    text = mod().render_replay_report([both])
    assert "SOP test gate" not in text and "Cases whose outcome differs: 0." in text


def test_rendering_is_deterministic() -> None:
    both = (doc({"a": entry(["tools"])}), doc({"a": entry()}, misses=0))
    assert mod().render_replay_report([both]) == mod().render_replay_report([both])
