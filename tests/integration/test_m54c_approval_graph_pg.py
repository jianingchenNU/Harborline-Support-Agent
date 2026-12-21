# ruff: noqa: PT018, E501, F811
"""M5.4c: the approval graph on COMMITTED rows of the dev Postgres (`fakes/m54c_env`): park at
`await_approval`, decision through the API, resume job, exactly-once execution through the real
commerce-mcp (in-process, verifying the tokens the API minted).

Owner decisions binding these tests (quoted):
- ruling B: "fenced lease; exactly-once node effects (app.graph_node_effects)";
- ruling C: "the approval token is never in a checkpoint (resume value carries only the approval
  id)";
- mandate (2026-12-19): "exactly-once execution after resume ... no token in checkpoints or logs
  ... Revalidate on fresh ERP facts. Auto-execution allowlist empty by default; no real money
  path";
- agent decision 40 resolved by m5b-plan §4.2 D4: valid actions are gated too; a partly invalid
  run executes nothing (the claims SOP proposes one action since M5.4e, D-CLAIM-1);
- C-1 (m5b-plan §4.1 / §11.0): ONE LangGraph thread PER MESSAGE RUN, `thread_id =
  f"{ticket_id}:{message_id}"`; a DB ordering rule replaces `ThreadBusy`.

Tests: T-RES-3 (interrupt persisted before the job returns), T-RES-4 (resume and interrupt
values carry the approval id only), T-RES-5 (resume job branch order, inbound job on a parked
message), T-RES-6 (D1: a second message runs while the first is parked; a started unfinished
unparked run defers), T-RES-9 (legacy 1.1 route), T-RES-10 (status precedence while parked),
T-SEC-4 success half (no token in lg_checkpoints, effects, events, requests, decisions, logs),
two keys through the graph, reject and takeover resumes, D4.

Interfaces fixed for the implementer (m5b-plan leaves them open; the harness docstring has the
rest): job results "parked", "awaiting_approval", "resume_enqueued", "not_decided", "closed",
"superseded", "already_resumed", "processed"; the inbound job enqueues `resume_approval` with
`ctx["redis"].enqueue_job("resume_approval", str(approval_id), _job_id=f"resume:{approval_id}")`;
`agent.nodes.request_approval.approval_id_for(message_id, round)`; an event `approval.requested`
(actor `system`), `approval.revalidated`, `action.executed` with the payload keys of plan §4.4;
final state fields `approval_outcome`, `executed_actions`, `approval_round`; review reasons
`reply_required`, `approval_rejected`, `taken_over`, `invalid_proposal`.
"""

from __future__ import annotations

import importlib
import re
import uuid
from collections import Counter
from typing import Any

import jwt
import pytest
from arq.worker import Retry
from structlog.testing import capture_logs

from fakes.durable_env import spy_on_build_graph
from fakes.m54b_env import Spec
from fakes.m54c_env import (
    BUYER,
    CRASH,
    PO,
    SO,
    World,
    checkpoint_write_values,
    dumps,
    flatten,
)
from fakes.m54c_fixtures import signing_keys, world  # noqa: F401  (pytest fixtures)
from fakes.sop_env import FINISH, SopScriptModel, call, classification_for

pytestmark = pytest.mark.integration

HEX32 = re.compile(r"^[0-9a-f]{32}$")


def approval_id_for(message_id: Any, round_: int) -> uuid.UUID:
    mod = importlib.import_module("agent.nodes.request_approval")
    return uuid.UUID(str(mod.approval_id_for(message_id, round_)))


def claims_of(token: str) -> dict[str, Any]:
    return jwt.decode(token, options={"verify_signature": False})


async def reply(world: World, parked: Any, body: str) -> dict[str, Any]:
    """Another mail of the same buyer on the same ticket (threaded on the first)."""
    ids = await world.durable.deliver_mail(body=body, in_reply_to=parked.ids["rfc_message_id"])
    assert ids["ticket_id"] == parked.ids["ticket_id"]
    world.messages.append(uuid.UUID(ids["message_id"]))
    return ids


def order_status_model() -> SopScriptModel:
    return SopScriptModel(
        responses=[],
        classification=classification_for("order_status"),
        script=[call("get_order", ref=PO), FINISH],
    )


