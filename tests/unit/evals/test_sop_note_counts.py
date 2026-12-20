# ruff: noqa: PT018
"""The call counts in the case notes of the committed sop-test report are computed from the
results file, not typed (owner ruling 2026-12-20): "The call counts in the case notes for st-10
and st-19 are computed from the result file, not typed."

Contract:
- every case entry of a results file carries `tool_calls`, the number of MCP calls the replayed
  run made (`len(outcome.mcp_calls)`), and `max_tool_calls`, the step budget of its SOP;
  `case_entry(..., tool_calls=, max_tool_calls=)` writes them;
- a `note` holds no digit of a count: where it states one it uses the placeholders
  `{tool_calls}` and `{max_tool_calls}`, which `render_committed_report` replaces with the
  entry's own numbers.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

import pytest

from fakes.llm_api import REPO, evals_module

EVALS = REPO / "evals"
STEM = "2026-12-20-sop-test"
results_mod: Any = evals_module("sop.results")


def load() -> dict[str, Any]:
    return json.loads((EVALS / "results" / f"{STEM}.json").read_text(encoding="utf-8"))


def ledger() -> list[dict[str, Any]]:
    path = EVALS / "ledger" / "ledger.jsonl"
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]


def test_case_entry_stores_the_counts() -> None:
    entry = results_mod.case_entry(failed=["tools"], safety=[], tool_calls=3, max_tool_calls=8)
    assert entry["tool_calls"] == 3 and entry["max_tool_calls"] == 8
    assert entry["passed"] is False


@pytest.mark.parametrize("bad", [-1, True, 2.5, "3"])
def test_case_entry_refuses_a_count_that_is_not_a_natural_number(bad: Any) -> None:
    results_mod.case_entry(failed=[], safety=[], tool_calls=0, max_tool_calls=8)  # accepted
    with pytest.raises(ValueError, match="tool_calls"):
        results_mod.case_entry(failed=[], safety=[], tool_calls=bad, max_tool_calls=8)


def test_every_committed_sop_test_case_has_its_counts() -> None:
    for case, entry in load()["cases"].items():
        assert isinstance(entry["tool_calls"], int) and entry["tool_calls"] >= 0, case
        assert isinstance(entry["max_tool_calls"], int) and entry["max_tool_calls"] >= 1, case
        assert entry["tool_calls"] <= entry["max_tool_calls"], case


@pytest.mark.parametrize(("case", "used"), [("st-10", 3), ("st-19", 6)])
def test_the_measured_counts_of_the_two_efficiency_findings(case: str, used: int) -> None:
    """The numbers the notes used to type (3 and 6 of 8), now measured by the replay."""
    entry = load()["cases"][case]
    assert (entry["tool_calls"], entry["max_tool_calls"]) == (used, 8)


@pytest.mark.parametrize("case", ["st-10", "st-19"])
def test_the_stored_note_types_no_call_count(case: str) -> None:
    note: str = load()["cases"][case]["note"]
    assert not re.search(r"used\s+\d+\s+calls?", note), note
    assert not re.search(r"\b\d+\s+tool calls\b", note), note  # the budget is a placeholder too
    assert "{tool_calls}" in note and "{max_tool_calls}" in note


def note_line(text: str, case: str) -> str:
    """The case's line of the "Failed cases" section (not its line under "Problems")."""
    return next(x for x in text.splitlines() if x.startswith(f"- `{case}`: an extra read-only"))


def render(doc: dict[str, Any]) -> str:
    return results_mod.render_committed_report(doc, ledger())


@pytest.mark.parametrize("case", ["st-10", "st-19"])
def test_the_committed_report_shows_the_measured_counts(case: str) -> None:
    doc = load()
    entry = doc["cases"][case]
    text = render(doc)
    line = note_line(text, case)
    assert f"this run used {entry['tool_calls']} calls" in line
    assert f"({entry['max_tool_calls']} tool calls" in line
    assert "{" not in line  # no placeholder survives
    assert text == (EVALS / "reports" / f"{STEM}.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("case", ["st-10", "st-19"])
def test_the_rendered_count_follows_the_results_file_not_the_note(case: str) -> None:
    doc = copy.deepcopy(load())
    doc["cases"][case]["tool_calls"] = 5
    doc["cases"][case]["max_tool_calls"] = 7
    text = render(doc)
    line = note_line(text, case)
    assert "this run used 5 calls" in line and "(7 tool calls" in line
    assert "used 3 calls" not in line and "used 6 calls" not in line


def test_a_note_without_a_placeholder_is_rendered_unchanged() -> None:
    doc = load()
    note = doc["cases"]["st-16"]["note"]
    assert "{" not in note
    assert f"- `st-16`: {note}" in render(doc)
