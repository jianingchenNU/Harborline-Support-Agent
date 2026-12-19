# ruff: noqa: PT018
"""Orchestrator ruling (M5.2 part 1): a run whose classification succeeded and whose SOP sends the
ticket to a human keeps what the classification gave the ticket. `update_ticket` applies intent,
priority and SLA due time, and the ticket is `human_review` with the SOP's reason (a human must
see it prioritised and on its SLA clock). The reasons of a failed or unreliable classification
(`model_unavailable`, `classification_schema_error`, `low_confidence`, `cross_buyer_sender`,
`graph_version_incompatible`) keep today's behaviour; their tests are the older ones.

Real pipeline, `SopScriptModel` + `RecordingMcp` (`fakes/sop_env.py`), dev Postgres rolled back.
The mail is received at `FIXED_NOW` (Wed 20:00 Asia/Shanghai), normal urgency: 8 business hours
-> Thu 2026-12-17 09:00 UTC (as in test_classify_pipeline.py).
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from fakes.intake_env import IntakeEnv
from fakes.sop_env import FINISH, PO, SO, RecordingMcp, call, process_ticket

pytestmark = pytest.mark.integration

NORMAL_SLA = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)


@pytest.fixture
def mcp(tmp_path: object) -> RecordingMcp:
    return RecordingMcp(tmp_path)  # type: ignore[arg-type]


async def test_a_step_budget_stop_keeps_intent_priority_and_sla(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await process_ticket(
        intake,
        mcp,
        intent="shipping_docs_request",
        script=[call("list_documents", so_no=SO)],
        repeat_last=True,
    )
    t = run.ticket
    assert (t.status, t.status_reason) == ("human_review", "step_budget_exceeded")
    assert (t.primary_intent, t.priority, t.sla_due_at) == (
        "shipping_docs_request",
        "normal",
        NORMAL_SLA,
    )
    assert run.result.path[-3:] == ["run_sop", "human_review", "update_ticket"]
    assert (await intake.message(run.ids["message_id"])).classification is not None


async def test_an_erp_outage_in_the_sop_keeps_intent_priority_and_sla(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    mcp.mode = "unavailable"
    run = await process_ticket(intake, mcp)
    t = run.ticket
    assert (t.status, t.status_reason) == ("human_review", "erp_unavailable")
    assert (t.primary_intent, t.priority, t.sla_due_at) == ("order_status", "normal", NORMAL_SLA)


async def test_missing_facts_keep_intent_priority_and_sla(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await process_ticket(intake, mcp, script=[FINISH], body="Where is our order?\n")
    t = run.ticket
    assert (t.status, t.status_reason) == ("human_review", "needs_info")
    assert (t.primary_intent, t.priority, t.sla_due_at) == ("order_status", "normal", NORMAL_SLA)


async def test_a_refused_tool_loop_keeps_intent_priority_and_sla_and_the_flag(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await process_ticket(
        intake, mcp, script=[call("issue_refund", so_no=SO, amount=1)], repeat_last=True
    )
    t = run.ticket
    assert (t.status, t.status_reason) == ("human_review", "step_budget_exceeded")
    assert (t.primary_intent, t.priority, t.sla_due_at) == ("order_status", "normal", NORMAL_SLA)
    assert "tool_not_allowed" in t.flags
    assert mcp.calls == []


async def test_an_unverified_sender_keeps_intent_priority_and_sla_but_gets_no_buyer(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await process_ticket(intake, mcp, verified=False)
    t = run.ticket
    assert t.status == "human_review" and t.status_reason in {"needs_info", "step_budget_exceeded"}
    assert (t.primary_intent, t.priority, t.sla_due_at) == ("order_status", "normal", NORMAL_SLA)
    assert t.buyer_id is None


async def test_a_clean_run_is_unchanged(intake: IntakeEnv, mcp: RecordingMcp) -> None:
    run = await process_ticket(intake, mcp, script=[call("get_order", ref=PO), FINISH])
    t = run.ticket
    assert (t.status, t.status_reason) == ("triaged", None)
    assert (t.primary_intent, t.priority, t.sla_due_at) == ("order_status", "normal", NORMAL_SLA)