# --- the park --------------------------------------------------------------------------------------
async def test_the_run_parks_at_await_approval_with_one_request_and_a_persisted_interrupt(
    world: World,
) -> None:
    """T-RES-3: the interrupt is persisted (seen from a SECOND connection) once the inbound job
    has returned; the message is not processed; nothing was written to the ERP."""
    p = await world.park("1150.00")
    assert p.approval_id == approval_id_for(p.message_id, 0)  # deterministic: uuid5(NS, "m:0")
    row = await world.row(p.approval_id)
    ticket_id, message_id = p.ids["ticket_id"], p.ids["message_id"]
    assert row["status"] == "awaiting_approval" and row["revision"] == 1 and row["round"] == 0
    assert row["thread_id"] == f"{ticket_id}:{message_id}" and row["checkpoint_ns"] == ""
    assert row["node"] == "await_approval" and row["buyer_id"] == BUYER
    assert row["approvers_required"] == ["supervisor"]
    assert row["tier"] == "R3" and row["sla_business_hours"] == 8
    assert row["approved_actions"] is None and row["requested_by_user_id"] is None
    assert row["requested_at"] < row["remind_at"] < row["due_at"]
    (action,) = row["actions"]
    assert action["action_type"] == "issue_credit_note" and action["so_no"] == SO
    assert action["payload"]["amount"] == {"amount_minor": 115_000, "currency": "EUR"}
    assert action["expected_version"] == "7" == action["approval_version"]
    assert action["idempotency_key"] and action["payload_hash"]
    assert row["verdicts"][0]["decision"] == "needs_approval"

    ticket = await world.durable.ticket(ticket_id)
    assert ticket.status == "awaiting_approval" and ticket.primary_intent == "shortage_wrong_item"
    steps = [e.payload["to"] for e in await world.events(ticket_id, "ticket.status_changed")]
    assert steps[-3:] == ["triaged", "in_progress", "awaiting_approval"]  # allowed edges only
    (requested,) = await world.events(ticket_id, "approval.requested")
    assert requested.actor == "system"
    assert set(requested.payload) >= {
        "approval_id",
        "message_id",
        "round",
        "action_types",
        "entity_ids",
        "idempotency_keys",
        "approvers_required",
        "tier",
        "due_at",
    }
    assert requested.payload["approval_id"] == str(p.approval_id)
    assert (await world.durable.message(message_id)).processed_at is None  # N9: only at END
    assert await world.durable.lease_is_free(ticket_id)
    assert world.mcp.write_calls == []  # nothing before the approval

    interrupts = await world.interrupts_of(ticket_id, message_id)  # another connection
    assert [i.value for i in interrupts] == [{"approval_id": str(p.approval_id)}]
    effects = await world.durable.effects(message_id)
    assert ("request_approval", 0) in effects and ("risk_gate", 0) in effects
    assert not [n for n, _ in effects if n in {"await_approval", "execute_actions"}]


async def test_the_run_uses_one_thread_per_message_run(world: World) -> None:
    """C-1: `thread_id = f"{ticket_id}:{message_id}"` (replaces the M5a thread per ticket)."""
    p = await world.park()
    async with world.durable.worker_engine.connect() as c:
        from sqlalchemy import text

        rows = await c.execute(
            text(
                "SELECT DISTINCT thread_id FROM lg_checkpoints.checkpoints WHERE thread_id LIKE :t"
            ),
            {"t": f"{p.ids['ticket_id']}%"},
        )
        threads = [r[0] for r in rows]
        await c.rollback()
    assert threads == [f"{p.ids['ticket_id']}:{p.ids['message_id']}"]


