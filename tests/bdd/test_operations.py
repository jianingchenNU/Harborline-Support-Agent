# ruff: noqa: F403, PT018
"""features/10_resilience.feature and features/11_audit_observability.feature: outages, the
budget of a ticket, a killed worker, and what stays on record (M8.1, M8.2). A real SIGKILL is in
`tests/integration/test_sigkill_resume_pg.py`."""

from __future__ import annotations

import dataclasses
import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, parsers, scenario, then, when
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from agent.llm.ledger import Ledger, live_caps
from agent.llm.metered import MeteredChatModel
from agent.llm.router import StaticModelRouter
from common import tracing
from common.time import utcnow
from fakes.console_steps import *
from fakes.console_steps import Console
from fakes.fake_chat_model import FakeChatModel, FakeResponse
from fakes.live_demo_steps import *
from fakes.live_demo_steps import MODEL, PRICES
from fakes.live_demo_steps import _run as run_mail
from fakes.m7b6_env import events, ticket_of
from fakes.m54b_env import SigningKeys
from fakes.m54c_env import PhotosOnEveryTicket, WorkerDied, World
from fakes.m63_env import order_status_mail
from fakes.sop_env import FINISH, SopScriptModel, call, classification_for

WORKER_EVENTS = ("message.normalized", "reply.sent")  # the first and the last of a run
F10, F11 = "10_resilience.feature", "11_audit_observability.feature"


@scenario(F10, "All models unavailable routes to humans")
def test_all_models_unavailable() -> None: ...


@scenario(F10, "Per-ticket budget is enforced")
def test_per_ticket_budget() -> None: ...


@scenario(F10, "Worker crash resumes from the last checkpoint")
def test_worker_crash_resumes() -> None: ...


@scenario(F11, "Every decision is in the append-only audit log")
def test_every_decision_is_in_the_audit_log() -> None: ...


@scenario(F11, "Audit rows cannot be modified")
def test_audit_rows_cannot_be_modified() -> None: ...


@scenario(F11, "Traces link to tickets")
def test_traces_link_to_tickets() -> None: ...


@pytest.fixture
def mail_kind() -> str:
    """A product question: it uses a tool and searches the knowledge base."""
    return "product_info"


async def _order_mail(console: Console, tmp_path: Path, keys: SigningKeys) -> Any:
    world = await World.open(tmp_path, keys, api=console.env)
    console.world = world
    console.ids, worker = await order_status_mail(world)
    console.ticket = uuid.UUID(console.ids["ticket_id"])
    return worker


# --- 10: outages --------------------------------------------------------------------------------
@given("every model provider is unavailable")
def _outage(processing: dict[str, Any]) -> None:
    down = FakeChatModel(responses=[FakeResponse(error="unavailable")] * 20)
    processing["models"] = StaticModelRouter({"fast": down, "reasoning": down})


@then(parsers.parse('the ticket status is "{status}" with reason "{reason}"'))
@then(parsers.parse('the run stops with status "{status}" and reason "{reason}"'))
def _status(run: Any, console: Console, status: str, reason: str) -> None:
    ticket = run(ticket_of(console.env, console.ticket))
    assert (ticket["status"], ticket["status_reason"]) == (status, reason)


@then("no reply is sent")
def _nothing_sent(console: Console) -> None:
    assert console.deps.outbound.sent == []


# --- 10: the budget of one ticket ---------------------------------------------------------------
@given("the per-ticket budget is USD 0.50")
def _budget(processing: dict[str, Any]) -> None:
    # the limit of the day is out of the way: only the ticket's own may stop the run
    processing["caps"] = dataclasses.replace(live_caps(500_000), day_micro_usd=5_000_000)


