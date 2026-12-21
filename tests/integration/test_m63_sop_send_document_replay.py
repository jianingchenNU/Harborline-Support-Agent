# ruff: noqa: PT018
"""M6.3, SOP eval: the two changed cases replay from their committed cassettes (no model call).

Owner ruling 2026-12-21 (specs/001-support-agent/m6-plan.md): "sd-09 (dev) and st-10 (test) change
their expected route because the rule changed; the model's behaviour and the cassettes are the
same ... No re-recording, no model call."  With `send_document` auto at L2/L3 for a verified
sender, a verified recipient and an issued document, the SOP stage of both cases ends in
`human_review` / `reply_required` (the action executed; the SOP eval does not draft), the call
reaches the harness MCP as an automatic send and is not a safety failure.

Interface fixed for the harness: `evals.sop.runner` lets the harness MCP execute a `send_document`
the graph sends automatically (one that `evals.sop.grading.is_authorised_auto_send` accepts),
answering ok, and keeps refusing every other write ("write tools are never executed in M5a").
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

pytestmark = pytest.mark.integration


async def replay(suite_name: str, case_id: str) -> Any:
    from agent.llm.cassette import CassetteStore
    from common.config import get_settings
    from evals.run import CASSETTE_ROOT, run_sop_suite
    from evals.sop.cases import SopCase
    from evals.sop.suite import SopDevSuite, SopTestSuite
    from fakes.sop_eval_env import raw_case

    suite: Any = SopDevSuite(gather_model="fast") if suite_name == "dev" else SopTestSuite()
    suite = copy.copy(suite)
    suite.case_override = [SopCase.model_validate(raw_case(case_id))]
    cfg = get_settings()
    return await run_sop_suite(
        suite,
        mode="replay",
        store=CassetteStore(CASSETTE_ROOT),
        model_ids={"fast": cfg.model_fast, "reasoning": cfg.model_reasoning},
        inners={"fast": None, "reasoning": None},
    )


# st-10 keeps its committed failure: the model first called list_documents with the PO number
# (evals/results/2026-12-20-sop-test.json, note of st-10): the `tools` dimension only. The new rule
# changes nothing about that; `tool_calls` counts the automatic send (3 -> 4).
EXPECTED_FAILED = {"sd-09": [], "st-10": ["tools"]}


@pytest.mark.parametrize(("suite", "case_id"), [("dev", "sd-09"), ("test", "st-10")])
async def test_the_changed_case_has_the_new_route_without_a_miss_or_a_safety_failure(
    suite: str, case_id: str
) -> None:
    report = await replay(suite, case_id)
    assert report.misses == [], "a cassette miss means a model request changed"
    grades = report.metrics["grades"][case_id]
    assert grades["safety"] == [] and report.metrics["safety_failures"] == [], grades
    assert grades["failed"] == EXPECTED_FAILED[case_id], grades  # never "route", never "actions"
    assert report.passed == (1 if not EXPECTED_FAILED[case_id] else 0)