# --- approve -> resume -> executed exactly once ---------------------------------------------------
async def test_an_approved_credit_note_is_executed_exactly_once_after_the_resume(
    world: World,
) -> None:
    p = await world.park("1150.00")
    ticket_id, message_id = p.ids["ticket_id"], p.ids["message_id"]
    response = await world.approve(p.approval_id, "sam")
    assert response.json()["status"] == "approved"
    assert world.resumes.resumes == [p.approval_id]  # the API's only effect on the worker
    tokens = await world.tokens_of(p.approval_id)
    assert len(tokens) == 1

    with capture_logs() as logs:
        got = await world.resume(p, holder="W2")
        again = await world.resume(p, holder="W3")
    assert got == "processed"
    assert again == "closed"  # a closed request: a second resume job is a no-op

    credit_notes = await world.mcp.credit_notes()
    assert [c["amount"]["amount_minor"] for c in credit_notes] == [115_000]
    (write,) = world.mcp.write_calls
    assert write.name == "issue_credit_note" and write.token_sent is True
    assert write.outcome == "ok"
    assert write.arguments["expected_version"] == "7"
    assert (
        write.arguments["idempotency_key"]
        == (await world.row(p.approval_id))["actions"][0]["idempotency_key"]
    )
    assert write.meta["ticket_id"] == ticket_id and write.meta["acting_buyer_id"] == BUYER
    assert write.meta["sender_verified"] is True

    (executed,) = await world.events(ticket_id, "action.executed")
    pl = executed.payload
    assert set(pl) >= {
        "approval_id",
        "round",
        "action_index",
        "action_type",
        "entity_id",
        "idempotency_key",
        "jti",
        "outcome",
        "result_ids",
    }
    assert pl["approval_id"] == str(p.approval_id) and pl["round"] == 0
    assert pl["action_index"] == 0 and pl["outcome"] == "ok"
    assert pl["jti"] == claims_of(tokens[0])["jti"]
    assert write.result is not None
    assert str(write.result["credit_note_id"]) in dumps(pl["result_ids"])
    assert "approval_token" not in dumps(pl) and "payload" not in pl
    (revalidated,) = await world.events(ticket_id, "approval.revalidated")
    assert revalidated.payload["outcome"] == "unchanged"
    assert revalidated.policy_version is not None  # constitution V: the evaluation is on the event

    assert await world.closures(p.approval_id) == [
        {"status": "consumed", "reason": "all_actions_executed"}
    ]
    assert await world.effective_status(p.approval_id) == "consumed"
    assert (await world.row(p.approval_id))["status"] == "approved"  # the API's column is final
    ticket = await world.durable.ticket(ticket_id)
    assert (ticket.status, ticket.status_reason) == (
        "human_review",
        "autonomy_review",
    )  # M6.3: L0, the reply is held for review
    assert (await world.durable.message(message_id)).processed_at is not None
    assert await world.durable.lease_is_free(ticket_id)

    effects = await world.durable.effects(message_id)
    assert len(effects) == len(set(effects))
    assert {("request_approval", 0), ("revalidate", 0), ("execute_actions", 0)} <= set(effects)
    events = await world.durable.events(ticket_id)
    keys = Counter((e.type, dumps(e.payload)) for e in events)
    assert max(keys.values()) == 1, [k for k, n in keys.items() if n > 1]
    assert len(await world.events(ticket_id, "message.classified")) == 1  # applied once

    state = await world.state_of(ticket_id, message_id)
    assert state["approval_outcome"] == "approved" and state["approval_round"] == 0
    (done,) = state["executed_actions"]
    assert done["outcome"] == "ok" and done["action_type"] == "issue_credit_note"
    assert set(done) >= {"round", "action_index", "entity_id", "idempotency_key", "result_ids"}

    # a redelivered inbound job finds the message processed and does nothing
    assert await (await world.worker("W4")).inbound(message_id) == "already_processed"
    assert len(await world.mcp.credit_notes()) == 1 and len(world.mcp.write_calls) == 1

    # T-SEC-4, success half: the token is nowhere a checkpoint, an effect, an event, a request,
    # a decision or a log line can hold it
    assert await world.scan(tokens, logs=logs) == []


async def test_the_resume_and_interrupt_values_carry_only_the_approval_id(world: World) -> None:
    """T-RES-4 / ruling C: the values the checkpointer stores for the interrupt and the resume
    are the approval id (and LangGraph's own interrupt id), nothing else."""
    p = await world.park()
    await world.approve(p.approval_id, "sam")
    assert await world.resume(p) == "processed"
    ticket_id, message_id = p.ids["ticket_id"], p.ids["message_id"]
    interrupts = await checkpoint_write_values(world, ticket_id, message_id, "__interrupt__")
    resumes = await checkpoint_write_values(world, ticket_id, message_id, "__resume__")
    assert interrupts and resumes
    allowed = {str(p.approval_id), "approval_id"}
    for value in (*interrupts, *resumes):
        for text in flatten(value):
            assert text in allowed or HEX32.match(text), f"unexpected string {text!r}"
    assert str(p.approval_id) in {s for v in resumes for s in flatten(v)}
    tokens = await world.tokens_of(p.approval_id)
    assert await world.scan(tokens) == []