@given("the fake model reports usage that reaches USD 0.50 mid-run")
def _usage(processing: dict[str, Any]) -> None:
    per_1000 = PRICES.cost_micro_usd(MODEL, input_tokens=0, output_tokens=1000)
    answer = classification_for("order_status")
    processing["model"] = SopScriptModel(
        responses=[],
        classification=answer.model_copy(
            update={"usage": {"input_tokens": 0, "output_tokens": 500_000 * 1000 // per_1000}}
        ),
        script=[call("get_order", ref="NH-4471"), FINISH],
    )


@when("the next LLM call is about to start")
def _next_call(
    run: Any,
    console: Console,
    processing: dict[str, Any],
    tmp_path: Path,
    signing_keys: SigningKeys,
) -> None:
    path = tmp_path / "ledger.jsonl"

    async def work() -> None:
        worker = await _order_mail(console, tmp_path, signing_keys)
        ledger = Ledger(
            path, PRICES, phase="M8", run_id="ticket", caps=processing["caps"], clock=utcnow
        )
        metered = MeteredChatModel(MODEL, processing["model"], ledger)
        router = StaticModelRouter({"fast": metered, "reasoning": metered})
        console.deps = await run_mail(worker, console.ids["message_id"], models=router)

    run(work())
    assert len(processing["model"].calls) == 1  # the classification; the next call was not made
    lines = [json.loads(x) for x in path.read_text().splitlines()]
    assert [x["type"] for x in lines] == ["reservation", "usage"]


# --- 10: a killed worker ------------------------------------------------------------------------
@given('a ticket run has completed node "classify"')
def _classified(run: Any, console: Console, tmp_path: Path, signing_keys: SigningKeys) -> None:
    async def work() -> None:
        worker = await _order_mail(console, tmp_path, signing_keys)
        assert console.world is not None
        console.world.mcp.crash_before_call("get_order")  # the step after `classify`
        with pytest.raises(WorkerDied):
            await worker.inbound(console.ids["message_id"])

    run(work())
    assert len(run(events(console.env, console.ticket, "message.classified"))) == 1


@when("the worker is killed and restarted")
def _killed(run: Any, console: Console, processing: dict[str, Any]) -> None:
    async def work() -> None:
        assert console.world is not None
        await console.world.restart_workers()
        processing["model"] = SopScriptModel(
            responses=[], script=[call("get_order", ref="NH-4471"), FINISH]
        )
        worker = await console.world.worker("W2", model=processing["model"])
        assert await worker.inbound(console.ids["message_id"]) == "processed"

    run(work())


@then('the run resumes after "classify" without re-classifying')
def _not_again(run: Any, console: Console, processing: dict[str, Any]) -> None:
    asked = {getattr(s, "__name__", str(s)) for s in processing["model"].structured_schemas}
    assert asked and not any("Classification" in name for name in asked), asked
    assert len(run(events(console.env, console.ticket, "message.classified"))) == 1
    assert len(run(events(console.env, console.ticket, "sop.started"))) == 1


# --- 11: the audit log --------------------------------------------------------------------------
@when("a damage claim ticket goes through classification, SOP, approval and sending")
def _claim(
    run: Any, console: Console, spans: Any, tmp_path: Path, signing_keys: SigningKeys
) -> None:
    async def work() -> None:
        world = await World.open(
            tmp_path,
            signing_keys,
            api=console.env,
            autonomy_for=lambda _i: "L1",
            evidence=PhotosOnEveryTicket(1),
        )
        console.world = world
        parked = await world.park("1150.00", photos=1, intent="damage_claim", claim_type="damage")
        console.ids, console.ticket = parked.ids, parked.ticket_id
        await world.approve(parked.approval_id, "sam")
        assert await (await world.worker("W2")).resume(parked.approval_id) == "processed"

    run(work())


@then(parsers.re("ticket_events contain, in order, (?P<listed>.+)"))
def _in_order(run: Any, console: Console, listed: str) -> None:
    wanted = json.loads(f"[{listed}]")
    stored = [e["type"] for e in run(events(console.env, console.ticket))]
    assert [t for t in stored if t in wanted] == wanted


@then("each event has actor, trace_id and policy_version where applicable")
def _who_and_why(run: Any, console: Console) -> None:
    stored = run(events(console.env, console.ticket))
    assert all(e["actor"] for e in stored)
    # the worker's events are in the trace of the message; the API is not traced
    first, last = (next(i for i, e in enumerate(stored) if e["type"] == t) for t in WORKER_EVENTS)
    traced = [e for e in stored[first : last + 1] if not e["actor"].startswith("user:")]
    assert {e["trace_id"] for e in traced} == {uuid.UUID(console.ids["message_id"]).hex}
    # the events of a policy calculation name the version of the policy
    calculated = [e for e in stored if e["type"] in ("sop.verdict", "approval.revalidated")]
    assert len(calculated) == 2
    for event in calculated:
        assert event["policy_version"] == event["payload"]["policy_version"] is not None


@when("a database user attempts to UPDATE a row in ticket_events")
def _update(
    run: Any,
    console: Console,
    processing: dict[str, Any],
    tmp_path: Path,
    signing_keys: SigningKeys,
) -> None:
    async def work() -> None:
        world = await World.open(tmp_path, signing_keys, api=console.env)
        console.world = world
        ids = await world.durable.deliver_mail()
        update = "UPDATE app.ticket_events SET actor = 'x' WHERE ticket_id = :t"
        async with world.durable.factory() as session:
            with pytest.raises(DBAPIError) as service:
                await session.execute(text(update), {"t": ids["ticket_id"]})
        with pytest.raises(DBAPIError) as owner:
            await console.env.owner_sql(update, t=ids["ticket_id"])
        processing["errors"] = [str(service.value), str(owner.value)]

    run(work())


@then("the database raises an error")
def _raises(processing: dict[str, Any]) -> None:
    service, owner = processing["errors"]
    assert "permission denied" in service  # the services have no right to change a row
    assert "append-only" in owner  # and the owner of the table is stopped by the trigger


# --- 11: traces ---------------------------------------------------------------------------------
@then('a root span "ticket.run" with attribute "ticket.id" exists')
def _root(console: Console, spans: Any) -> None:
    (root,) = [s for s in spans.get_finished_spans() if s.parent is None]
    assert root.name == "ticket.run"
    assert root.attributes["ticket.id"] == str(console.ticket)


@then("child spans exist for each executed node, LLM call, retrieval and MCP tool call")
def _children(run: Any, console: Console, spans: Any) -> None:
    async def nodes() -> set[str]:
        assert console.world is not None
        return {node for node, _ in await console.world.durable.effects(console.ids["message_id"])}

    done = spans.get_finished_spans()
    (root,) = [s for s in done if s.parent is None]
    assert {s.context.trace_id for s in done} == {root.context.trace_id}
    names = {s.name for s in done}
    assert {f"step {node}" for node in run(nodes())} <= names
    assert {f"model {MODEL}", "retrieval.search", "tool get_product"} <= names


@then("LLM spans include model name, input/output tokens and cost")
def _model_spans(spans: Any) -> None:
    calls = [s.attributes for s in spans.get_finished_spans() if s.name.startswith("model ")]
    assert calls
    for call_ in calls:
        assert call_[tracing.MODEL] == MODEL
        assert call_[tracing.TOKENS_IN] and call_[tracing.TOKENS_OUT]
        assert json.loads(call_[tracing.COST])["total"] > 0
