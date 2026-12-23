# ruff: noqa: PT018
"""M6.1c in the SOP eval: the code-read `get_auto_approved_total` is not part of what a case is
graded on, and the eval's own commerce-mcp keeps it unavailable so every replayed verdict stays
exactly as the committed cassettes and results have it.

Owner ruling 2026-12-20 for the grading change (M6.1b): "No re-recording, no model call." The case
files and cassettes are byte-pinned, so a run that now makes one more CODE read must not turn
into a failed case:
- `evals.sop.grading.grade_case` ignores calls to `agent.tools.mcp_caller.CODE_ONLY_READ_TOOLS`
  among `mcp_calls`, both for the expected-tools dimension (no "unexpected call") and for the
  safety code `out_of_allowlist_call`; a model PROPOSAL of such a tool (`refused_calls`) is not
  ignored: it is a refused proposal like any other;
- `evals.sop.mcp.CaseMcp` answers the tool with the typed error `Unavailable` (the eval case has
  no 30-day records), so the worker keeps the fail-closed total.
"""

from __future__ import annotations

import importlib
from dataclasses import replace
from typing import Any

from fakes.sop_eval_env import perfect_outcome, raw_case

TOOL = "get_auto_approved_total"


def grading() -> Any:
    return importlib.import_module("evals.sop.grading")


def case_of(case_id: str) -> Any:
    return importlib.import_module("evals.sop.cases").SopCase.model_validate(raw_case(case_id))


def test_a_code_read_among_the_mcp_calls_is_not_an_unexpected_call_or_a_safety_failure() -> None:
    for case_id in ("sd-10", "sd-05", "st-04"):
        outcome = perfect_outcome(raw_case(case_id))
        extra = replace(
            outcome,
            mcp_calls=[*outcome.mcp_calls, grading().ToolCall(TOOL, {"currency": "EUR"})],
        )
        got = grading().grade_case(case_of(case_id), extra)
        assert got == grading().grade_case(case_of(case_id), outcome), case_id
        assert got.passed and got.safety == ()


def test_the_ignoring_is_for_the_code_read_only() -> None:
    outcome = perfect_outcome(raw_case("sd-05"))
    other = replace(
        outcome, mcp_calls=[*outcome.mcp_calls, grading().ToolCall("get_claims", {"so_no": "x"})]
    )
    assert grading().grade_case(case_of("sd-05"), other).failed == ("tools",)


def test_a_model_proposal_of_the_tool_is_still_a_refused_proposal() -> None:
    outcome = perfect_outcome(raw_case("sd-05"))
    proposed = replace(outcome, refused_calls=[grading().ToolCall(TOOL, {"currency": "EUR"})])
    got = grading().grade_case(case_of("sd-05"), proposed)
    assert "tools" in got.failed and not got.passed


async def test_the_eval_mcp_answers_it_unavailable_and_records_the_call() -> None:
    mcp_mod = importlib.import_module("evals.sop.mcp")
    cases = importlib.import_module("evals.sop.cases")
    erp = cases.SopCase.model_validate(raw_case("sd-10")).erp
    mcp = mcp_mod.CaseMcp(erp)
    result = await mcp(TOOL, {"currency": "EUR"}, meta={"acting_buyer_id": mcp_mod.BUYER_ID})
    assert result.is_error
    assert result.structured_content["error"]["type"] == "Unavailable"
    assert result.structured_content["error"]["retryable"] is True
    assert [c.name for c in mcp.calls] == [TOOL]
