# ruff: noqa: PT018
"""Steps of 17_live_demo.feature about live mode (M8.1) and "Check the sender again" (M8.9), for
`from fakes.live_demo_steps import *` next to `fakes.console_steps`.

No model is real and no key exists here: "live mode" is the API with the settings of
`make demo-live` on the test database, the cost ledger is a file of the test, and the calls go to
a fake behind the metered model. What the pages say is tested in `apps/console/tests`."""

from __future__ import annotations

import dataclasses
import importlib
import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pytest_bdd import given, parsers, then, when

from agent.llm.ledger import BudgetRefused, Ledger, Usage, live_caps
from agent.llm.metered import MeteredChatModel
from agent.llm.prices import PriceTable
from agent.llm.router import StaticModelRouter
from common import tracing
from common.telemetry import setup_telemetry
from common.time import utcnow
from fakes.console_steps import Console, sign_in
from fakes.contacts import FakeContactLookup, contacts_for
from fakes.fake_chat_model import FakeChatModel
from fakes.llm_api import REPO
from fakes.m7b6_env import events, ticket_of
from fakes.m54b_env import SigningKeys
from fakes.m54c_env import World
from fakes.m61_env import kb_deps
from fakes.reply_steps import get, post, run_queued_jobs
from fakes.sop_env import FINISH, SopScriptModel, call, classification_for

PRICES = PriceTable.load(REPO / "evals" / "ledger" / "prices.yaml")
MODEL = "claude-sonnet-5-5"
FOUR_CENTS = {"input_tokens": 10_000, "max_output_tokens": 2_000}


class LiveLedger(Ledger):
    """The ledger of the live worker, in which every call may cost exactly USD 0.04."""

    def reserve(self, **call: Any) -> str:
        return super().reserve(**{**call, **FOUR_CENTS})


@dataclass
class Live:
    path: Path
    day: datetime = field(default_factory=utcnow)
    inner: FakeChatModel = field(default_factory=lambda: FakeChatModel(responses=[]))

    def ledger(self) -> LiveLedger:
        """As a worker that has just started: it knows only the file."""
        return LiveLedger(
            self.path, PRICES, phase="M8", run_id=uuid.uuid4().hex,
            caps=live_caps(500_000), clock=lambda: self.day,
        )  # fmt: skip

    def spend(self, micro_usd: int) -> None:
        ledger = Ledger(
            self.path, PRICES, phase="M8", run_id="before",
            caps=live_caps(500_000), clock=lambda: self.day,
        )  # fmt: skip
        rid = ledger.reserve(
            model=MODEL, input_tokens=1, max_output_tokens=1, suite="runtime", case_id="-"
        )
        tokens = (
            micro_usd * 1000 // PRICES.cost_micro_usd(MODEL, input_tokens=0, output_tokens=1000)
        )
        assert ledger.settle(rid, Usage(input_tokens=0, output_tokens=tokens)) == micro_usd

    def call(self) -> str:
        return self.ledger().reserve(
            model=MODEL, input_tokens=1, max_output_tokens=1, suite="runtime", case_id="-"
        )


@pytest.fixture
def live(tmp_path: Path) -> Live:
    return Live(tmp_path / "live-ledger.jsonl")


@given("the demo runs on recorded answers")
def _recorded(console: Console) -> None:
    console.env.start_app(model_mode="replay")


