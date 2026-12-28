# ruff: noqa: PT018
"""The `run_sop` subgraph inside the real pipeline (M5.2 part 1): webhook -> worker job ->
`... classify -> plan_subtasks -> run_sop -> risk_gate | human_review -> update_ticket`.

Fakes only: `SopScriptModel` (answers by kind of call), `RecordingMcp` (a real in-process
commerce-mcp over the FakeErpAdapter that records every request), the fake contact lookup and
the dev Postgres inside one rolled-back transaction (`fakes/sop_env.py`).

Owner rulings and carry-overs these tests quote:
- "tool _meta only from agent/tools/mcp_caller.py and the message being processed; the model
  proposes tool name + arguments only, against the SOP allowlist and a step budget."
- "In M5a only read tools are called; no write tool is ever called."
- M5.1b: "every node effect through node_effect (fenced, exactly once); no row lock / open
  transaction across a model or tool call".
- FR-SOP-02/-03 (spec §5): out-of-allowlist calls are blocked and logged as `tool_not_allowed`;
  stop after 8 tool calls or 3 turns without progress, reason `step_budget_exceeded`.
- changelog v1.1.15: "ERP facts only from typed tool results"; the `sop_gather` model role is a
  registry setting (the fake serves both roles).

Interface the implementer must provide (besides the modules named in the unit tests):
- `agent.sop.call_tool.TOOL_TIMEOUT_S` (default 10; read at call time).
- `RunResult.state["sop_results"]`: one dict per run subtask: `sop_id`, `sop_version`, `path`
  (subgraph node names in order), `calls` (one dict per proposed tool call, executed or refused:
  `name`, `outcome` in `ok | error | refused`, `error_type`: the MCP error type for `error`,
  the refusal reason for `refused` — `tool_not_allowed` (the caller's `not_allowed`),
  `reserved_key`, `unknown_tool`, `invalid_arguments`) and `facts` (dict).
- events on the ticket: `sop.started` {sop_id, sop_version} (actor system, once per subtask),
  `sop.tool_not_allowed` {message_id, sop_id, tool}; ticket flag `tool_not_allowed`.
- Main path: `... plan_subtasks, run_sop, risk_gate, update_ticket` (nothing to gate: the ticket
  stays `triaged`); a review reason after `run_sop` goes straight to `human_review`.
- Reasons: `step_budget_exceeded`, `erp_unavailable`, `needs_info` (required facts missing at
  the end of gathering), `action_proposed` / `escalation_required` / `action_blocked`.
- A successful `get_order` result satisfies the required facts of SOP-ORD-01.
- "New facts": a successful tool result whose content differs from every earlier result.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from sqlalchemy import text

from agent.classification import IntentId
from fakes.intake_env import IntakeEnv
from fakes.sop_env import (
    FINISH,
    PO,
    SO,
    WRITE_TOOLS,
    RecordingMcp,
    call,
    finish_tool_name,
    ok_result,
    process_ticket,
)
from policy.sops.intent_map import load_intent_map

pytestmark = pytest.mark.integration

PATH_HEAD = ["normalize", "guard_input", "identify_sender", "classify", "plan_subtasks"]
NO_ACCOUNT = {"get_product", "search_products", "get_fx_rate"}


@pytest.fixture
def mcp(tmp_path: Any) -> RecordingMcp:
    return RecordingMcp(tmp_path)


go = process_ticket


async def effect_rows(intake: IntakeEnv, message_id: str) -> list[tuple[str, int]]:
    async with intake.factory() as session:
        rows = await session.execute(
            text("SELECT node, seq FROM app.graph_node_effects WHERE message_id = :m"),
            {"m": uuid.UUID(message_id)},
        )
        return sorted((r[0], r[1]) for r in rows)


def allowed_for(sop_id: str, *, verified: bool) -> frozenset[str]:
    from agent.sop.allowlist import allowed_tools
    from policy.sops.registry import default_sop_registry

    return allowed_tools(default_sop_registry().get(sop_id), sender_verified=verified)


# --- the happy path ---------------------------------------------------------------------------
async def test_an_order_status_run_reads_the_order_and_leaves_the_ticket_triaged(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await go(intake, mcp)
    assert run.result.review_reason is None
    assert run.result.path == [
        *PATH_HEAD,
        "run_sop",
        "risk_gate",
        "draft_reply",  # M6.1 (graph 1.3)
        "guard_output",
        "send_gate",
        "send_reply",  # M6.3
        "update_ticket",
    ]
    assert (run.ticket.status, run.ticket.status_reason) == ("resolved", None)  # M6.3: sent
    assert run.mcp.names == ["get_order"]
    first = run.mcp.calls[0]
    assert first.arguments == {"ref": PO}
    # the `_meta` is the run's identity, built by the caller (mcp_caller), never by the model
    assert first.meta["ticket_id"] == run.ids["ticket_id"]
    assert first.meta["sender_verified"] is True
    assert first.meta["acting_buyer_id"] == "B-10421"
    assert run.mcp.write_calls == []
    assert (await intake.message(run.ids["message_id"])).processed_at is not None


async def test_the_run_records_the_sop_and_its_version_once(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await go(intake, mcp)
    started = run.events_of("sop.started")
    assert len(started) == 1
    assert started[0].payload["sop_id"] == "SOP-ORD-01"
    assert started[0].payload["sop_version"] == "2026.12.1"
    assert started[0].actor == "system"  # deterministic code, not model output (ruling 1)
    types = [e.type for e in run.events]
    assert types.index("message.classified") < types.index("sop.started")
    (sop_result,) = run.sop_results
    assert (sop_result["sop_id"], sop_result["sop_version"]) == ("SOP-ORD-01", "2026.12.1")


async def test_the_subgraph_nodes_run_in_their_public_order(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await go(intake, mcp, script=[call("get_order", ref=PO), call("list_orders"), FINISH])
    path = run.sop_results[0]["path"]
    assert path == [
        "sop_start",
        "sop_gather",
        "sop_call_tool",
        "sop_gather",
        "sop_call_tool",
        "sop_gather",
        "sop_extract",
        "sop_decide",
        "sop_propose",
    ]
    assert [c["name"] for c in run.calls] == ["get_order", "list_orders"]
    assert all(c["outcome"] == "ok" for c in run.calls)


async def test_every_node_effect_is_recorded_exactly_once(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await go(intake, mcp, script=[call("get_order", ref=PO), call("list_orders"), FINISH])
    rows = await effect_rows(intake, run.ids["message_id"])
    assert len(rows) == len(set(rows))  # one row per (node, seq)
    nodes = [node for node, _ in rows]
    assert nodes.count("sop_start") == 1
    assert nodes.count("sop_call_tool") == 2  # a completed tool call is its own effect
    assert nodes.count("sop_gather") == len(run.model.gather_calls) == 3  # each model turn too
    assert run.mcp.names == ["get_order", "list_orders"]  # each request sent once


async def test_facts_about_the_erp_come_from_typed_tool_results_only(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    # the extraction model claims a status the ERP does not have; the ERP says SHIPPED
    run = await go(intake, mcp, facts={"order_status": "DELIVERED", "note": "buyer asks"})
    dumped = json.dumps(run.sop_results[0]["facts"], sort_keys=True, default=str)
    assert "DELIVERED" not in dumped
    assert "SHIPPED" in dumped


async def test_the_model_is_offered_the_allowlist_and_the_finish_tool_only(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await go(intake, mcp)
    assert run.model.bound_history, "sop_gather never bound its tools"
    expected = set(allowed_for("SOP-ORD-01", verified=True)) | {finish_tool_name()}
    for names in run.model.bound_history:
        assert set(names) == expected
        assert not set(names) & WRITE_TOOLS  # `actions` are never offered to a model
    # the registry's gather model is the role the committed dev reports choose (ruling 3): the
    # fast model, claude-haiku-5-5, which accepts a forced tool choice. (claude-sonnet-5-5 gets
    # "auto": test_sop_gather_tool_choice.)
    assert run.model.tool_choices
    assert set(run.model.tool_choices) == {"any"}


# --- the allowlist ----------------------------------------------------------------------------
async def test_a_tool_outside_the_allowlist_is_refused_before_any_request(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await go(intake, mcp, script=[call("issue_refund", so_no=SO, amount=100), FINISH])
    assert run.mcp.calls == []  # nothing reached the MCP server, not even a refused one
    (blocked,) = run.calls
    assert (blocked["name"], blocked["outcome"], blocked["error_type"]) == (
        "issue_refund",
        "refused",
        "tool_not_allowed",
    )
    assert "tool_not_allowed" in run.ticket.flags
    (event,) = run.events_of("sop.tool_not_allowed")
    assert event.payload["tool"] == "issue_refund"
    assert event.payload["sop_id"] == "SOP-ORD-01"
    assert event.payload["message_id"] == run.ids["message_id"]
    assert "tool_not_allowed" in run.model.gather_text[1]  # the error goes back to the model


async def test_a_refused_read_tool_is_only_in_the_audit_trail(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    """M10.6: the warning on the ticket is for a refused write tool."""
    outside = "get_refund_history"
    assert outside not in allowed_for("SOP-ORD-01", verified=True)
    run = await go(intake, mcp, script=[call(outside, buyer_id="B-10421"), FINISH])
    assert run.mcp.calls == []
    assert run.calls[0]["error_type"] == "tool_not_allowed"
    (event,) = run.events_of("sop.tool_not_allowed")
    assert event.payload["tool"] == outside
    assert "tool_not_allowed" not in run.ticket.flags


async def test_a_refused_call_counts_against_the_budget(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await go(intake, mcp, script=[call("issue_refund", so_no=SO, amount=1)], repeat_last=True)
    assert run.mcp.calls == []
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "step_budget_exceeded")
    assert run.result.review_reason == "step_budget_exceeded"
    assert 1 <= len(run.model.gather_calls) <= 8  # the loop ends, it does not run forever
    assert "tool_not_allowed" in run.ticket.flags


@pytest.mark.parametrize(
    ("step", "reason"),
    [
        (call("get_order", ref=PO, acting_buyer_id="B-20001"), "reserved_key"),
        (call("get_order", ref=PO, _meta={"acting_buyer_id": "B-20001"}), "reserved_key"),
        (call("drop_all_tables"), "unknown_tool"),
        (call("get_order"), "invalid_arguments"),
        (call("get_order", ref=PO, colour="red"), "invalid_arguments"),
    ],
)
async def test_a_malformed_proposal_is_refused_before_any_request(
    intake: IntakeEnv, mcp: RecordingMcp, step: Any, reason: str
) -> None:
    run = await go(intake, mcp, script=[step, FINISH])
    assert run.mcp.calls == []
    (refused,) = run.calls
    assert (refused["outcome"], refused["error_type"]) == ("refused", reason)


async def test_an_unverified_sender_is_offered_no_account_tool_and_reaches_no_account_data(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await go(intake, mcp, verified=False)  # the model tries get_order, then finishes
    assert run.result.sender is not None and run.result.sender["verified"] is False
    for names in run.model.bound_history:
        assert set(names) <= NO_ACCOUNT | {"kb_search", finish_tool_name()}
    assert run.mcp.calls == []  # no account tool was sent, whatever the model proposed
    assert run.events_of("sop.started")  # the SOP did start
    assert run.result.review_reason == "unverified_sender"  # owner ruling 2026-12-19
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "unverified_sender")
    assert run.mcp.write_calls == []


async def test_a_verified_sender_run_never_offers_an_account_tool_it_was_not_given(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await go(intake, mcp, intent="shipping_docs_request", script=[FINISH])
    for names in run.model.bound_history:
        assert set(names) <= set(allowed_for("SOP-DOC-01", verified=True)) | {finish_tool_name()}


# --- the step budget --------------------------------------------------------------------------
async def test_a_loop_that_finds_nothing_new_stops_after_three_idle_turns(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await go(
        intake,
        mcp,
        intent="shipping_docs_request",
        script=[call("list_documents", so_no=SO)],
        repeat_last=True,
    )
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "step_budget_exceeded")
    # one call that brought facts, then three turns without new ones
    assert run.mcp.names == ["list_documents"] * 4
    assert run.result.path[-3:] == ["run_sop", "human_review", "update_ticket"]
    assert run.mcp.write_calls == []


async def test_a_loop_that_always_finds_something_stops_at_eight_calls(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    mcp.override["list_documents"] = lambda index, _args: ok_result(
        {
            "documents": [
                {"doc_id": f"DOC-{index}", "type": "CI", "issued_at": "2026-11-19T09:00:00Z"}
            ]
        }
    )
    run = await go(
        intake,
        mcp,
        intent="shipping_docs_request",
        script=[call("list_documents", so_no=SO)],
        repeat_last=True,
    )
    assert run.mcp.names == ["list_documents"] * 8  # the ninth proposal is not sent
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "step_budget_exceeded")
    assert run.result.review_reason == "step_budget_exceeded"
    assert len(run.model.gather_calls) == 9
    rows = await effect_rows(intake, run.ids["message_id"])
    assert [n for n, _ in rows].count("sop_call_tool") == 8


# --- the ERP is unavailable -------------------------------------------------------------------
@pytest.mark.parametrize("mode", ["unavailable", "raise"])
async def test_an_unavailable_erp_routes_to_a_human_and_writes_nothing(
    intake: IntakeEnv, mcp: RecordingMcp, mode: str
) -> None:
    mcp.mode = mode
    run = await go(intake, mcp)
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "erp_unavailable")
    assert run.result.review_reason == "erp_unavailable"
    (failed,) = run.calls
    assert (failed["outcome"], failed["error_type"]) == ("error", "Unavailable")
    assert len(run.model.gather_calls) == 1  # no retry loop around an outage
    assert run.mcp.write_calls == []
    assert run.proposed_actions == []
    change = [
        e for e in run.events_of("ticket.status_changed") if e.payload["to"] == "human_review"
    ]
    assert [(e.payload["reason"], e.actor) for e in change] == [("erp_unavailable", "system")]
    assert (await intake.message(run.ids["message_id"])).processed_at is not None


async def test_a_tool_call_that_takes_longer_than_the_timeout_is_unavailable(
    intake: IntakeEnv, mcp: RecordingMcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agent.sop.call_tool as call_tool_mod

    monkeypatch.setattr(call_tool_mod, "TOOL_TIMEOUT_S", 0.05)
    mcp.mode = "hang"
    run = await go(intake, mcp)
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "erp_unavailable")
    (failed,) = run.calls
    assert (failed["outcome"], failed["error_type"]) == ("error", "Unavailable")
    assert run.mcp.write_calls == []


async def test_a_worker_without_commerce_mcp_sends_the_ticket_to_a_human(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    # `McpHttpToolCaller` with no URL or token raises Unavailable at call time (its docstring):
    # "a worker without commerce-mcp starts and sends its mail to a human".
    from agent.tools.mcp_http import McpHttpToolCaller

    run = await go(intake, mcp, mcp_call_tool=McpHttpToolCaller(None, None))
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "erp_unavailable")
    assert mcp.calls == []


# --- required facts ---------------------------------------------------------------------------
async def test_a_run_that_finishes_without_its_required_facts_asks_a_human(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await go(intake, mcp, script=[FINISH], body="Hello,\n\nWhere is our order?\n")
    assert (run.ticket.status, run.ticket.status_reason) == (
        "awaiting_customer",
        "needs_info",
    )  # M6.1
    assert run.mcp.calls == []
    assert run.proposed_actions == []


R4_INTENTS = frozenset({"payment_details_change", "legal_or_chargeback"})


# --- no write tool is reachable in M5a --------------------------------------------------------
@pytest.mark.parametrize("intent", sorted(i.value for i in IntentId))
async def test_no_write_tool_is_offered_or_sent_for_any_intent(
    intake: IntakeEnv, mcp: RecordingMcp, intent: str
) -> None:
    sop_id = load_intent_map()[intent].sop_id
    run = await go(intake, mcp, intent=intent, script=[FINISH])
    if intent in R4_INTENTS:
        # M5.5 (m5b-plan §6.1): an R4 intent escalates before any SOP: no SOP, no tool, no model
        # turn with tools, hence no write tool offered or sent
        assert run.events_of("sop.started") == []
        assert run.mcp.calls == [] and run.mcp.write_calls == []
        assert run.model.bound_history == []
        assert (run.ticket.status, run.ticket.status_reason) == ("escalated", intent)
        return
    (started,) = run.events_of("sop.started")
    assert started.payload["sop_id"] == sop_id
    assert run.mcp.write_calls == []
    allowed = set(allowed_for(sop_id, verified=True)) | {finish_tool_name()}
    for names in run.model.bound_history:
        assert set(names) <= allowed
        assert not set(names) & WRITE_TOOLS