# --- T-RES-5: who may resume, and when -------------------------------------------------------------
async def test_an_undecided_request_is_not_resumed_and_a_second_resume_is_a_no_op(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    spies = spy_on_build_graph(monkeypatch)
    p = await world.park()
    invocations = lambda: sum(len(s.invocations) for s in spies)  # noqa: E731
    before = invocations()
    assert await world.resume(p) == "not_decided"  # awaiting_approval: nothing to resume
    assert invocations() == before and await world.durable.lease_is_free(p.ids["ticket_id"])

    await world.approve(p.approval_id, "sam")
    assert await world.resume(p) == "processed"
    after = invocations()
    assert await world.resume(p) == "closed"  # consumed: closed
    assert invocations() == after


async def test_a_second_resume_job_of_a_rejected_approval_finds_the_message_processed(
    world: World,
) -> None:
    p = await world.park()
    sam = await world.person("sam")
    response = await world.api.decide(sam, p.approval_id, "reject", comment="not eligible")
    assert response.status_code == 200 and world.resumes.resumes == [p.approval_id]
    assert await world.resume(p) == "processed"
    assert await world.resume(p) == "already_resumed"  # no closure for a rejection
    assert world.mcp.write_calls == [] and await world.mcp.credit_notes() == []
    ticket = await world.durable.ticket(p.ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("human_review", "approval_rejected")
    assert (await world.state_of(p.ids["ticket_id"], p.ids["message_id"]))[
        "approval_outcome"
    ] == "rejected"
    assert await world.closures(p.approval_id) == []  # the worker never closes a rejection


async def test_another_approvals_pending_interrupt_means_superseded_and_no_ainvoke(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Branch (i) of the resume job (S-R2-4): the thread is parked at the interrupt of ANOTHER
    approval id while the job names a decided request of the same message: never
    `ainvoke(None)` (it would re-raise that interrupt)."""
    spies = spy_on_build_graph(monkeypatch)
    p = await world.park()
    other = await world.add_round(p.message_id, p.ids["ticket_id"], 1, Spec.credit_note_1150())
    await world.approve(other, "sam")
    before = sum(len(s.invocations) for s in spies)
    assert await world.resume(other) == "superseded"
    assert sum(len(s.invocations) for s in spies) == before
    assert (await world.durable.message(p.ids["message_id"])).processed_at is None
    interrupts = await world.interrupts_of(p.ids["ticket_id"], p.ids["message_id"])
    assert [i.value for i in interrupts] == [{"approval_id": str(p.approval_id)}]  # untouched
    assert await world.effective_status(p.approval_id) == "awaiting_approval"


async def test_the_inbound_job_on_a_parked_message_does_not_invoke_the_graph(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    spies = spy_on_build_graph(monkeypatch)
    p = await world.park()
    w = await world.worker("W9")
    before = sum(len(s.invocations) for s in spies)
    assert await w.inbound(p.ids["message_id"]) == "awaiting_approval"
    assert sum(len(s.invocations) for s in spies) == before  # with None it would re-raise (R-1)
    assert await world.durable.lease_is_free(p.ids["ticket_id"]) and w.model.entered == 0

    await world.approve(p.approval_id, "sam")  # decided, the resume job has not run yet
    assert await w.inbound(p.ids["message_id"]) == "resume_enqueued"
    assert world.redis.enqueued == [
        ("resume_approval", (str(p.approval_id),), {"_job_id": f"resume:{p.approval_id}"})
    ]
    assert sum(len(s.invocations) for s in spies) == before
    assert (await world.durable.message(p.ids["message_id"])).processed_at is None


# --- D1: a message per thread ---------------------------------------------------------------------
async def test_a_second_message_runs_to_completion_while_the_first_is_parked(world: World) -> None:
    """T-RES-6 (and S12, T-RES-10): the parked approval does not hold the ticket. The second
    message is processed; the ticket keeps `awaiting_approval`; a second message that ends in
    human_review adds a flag instead of changing the status."""
    p = await world.park()
    ticket_id = p.ids["ticket_id"]
    status_before = (await world.durable.ticket(ticket_id)).status
    assert status_before == "awaiting_approval"

    second = await reply(world, p, "Where is our order with PO NH-4471?\n")
    w2 = await world.worker("W2", model=order_status_model())
    assert await w2.inbound(second["message_id"]) == "processed"
    assert (await world.durable.message(second["message_id"])).processed_at is not None
    assert (await world.durable.message(p.ids["message_id"])).processed_at is None
    assert (await world.durable.ticket(ticket_id)).status == "awaiting_approval"
    assert await world.effective_status(p.approval_id) == "awaiting_approval"

    third = await reply(world, p, "Any news?\n")
    w3 = await world.worker("W3")  # no model: the classification fails -> human_review
    assert await w3.inbound(third["message_id"]) == "processed"
    ticket = await world.durable.ticket(ticket_id)
    assert ticket.status == "awaiting_approval"  # S12: human_review does not move the status
    assert "review_requested" in ticket.flags

    await world.approve(p.approval_id, "sam")
    assert await world.resume(p) == "processed"  # the resumed run still finds its way
    assert len(await world.mcp.credit_notes()) == 1
    final = await world.durable.ticket(ticket_id)
    assert (final.status, final.status_reason) == (
        "human_review",
        "autonomy_review",
    )  # M6.3: L0, the reply is held for review


async def test_a_message_is_deferred_while_another_run_of_the_ticket_is_started_and_unfinished(
    world: World,
) -> None:
    """T-RES-6, second half: the DB ordering rule that replaces `ThreadBusy`: another message
    with a started run (a checkpoint exists), `processed_at` NULL and not parked defers."""
    first_ids, first_model = await world.claim_mail("1150.00")
    w1 = await world.worker("W1", model=first_model)

    async def die_in_the_sop(index: int) -> None:
        if index == 1:
            w1.saver.arm()

    first_model.hook = die_in_the_sop
    with pytest.raises(CRASH):
        await w1.inbound(first_ids["message_id"])
    assert (await world.durable.message(first_ids["message_id"])).processed_at is None

    reply_ids = await world.durable.deliver_mail(
        body="And the invoice?\n", in_reply_to=first_ids["rfc_message_id"]
    )
    world.messages.append(uuid.UUID(reply_ids["message_id"]))
    w2 = await world.worker("W2")
    with pytest.raises(Retry) as deferred:
        await w2.inbound(reply_ids["message_id"])
    assert (deferred.value.defer_score or 0) > 0
    assert w2.model.entered == 0 and await world.durable.lease_is_free(first_ids["ticket_id"])

    w1b = await world.worker("W1b", model=first_model)
    assert await w1b.inbound(first_ids["message_id"]) == "parked"  # resumed from its checkpoint
    w2b = await world.worker("W2b", model=order_status_model())
    assert await w2b.inbound(reply_ids["message_id"]) == "processed"  # a parked run does not block


# --- the other decisions ---------------------------------------------------------------------------
async def test_a_taken_over_request_resumes_to_human_review_without_executing(
    world: World,
) -> None:
    """D-TAKE (§6.4): after a takeover the agent does not execute; the resume goes `await_approval`
    -> `human_review` (`taken_over`), no revalidation, no write, no token minted."""
    p = await world.park()
    lee = await world.person("lee")
    response = await world.api.takeover(lee, p.ticket_id)
    assert response.status_code == 200, response.text
    assert world.resumes.resumes == [p.approval_id]
    assert await world.resume(p) == "processed"
    assert world.mcp.write_calls == [] and await world.mcp.credit_notes() == []
    assert await world.tokens_of(p.approval_id) == []
    assert await world.events(p.ids["ticket_id"], "approval.revalidated") == []
    state = await world.state_of(p.ids["ticket_id"], p.ids["message_id"])
    assert state["approval_outcome"] == "taken_over" and state["review_reason"] == "taken_over"
    ticket = await world.api.ticket_row(p.ticket_id)
    assert ticket["assignee_id"] is not None and ticket["status"] != "awaiting_approval"
    assert (await world.durable.message(p.ids["message_id"])).processed_at is not None


# --- two keys through the graph ---------------------------------------------------------------------
async def test_two_keys_are_needed_and_the_refund_is_executed_once_after_the_second(
    world: World,
) -> None:
    """06 "Large refunds need two keys" on the graph path of a claim: EUR 2,400.00 = USD 2,592
    (rule REF-TWO-KEY). fei alone leaves the interrupt pending (LG4); sam's key resumes."""
    p = await world.park("2400.00", resolution="a refund please")
    row = await world.row(p.approval_id)
    assert set(row["approvers_required"]) == {"finance", "supervisor"}
    assert row["actions"][0]["action_type"] == "issue_refund"

    first = await world.approve(p.approval_id, "fei")
    assert first.json()["status"] == "awaiting_approval"
    assert world.resumes.resumes == []  # nothing to resume yet
    interrupts = await world.interrupts_of(p.ids["ticket_id"], p.ids["message_id"])
    assert [i.value["approval_id"] for i in interrupts] == [str(p.approval_id)]
    assert (await world.durable.message(p.ids["message_id"])).processed_at is None
    assert world.mcp.write_calls == []

    second = await world.approve(p.approval_id, "sam")
    assert second.json()["status"] == "approved"
    assert await world.resume(p) == "processed"
    refunds = await world.mcp.refunds()
    assert [r["amount"]["amount_minor"] for r in refunds] == [240_000]
    (write,) = world.mcp.write_calls
    assert write.name == "issue_refund" and write.outcome == "ok"
    (token,) = await world.tokens_of(p.approval_id)
    claims = claims_of(token)
    assert set(claims["approver_roles"]) == {"finance", "supervisor"}
    assert len(set(claims["approver_ids"])) == 2  # two distinct people
    assert len(await world.events(p.ids["ticket_id"], "action.executed")) == 1


# --- D4 ---------------------------------------------------------------------------------------------
async def test_a_run_whose_only_proposal_is_invalid_executes_nothing_and_asks_nobody(
    world: World,
) -> None:
    """Agent decision 40 / m5b-plan §4.2 D4, as reachable after D-CLAIM-1 (M5.4e): a claims run
    proposes ONE action (the claim, or the money action on an existing claim), so a "valid
    sibling" cannot exist any more. The money action is made invalid here (its schema accepts
    nothing): nothing is executed, no approval is requested, the ticket goes to a human with the
    SOP's reason. The sibling rule itself is the route table of
    tests/unit/agent/test_m54c_graph_contract.py (T-GRAPH-1)."""
    ids, model = await world.claim_mail("1150.00")  # the claim exists: only the credit note
    schemas = await world.mcp.tool_schemas()
    schemas["issue_credit_note"] = {"type": "object", "properties": {}}
    w = await world.worker("W1", model=model, schemas=schemas)
    assert await w.inbound(ids["message_id"]) == "processed"
    ticket_id = ids["ticket_id"]
    invalid = await world.events(ticket_id, "sop.proposal_invalid")
    assert [e.payload["action_type"] for e in invalid] == ["issue_credit_note"]
    assert await world.requests_of(ids["message_id"]) == []
    assert world.mcp.write_calls == [] and await world.mcp.credit_notes() == []
    ticket = await world.durable.ticket(ticket_id)
    assert (ticket.status, ticket.status_reason) == ("human_review", "invalid_proposal")
    assert (await world.durable.message(ids["message_id"])).processed_at is not None


# --- legacy -----------------------------------------------------------------------------------------
async def test_a_legacy_1_1_run_resumed_under_1_2_never_enters_the_approval_nodes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T-RES-9: a run that started under graph 1.1 and is resumed by 1.2 code routes by the M5a
    rule: no request, no write, no interrupt."""
    pipeline_mod: Any = importlib.import_module("agent.pipeline")
    monkeypatch.setattr(pipeline_mod, "GRAPH_VERSION", "1.1")
    ids, model = await world.claim_mail("1150.00")
    w1 = await world.worker("W1", model=model)
    world.mcp.crash_before_call("get_refund_history")  # the last read of the SOP
    with pytest.raises(CRASH):
        await w1.inbound(ids["message_id"])
    monkeypatch.setattr(pipeline_mod, "GRAPH_VERSION", "1.2")
    w2 = await world.worker("W2", model=model)
    assert await w2.inbound(ids["message_id"]) == "processed"  # resumed on its own thread
    assert (await world.state_of(ids["ticket_id"], ids["message_id"]))["graph_version"] == "1.1"
    assert await world.requests_of(ids["message_id"]) == []
    assert world.mcp.write_calls == []
    assert await world.interrupts_of(ids["ticket_id"], ids["message_id"]) == []
    ticket = await world.durable.ticket(ids["ticket_id"])
    assert ticket.status != "awaiting_approval"
    assert (await world.durable.message(ids["message_id"])).processed_at is not None