@given("live mode is on")
def _live(console: Console, live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    # the test database stands for the demo database
    monkeypatch.setattr("common.config.DEMO_DATABASE", console.env.settings.database)
    console.env.start_app(model_mode="live", runtime_ledger_path=live.path)


@given(parsers.parse("the live calls of today have cost USD 0.{cents:d}"))
def _spent(live: Live, cents: int) -> None:
    live.spend(cents * 10_000)


def _writes(run: Any, console: Console, name: str, buyer_id: str, order: str) -> Any:
    body = {"buyer_id": buyer_id, "subject": f"Order {order}", "text": f"Where is {order}?"}
    return post(run, console, name, "/v1/live/mails", body)


@when(parsers.parse('"{name}" tries to write a mail as a buyer'))
def _tries(run: Any, console: Console, name: str) -> None:
    _writes(run, console, name, "B-17873", "FI-1007")


@then(parsers.parse("the request gets status {status:d}"))
def _status(console: Console, status: int) -> None:
    assert console.response is not None and console.response.status_code == status


@then("no live model is called")
def _nothing_called(run: Any, console: Console, live: Live) -> None:
    assert console.env.enqueuer.inbound == [] and not live.path.exists()
    mode = get(run, console, console.last, "/v1/live").json()
    assert (mode["on"], mode["spent"]) == (False, None)


# --- a mail written as a buyer -------------------------------------------------------------------
@when(parsers.parse('"{name}" writes a mail about the order "{order}" as the buyer "{buyer}"'))
def _writes_as(run: Any, console: Console, name: str, order: str, buyer: str) -> None:
    items = get(run, console, name, "/v1/live/buyers").json()["items"]
    (chosen,) = [b for b in items if b["name"] == buyer]
    assert order in [o["po_no"] for o in chosen["orders"]]
    response = _writes(run, console, name, chosen["buyer_id"], order)
    assert response.status_code == 200, response.text
    console.ticket = uuid.UUID(response.json()["ticket_id"])
    console.before = {"buyer": chosen, "order": order}


@then(parsers.parse('a ticket of the buyer "{buyer}" exists'))
def _ticket_exists(
    run: Any, console: Console, tmp_path: Path, signing_keys: SigningKeys, buyer: str
) -> None:
    """The queued job runs, with the demo's contact in the ERP."""
    chosen, order = console.before["buyer"], console.before["order"]
    assert chosen["name"] == buyer
    contacts = {chosen["email"]: ("C-1", chosen["buyer_id"], True)}

    async def work() -> None:
        world = await World.open(
            tmp_path, signing_keys, api=console.env, autonomy_for=lambda _i: "L0"
        )
        console.world = world
        model = SopScriptModel(
            responses=[],
            classification=classification_for("order_status"),
            script=[call("get_order", ref=order), FINISH],
            extract_facts={},
        )
        worker = await world.worker("W1", model=model)
        await _run(
            worker,
            console.env.enqueuer.inbound[-1],
            contacts=FakeContactLookup(contacts),
            object_store=console.env.store,
        )

    run(work())
    assert run(ticket_of(console.env, console.ticket))["buyer_id"] == chosen["buyer_id"]


async def _run(worker: Any, message_id: Any, **deps: Any) -> Any:
    changed = dataclasses.replace(worker.deps, **deps)
    build: Any = importlib.import_module("agent.pipeline").build_pipeline
    worker.ctx["pipeline"] = build(changed, checkpointer=worker.saver)
    assert await worker.inbound(str(message_id)) == "processed"
    return changed


@then("the agent works on the ticket")
def _works(run: Any, console: Console) -> None:
    (started,) = run(events(console.env, console.ticket, "sop.started"))
    assert started["payload"]["sop_id"] == "SOP-ORD-01"


# --- the money of the day ------------------------------------------------------------------------
@when("a mail needs a call that may cost USD 0.04")
def _needs_a_call(
    run: Any, console: Console, live: Live, tmp_path: Path, signing_keys: SigningKeys
) -> None:
    async def work() -> None:
        world = await World.open(tmp_path, signing_keys, api=console.env)
        console.world = world
        ids = await world.durable.deliver_mail()
        console.ticket = uuid.UUID(ids["ticket_id"])
        world.tickets.append(console.ticket)
        model = MeteredChatModel(MODEL, live.inner, live.ledger())
        router = StaticModelRouter({"fast": model, "reasoning": model})
        await _run(await world.worker("W1"), ids["message_id"], models=router)

    run(work())


@then("the call is not made")
def _not_made(live: Live) -> None:
    assert live.inner.calls == []
    assert len(live.path.read_text().splitlines()) == 2  # the cost from before, nothing new


@then(parsers.parse('the ticket is in review with the reason "{reason}"'))
def _in_review(run: Any, console: Console, reason: str) -> None:
    ticket = run(ticket_of(console.env, console.ticket))
    assert (ticket["status"], ticket["status_reason"]) == ("human_review", reason)


@then("the console says that the money for today is used up")
def _used_up(run: Any, console: Console) -> None:
    sign_in(run, console, "lee")
    assert get(run, console, "lee", "/v1/live").json()["used_up"] is True


@when("the worker is started again")
def _restart() -> None:
    """`Live.ledger` makes a new one for every call: only the file is left."""


@then("a call that may cost USD 0.04 is not made")
def _refused(live: Live) -> None:
    with pytest.raises(BudgetRefused) as refused:
        live.call()
    assert refused.value.reason == "day_cap"


@then("on the next day the same call is made")
def _next_day(live: Live) -> None:
    live.day += timedelta(days=1)
    assert live.call()


@when(parsers.parse('"{name}" opens the ticket list in the console'))
def _opens(run: Any, console: Console, name: str) -> None:
    sign_in(run, console, name)
    get(run, console, name, "/v1/tickets")
    console.listed = get(run, console, name, "/v1/live").json()


@then("the page says that live mode is on")
def _says_on(console: Console) -> None:
    assert console.listed is not None and console.listed["on"] is True


@then(parsers.parse("the page shows USD 0.{spent:d} of USD 0.{limit:d}"))
def _shows(console: Console, spent: int, limit: int) -> None:
    assert console.listed is not None
    assert console.listed["spent"] == {"amount_minor": spent, "currency": "USD"}
    assert console.listed["limit"] == {"amount_minor": limit, "currency": "USD"}


# --- traces --------------------------------------------------------------------------------------
@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    tracing.use(
        setup_telemetry(
            "test", "none", extra_exporters=[exporter],
            redactor=tracing.allowed_only, id_generator=tracing.MessageTraceIds(),
        )
    )  # fmt: skip
    yield exporter
    tracing.use(None)


@given("tracing is on")
def _tracing(spans: InMemorySpanExporter) -> None:
    """The exporter keeps what Langfuse would get."""


@pytest.fixture
def mail_kind() -> str:
    return "order_status"


@pytest.fixture
def processing() -> dict[str, Any]:
    """What a scenario prepares for the run: `models` replaces the scripted ones."""
    return {}


@when("a ticket is processed")
def _processed(
    run: Any,
    console: Console,
    live: Live,
    spans: InMemorySpanExporter,
    mail_kind: str,
    processing: dict[str, Any],
    tmp_path: Path,
    signing_keys: SigningKeys,
) -> None:
    tool = {"order_status": call("get_order", ref="NH-4471")}
    script = [tool.get(mail_kind, call("get_product", sku="85123A")), FINISH]
    model = SopScriptModel(
        responses=[], classification=classification_for(mail_kind), script=script
    )
    ledger = Ledger(
        live.path, PRICES, phase="M8", run_id="traced", caps=live_caps(500_000), clock=utcnow
    )
    metered = MeteredChatModel(MODEL, model, ledger)
    models = processing.get("models") or StaticModelRouter({"fast": metered, "reasoning": metered})

    async def work() -> None:
        world = await World.open(
            tmp_path, signing_keys, api=console.env, autonomy_for=lambda _i: "L1"
        )
        console.world = world
        console.ids = await world.durable.deliver_mail()
        console.ticket = uuid.UUID(console.ids["ticket_id"])
        world.tickets.append(console.ticket)
        world.messages.append(uuid.UUID(console.ids["message_id"]))
        worker = await world.worker("W1", model=model)
        spans.clear()
        console.deps = await _run(worker, console.ids["message_id"], models=models, **kb_deps())

    run(work())


@then("its trace has the steps, the tools, the tokens and the cost")
def _trace_has(run: Any, console: Console, spans: InMemorySpanExporter) -> None:
    trace_id = uuid.UUID(console.ids["message_id"]).hex
    mine = [
        s
        for s in spans.get_finished_spans()
        if s.context and f"{s.context.trace_id:032x}" == trace_id
    ]
    names = {s.name for s in mine}
    assert {"ticket.run", "step classify", "step send_reply", "tool get_order"} <= names
    calls = [dict(s.attributes or {}) for s in mine if s.name == f"model {MODEL}"]
    assert calls
    for call_ in calls:
        assert call_[tracing.TOKENS_IN] and call_[tracing.TOKENS_OUT]
        assert json.loads(str(call_[tracing.COST]))["total"] > 0
    (sent,) = run(events(console.env, console.ticket, "reply.sent"))
    assert sent["trace_id"] == trace_id


@then("the trace has no text of the mail or of the reply")
def _trace_has_no_text(console: Console, spans: InMemorySpanExporter) -> None:
    (sent,) = console.deps.outbound.sent
    dumped = "".join(s.to_json() for s in spans.get_finished_spans())
    assert console.world is not None
    for text in ("NH-4471", "Order question", console.world.durable.address):
        assert text not in dumped
    for line in filter(None, (x.strip() for x in sent.body_text.splitlines())):
        assert line == "--" or line not in dumped


# --- the sender again ----------------------------------------------------------------------------
@given(parsers.parse('a ticket from an unverified sender that "{name}" has taken'))
def _unverified(
    run: Any, console: Console, tmp_path: Path, signing_keys: SigningKeys, name: str
) -> None:
    async def work() -> None:
        world = await World.open(tmp_path, signing_keys, api=console.env)
        console.world = world
        console.ids = await world.durable.deliver_mail()
        console.ticket = uuid.UUID(console.ids["ticket_id"])
        world.tickets.append(console.ticket)
        model = SopScriptModel(
            responses=[], classification=classification_for("order_status"), script=[FINISH],
            extract_facts={},
        )  # fmt: skip
        worker = await world.worker("W1", model=model)
        console.deps = await _run(worker, console.ids["message_id"], contacts=FakeContactLookup({}))
        console.port = console.deps.outbound

    run(work())
    check: Any = importlib.import_module("worker.sender").check_again
    console.env.enqueuer.sender_check = lambda message, user: check(console.deps, message, user)
    sign_in(run, console, name)
    taken = post(run, console, name, f"/v1/tickets/{console.ticket}/takeover", None)
    assert taken.status_code == 200, taken.text
    assert _target(run, console, name)["to_addr"] is None
    console.before = run(_state(console))


async def _state(console: Console) -> dict[str, Any]:
    ticket = await ticket_of(console.env, console.ticket)
    return {
        "status": ticket["status"],
        "runs": len(await events(console.env, console.ticket, "message.classified")),
        "queued": len(console.env.enqueuer.inbound),
    }


def _target(run: Any, console: Console, name: str) -> dict[str, Any]:
    return get(run, console, name, f"/v1/tickets/{console.ticket}/reply-target").json()


@given("the sender has been added as a contact of a buyer in the ERP")
def _added(console: Console) -> None:
    assert console.world is not None
    console.deps.contacts.contacts.update(contacts_for(console.world.durable.address))


@when(parsers.parse('"{name}" checks the sender again'))
def _checks(run: Any, console: Console, name: str) -> None:
    message = console.ids["message_id"]
    url = f"/v1/tickets/{console.ticket}/messages/{message}/sender-check"
    response = post(run, console, name, url, None)
    assert response.status_code == 200, response.text
    (event,) = run(events(console.env, console.ticket, "sender.checked_again"))
    assert event["actor"] == console.users[name].actor


def _replies(run: Any, console: Console, name: str) -> Any:
    body = {
        "reply_id": str(uuid.uuid4()),
        "message_id": console.ids["message_id"],
        "reply_text": "Hello Anna, thank you for your message. A colleague will call you.",
    }
    return post(run, console, name, f"/v1/tickets/{console.ticket}/replies", body)


@then(parsers.parse('"{name}" can send a reply to the registered address'))
def _can_send(run: Any, console: Console, name: str) -> None:
    assert console.response is not None and console.world is not None
    assert console.response.json() == {"checked": True, "can_reply": True, "reasons": []}
    console.listed = run(_state(console))
    address = console.world.durable.address
    assert _target(run, console, name)["to_addr"] == address
    assert _replies(run, console, name).status_code == 200
    run_queued_jobs(run, console)
    assert [m.to for m in console.port.sent] == [address]


@then("the agent does not start working on the ticket")
def _no_run(console: Console) -> None:
    assert console.listed == console.before


@then("the page says why the sender is not verified")
def _says_why(console: Console) -> None:
    assert console.response is not None
    want = {"checked": True, "can_reply": False, "reasons": ["contact_not_found"]}
    assert console.response.json() == want


@then(parsers.parse('"{name}" cannot send a reply on the ticket'))
def _cannot_send(run: Any, console: Console, name: str) -> None:
    refused = _replies(run, console, name)
    assert (refused.status_code, refused.json()["error"]) == (409, "no_verified_address")
