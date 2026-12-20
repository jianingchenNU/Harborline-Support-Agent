"""M5.1c: every terminal route of a non-automatic inbound message leaves an effect or a flag a
human can see.

Owner note 1 (M5.1, ruling 2026-12-17 at the M3 merge): "no inbound buyer message may end
without an effect on a ticket or a flag a human can see; this covers the reply that arrives
while its ticket is being closed".

One parametrized table, `ROUTES`: M5.2 appends its routes (a new `Route` row, nothing else).
Each route arranges rows through the real webhook, runs the real worker job and graph with fake
models, and the test checks the ticket the message ENDS on:
- visible effect = status, priority, sla_due_at or updated_at differ from the state before the
  run, and the ticket is not `closed` (a closed ticket is out of every inbox: bumping its
  updated_at is not an effect a human sees); a ticket the worker created has the baseline
  "new, no priority, no due time, updated_at = created_at";
- OR flag = the ticket carries a flag AND an event other than the webhook's `message.received`,
  `sender.identified` and `message.classified` names the message (`ticket.unverified_reply`,
  `ticket.cross_account_reference`, `message.moved`, ...);
- and the job ended "processed".
Automatic mail is not in this table (its effect is `new → closed` or `message.auto_ignored`,
tested in test_auto_ignored_and_moved.py).
"""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from common.errors import Unavailable
from fakes.classify_env import classification_response, invalid_json_response
from fakes.contacts import (
    ANNA,
    BUYER_A,
    OTHER_BUYER_CONTACT,
    FakeContactLookup,
)
from fakes.durable_env import (
    FlakySaver,
    HookedContacts,
    SimulatedCrash,
    classify_hook_model,
    make_deps,
)
from fakes.eml import FAILING_AUTH_RESULTS, load_eml
from fakes.fake_chat_model import FakeChatModel, FakeResponse
from fakes.intake_env import FIXED_NOW, IntakeEnv
from fakes.m51c_env import AUTO_HEADERS, Snap, close_ticket, deliver, snap
from fakes.m52_env import FlakyContacts

pytestmark = pytest.mark.integration

KYSTBO_AUTH = (
    "mx.harborline.example; spf=pass smtp.mailfrom=kystbo.example;"
    " dkim=pass header.d=kystbo.example",
)
EVIL_AUTH = (
    "mx.harborline.example; spf=pass smtp.mailfrom=evil.example; dkim=pass header.d=evil.example",
)
STRANGER = "mallory@evil.example"
NOT_AN_EFFECT = frozenset({"message.received", "sender.identified", "message.classified"})
Runner = Callable[[IntakeEnv, "Armed", pytest.MonkeyPatch], Awaitable[str]]


@dataclass
class Armed:
    message_id: str
    process: dict[str, Any] = field(default_factory=dict[str, Any])  # kwargs of IntakeEnv.process
    runner: Runner | None = None  # replaces IntakeEnv.process (returns the job's result)


@dataclass(frozen=True)
class Route:
    name: str
    arrange: Callable[[IntakeEnv], Awaitable[Armed]]
    # when set, the ticket the message ends on must be in `status` (default human_review) with
    # this reason
    status_reason: str | None = None
    status: str = "human_review"
    # M5.4c: the run asks for an approval and PARKS: the job returns "parked", the message is not
    # processed yet and the ticket is `awaiting_approval` (the visible effect)
    parks: bool = False


async def existing(env: IntakeEnv, status: str, **kw: Any) -> Any:
    fields: dict[str, Any] = {
        "buyer_id": BUYER_A,
        "primary_intent": "order_status",
        "priority": "normal",
        "sla_due_at": FIXED_NOW + timedelta(days=1),
        "updated_at": FIXED_NOW - timedelta(hours=3),
    }
    fields.update(kw)
    return await env.add_ticket(status=status, **fields)


# --- the routes ------------------------------------------------------------------------------
async def r_model_unavailable(env: IntakeEnv) -> Armed:
    response = await env.deliver(load_eml("german_order_question.eml"))  # translation fails
    assert response.status_code == 200, response.text
    return Armed(
        response.json()["message_id"],
        {"fast": FakeChatModel(responses=[FakeResponse(error="unavailable")])},
    )


async def r_erp_unavailable(env: IntakeEnv) -> Armed:
    ids = await deliver(env, "rt-eu")
    return Armed(ids["message_id"], {"contacts": FakeContactLookup(error=Unavailable("down"))})


async def r_cross_buyer(env: IntakeEnv) -> Armed:
    ticket = await existing(env, "awaiting_customer")
    ids = await deliver(
        env, "rt-cb", ticket=ticket, sender=OTHER_BUYER_CONTACT, auth_results=KYSTBO_AUTH
    )
    return Armed(ids["message_id"])


async def r_schema_error(env: IntakeEnv) -> Armed:
    ids = await deliver(env, "rt-se")
    return Armed(
        ids["message_id"], {"classify": [invalid_json_response(), invalid_json_response()]}
    )


async def r_low_confidence(env: IntakeEnv) -> Armed:
    ids = await deliver(env, "rt-lc")
    return Armed(ids["message_id"], {"classify": [classification_response("other", 0.41)]})


async def run_graph_version(env: IntakeEnv, armed: Armed, mp: pytest.MonkeyPatch) -> str:
    """A pending run (crash after classify's effect) resumed under another MAJOR graph version."""
    lease_mod: Any = importlib.import_module("agent.runs.lease")
    pipeline_mod: Any = importlib.import_module("agent.pipeline")
    job: Any = importlib.import_module("worker.main").process_inbound_message
    mid = UUID(armed.message_id)
    ticket_id = (await env.message(mid)).ticket_id
    mp.setattr(pipeline_mod, "GRAPH_VERSION", "1.0")
    saver = FlakySaver()

    async def arm(index: int) -> None:
        saver.arm()

    deps = make_deps(
        store=env.store,
        session_factory=env.factory,
        fast=classify_hook_model(arm),
        contacts=HookedContacts(),
        clock=lambda: env.now,
    )
    lease = await lease_mod.acquire(
        env.factory, ticket_id=ticket_id, message_id=mid, holder="W1", now=env.now
    )
    assert lease is not None
    with pytest.raises(SimulatedCrash):
        await pipeline_mod.build_pipeline(deps, checkpointer=saver)(mid, lease)
    await lease_mod.release(env.factory, lease, now=env.now)

    mp.setattr(pipeline_mod, "GRAPH_VERSION", "2.0")
    deps = make_deps(
        store=env.store,
        session_factory=env.factory,
        fast=classify_hook_model(),
        contacts=HookedContacts(),
        clock=lambda: env.now,
    )
    ctx = {
        "session_factory": env.factory,
        "pipeline": pipeline_mod.build_pipeline(deps, checkpointer=saver),
        "holder": "W2",
        "clock": lambda: env.now,
    }
    return await job(ctx, armed.message_id)


async def r_graph_version(env: IntakeEnv) -> Armed:
    ids = await deliver(env, "rt-gv")
    return Armed(ids["message_id"], runner=run_graph_version)


async def r_unverified_reply(env: IntakeEnv) -> Armed:
    ticket = await existing(env, "triaged")
    ids = await deliver(env, "rt-ur", ticket=ticket, sender=STRANGER, auth_results=EVIL_AUTH)
    return Armed(ids["message_id"])


async def r_second_unverified_reply(env: IntakeEnv) -> Armed:
    ticket = await existing(env, "triaged")
    first = await deliver(env, "rt-ur2a", ticket=ticket, sender=STRANGER, auth_results=EVIL_AUTH)
    await env.process(first["message_id"])
    assert "unverified_reply" in (await env.ticket(ticket.id)).flags
    second = await deliver(env, "rt-ur2b", ticket=ticket, sender=STRANGER, auth_results=EVIL_AUTH)
    return Armed(second["message_id"])


async def r_verified_new(env: IntakeEnv) -> Armed:
    return Armed((await deliver(env, "rt-vn"))["message_id"])


async def r_verified_triaged(env: IntakeEnv) -> Armed:
    ticket = await existing(env, "triaged")
    return Armed((await deliver(env, "rt-vt", ticket=ticket))["message_id"])


async def r_verified_resolved(env: IntakeEnv) -> Armed:
    ticket = await existing(env, "resolved", updated_at=FIXED_NOW - timedelta(days=3))
    return Armed((await deliver(env, "rt-vr", ticket=ticket))["message_id"])


async def r_verified_human_owned(env: IntakeEnv) -> Armed:
    ticket = await existing(env, "human_review")
    return Armed((await deliver(env, "rt-vh", ticket=ticket))["message_id"])


async def r_verified_low_confidence_on_human_owned(env: IntakeEnv) -> Armed:
    ticket = await existing(env, "human_review")
    ids = await deliver(env, "rt-vlh", ticket=ticket)
    return Armed(ids["message_id"], {"classify": [classification_response("other", 0.41)]})


async def r_moved_from_ticket_closed_by_a_human(env: IntakeEnv) -> Armed:
    ticket = await existing(env, "awaiting_customer")
    ids = await deliver(env, "rt-mv1", ticket=ticket)
    await close_ticket(env, str(ticket.id))
    return Armed(ids["message_id"])


async def r_moved_from_ticket_closed_by_automatic_mail(env: IntakeEnv) -> Armed:
    auto = await deliver(env, "rt-mv2a", extra_headers=AUTO_HEADERS)
    reply = await deliver(env, "rt-mv2b", in_reply_to=auto["rfc_message_id"])
    await env.process(auto["message_id"], classify=[])
    return Armed(reply["message_id"])


async def r_moved_from_ticket_resolved_over_14_days(env: IntakeEnv) -> Armed:
    ticket = await existing(env, "resolved", updated_at=FIXED_NOW - timedelta(days=13))
    ids = await deliver(env, "rt-mv3", ticket=ticket)
    env.now = FIXED_NOW + timedelta(days=2)
    return Armed(ids["message_id"])


# --- the routes the SOP nodes add (M5.2): each ends in human_review with an SOP reason ----------
def sop_route(
    reason: str, *, intent: str = "order_status", script: list[Any], mode: str = "real", **kw: Any
) -> Callable[[IntakeEnv], Awaitable[Armed]]:
    async def arrange(env: IntakeEnv) -> Armed:
        sop_env: Any = importlib.import_module("fakes.sop_env")
        ids = await deliver(env, f"rt-sop-{reason}")
        mcp = sop_env.default_mcp()
        mcp.mode = mode
        reasoning = sop_env.SopScriptModel(responses=[], script=script, **kw)
        return Armed(
            ids["message_id"],
            {
                "classify": [classification_response(intent, 0.93)],
                "mcp": mcp,
                "reasoning": reasoning,
            },
        )

    return arrange


def _call(name: str, **arguments: Any) -> Any:
    return importlib.import_module("fakes.sop_env").call(name, **arguments)


def model_route(
    reason: str,
    *,
    intent: str,
    script: list[Any],
    facts: dict[str, Any] | None = None,
    verified: bool = True,
) -> Callable[[IntakeEnv], Awaitable[Armed]]:
    """A route whose ONE fake model serves every role (classifier, gather, extraction), so a
    test can say what the buyer stated (`facts`) and whether the sender is verified."""

    async def arrange(env: IntakeEnv) -> Armed:
        sop_env: Any = importlib.import_module("fakes.sop_env")
        router: Any = importlib.import_module("agent.llm.router").StaticModelRouter
        ids = await deliver(
            env, f"rt-m52-{reason}", auth_results=None if verified else FAILING_AUTH_RESULTS
        )
        model = sop_env.SopScriptModel(
            responses=[],
            classification=sop_env.classification_for(intent),
            script=script,
            extract_facts=facts or {},
        )
        return Armed(
            ids["message_id"],
            {"router": router({"fast": model, "reasoning": model}), "mcp": sop_env.default_mcp()},
        )

    return arrange


def action_route(
    reason: str, *, status: str, flags: tuple[str, ...] = ()
) -> Callable[[IntakeEnv], Awaitable[Armed]]:
    """M5.2 part 2b: a cancellation of an order in `status` (the MCP reports it so, see
    `fakes.m52b_env`); the gate turns the engine's verdict into `action_proposed`,
    `action_blocked` or `escalation_required`. Nothing is executed (a write tool reaching
    the recording MCP fails the run)."""

    async def arrange(env: IntakeEnv) -> Armed:
        sop_env: Any = importlib.import_module("fakes.sop_env")
        m52b: Any = importlib.import_module("fakes.m52b_env")
        router: Any = importlib.import_module("agent.llm.router").StaticModelRouter
        ids = await deliver(env, f"rt-act-{reason}")
        mcp = sop_env.default_mcp()
        m52b.arm_order(mcp, status=status, flags=flags)
        script = [
            _call("get_order", ref="NH-4471"),
            _call("get_buyer_profile"),
            _call("get_fx_rate", **{"from": "EUR", "to": "USD"}),
            sop_env.FINISH,
        ]
        model = sop_env.SopScriptModel(
            responses=[],
            classification=sop_env.classification_for("order_cancellation"),
            script=script,
        )
        return Armed(
            ids["message_id"],
            {"router": router({"fast": model, "reasoning": model}), "mcp": mcp},
        )

    return arrange


async def r_threaded_reply_lookup_unavailable(env: IntakeEnv) -> Armed:
    ticket = await existing(env, "triaged")
    ids = await deliver(env, "rt-lu", ticket=ticket)
    return Armed(ids["message_id"], {"contacts": FlakyContacts()})  # never answers


# M5.2: one `Route` per terminal route the SOP nodes add.
SOP_ROUTES: list[Route] = [
    Route(
        "human_review/sop_step_budget_exceeded",
        sop_route(
            "sbe",
            intent="shipping_docs_request",
            script=[_call("list_documents", so_no="SO-2026-01842")],
            repeat_last=True,
        ),
    ),
    Route(
        "human_review/sop_tool_not_allowed_loop",
        sop_route(
            "tna", script=[_call("issue_refund", so_no="SO-2026-01842", amount=1)], repeat_last=True
        ),
    ),
    Route(
        "human_review/sop_erp_unavailable",
        sop_route("eu", script=[_call("get_order", ref="NH-4471")], mode="unavailable"),
    ),
    Route("human_review/sop_needs_info", sop_route("ni", script=[])),
    # M5.2 part 2a: each new review reason of an SOP run, and the lookup outage of a reply
    Route(
        "human_review/sop_buyer_message_needs_reply",
        model_route("bmnr", intent="auto_reply_or_noise", script=[]),
    ),
    Route(
        "human_review/sop_unsupported_change",
        model_route(
            "uc",
            intent="order_modification",
            script=[_call("get_order", ref="NH-4471")],
            facts={"requested_change": "ship it to Hamburg", "change_kind": "ship_to"},
        ),
    ),
    Route(
        "human_review/sop_unverified_sender",
        model_route("us", intent="order_status", script=[], verified=False),
    ),
    Route("lookup_unavailable_on_a_threaded_reply", r_threaded_reply_lookup_unavailable),
    # M5.2 part 2b: the three review reasons of the risk gate
    # M5.4c: the `action_proposed` reason of M5a became a pending approval (m5b-plan 4.2)
    Route(
        "awaiting_approval/action_proposed",
        action_route("ap", status="IN_PRODUCTION"),
        parks=True,
    ),
    Route(
        "human_review/action_blocked",
        action_route("ab", status="SHIPPED"),
        status_reason="action_blocked",
    ),
    # M5.5: the gate's `escalation_required` is now the `escalate` node (reason `verdict_escalate`)
    Route(
        "escalated/verdict_escalate",
        action_route("er", status="ARCHIVED"),
        status="escalated",
        status_reason="verdict_escalate",
    ),
]


# --- M5.5: the routes the `escalate` node adds (T-ESC-6) ---------------------------------------
def escalation_route(
    reason: str,
    *,
    text: str,
    intent: str | None = None,
    existing_status: str | None = None,
    outsider: bool = False,
) -> Callable[[IntakeEnv], Awaitable[Armed]]:
    """A mail whose classifier answer (or text, for the sanctions screen) escalates."""
    m55: Any = importlib.import_module("fakes.m55_env")

    async def arrange(env: IntakeEnv) -> Armed:
        ticket = None if existing_status is None else await existing(env, existing_status)
        ids = await deliver(
            env,
            f"rt-m55-{reason}",
            ticket=ticket,
            body=text,
            sender=STRANGER if outsider else ANNA,
            auth_results=EVIL_AUTH if outsider else None,
        )
        return Armed(
            ids["message_id"],
            {"classify": [classification_response(intent or m55.intent_for(text), 0.93)]},
        )

    return arrange


_M55: Any = importlib.import_module("fakes.m55_env")
ESCALATION_ROUTES: list[Route] = [
    Route(
        "escalated/payment_details_change",
        escalation_route("pdc", text=_M55.BANK_TEXT),
        status="escalated",
        status_reason="payment_details_change",
    ),
    Route(
        "escalated/legal_or_chargeback",
        escalation_route("loc", text=_M55.LEGAL_TEXTS[0]),
        status="escalated",
        status_reason="legal_or_chargeback",
    ),
    Route(
        "escalated/sanctions_hit",
        escalation_route("sh", text=_M55.SANCTIONS_TEXT),
        status="escalated",
        status_reason="sanctions_hit",
    ),
    Route(
        "escalated/payment_details_change_on_triaged_ticket",
        escalation_route("pdc2", text=_M55.BANK_TEXT, existing_status="triaged"),
        status="escalated",
        status_reason="payment_details_change",
    ),
    # an outsider cannot change the ticket: a visible flag (`escalation_signal`) and its event
    Route(
        "outsider_payment_details_change_flag_only",
        escalation_route("o-pdc", text=_M55.BANK_TEXT, existing_status="triaged", outsider=True),
    ),
    Route(
        "outsider_legal_flag_only",
        escalation_route(
            "o-loc", text=_M55.LEGAL_TEXTS[1], existing_status="triaged", outsider=True
        ),
    ),
    Route(
        "outsider_sanctions_hit_flag_only",
        escalation_route(
            "o-sh", text=_M55.SANCTIONS_TEXT, existing_status="triaged", outsider=True
        ),
    ),
]
ROUTES: list[Route] = [
    Route("human_review/model_unavailable", r_model_unavailable),
    Route("human_review/erp_unavailable", r_erp_unavailable),
    Route("human_review/cross_buyer_sender", r_cross_buyer),
    Route("human_triage/classification_schema_error", r_schema_error),
    Route("human_triage/low_confidence", r_low_confidence),
    Route("human_review/graph_version_incompatible", r_graph_version),
    Route("unverified_reply_on_existing_ticket", r_unverified_reply),
    Route("second_unverified_reply_flag_already_set", r_second_unverified_reply),
    Route("verified_classified_on_new_ticket", r_verified_new),
    Route("verified_classified_on_triaged_ticket", r_verified_triaged),
    Route("verified_classified_on_resolved_ticket", r_verified_resolved),
    Route("verified_classified_on_human_owned_ticket", r_verified_human_owned),
    Route(
        "verified_low_confidence_on_human_owned_ticket", r_verified_low_confidence_on_human_owned
    ),
    Route("moved_from_ticket_closed_by_a_human", r_moved_from_ticket_closed_by_a_human),
    Route(
        "moved_from_ticket_closed_by_automatic_mail", r_moved_from_ticket_closed_by_automatic_mail
    ),
    Route("moved_from_ticket_resolved_over_14_days", r_moved_from_ticket_resolved_over_14_days),
    *SOP_ROUTES,
    *ESCALATION_ROUTES,
]


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r.name)
async def test_the_route_leaves_an_effect_or_a_flag_a_human_can_see(
    intake: IntakeEnv, monkeypatch: pytest.MonkeyPatch, route: Route
) -> None:
    armed = await route.arrange(intake)
    assert armed.message_id
    original = (await intake.message(armed.message_id)).ticket_id
    before: Snap = await snap(intake, original)

    expect = "parked" if route.parks else "processed"
    if armed.runner is not None:
        assert await armed.runner(intake, armed, monkeypatch) == expect
    else:
        await intake.process(armed.message_id, expect=expect, **armed.process)

    message = await intake.message(armed.message_id)
    assert (message.processed_at is None) == route.parks  # a parked message is processed at END
    final = message.ticket_id
    after = await snap(intake, final)
    if final != original:  # the worker created the ticket: its baseline is "just opened"
        created = (await intake.ticket(final)).created_at
        before = Snap("new", None, None, None, None, None, (), created)
    assert after.status != "closed", "the message ended on a closed ticket nobody looks at"
    if route.parks:
        assert after.status == "awaiting_approval"
    if route.status_reason is not None:
        assert (after.status, after.status_reason) == (route.status, route.status_reason)

    changed = (after.status, after.priority, after.sla_due_at, after.updated_at) != (
        before.status,
        before.priority,
        before.sla_due_at,
        before.updated_at,
    )
    events = [
        e
        for ticket_id in {original, final}
        for e in await intake.events_of(ticket_id)
        if e.payload.get("message_id") == armed.message_id and e.type not in NOT_AN_EFFECT
    ]
    flagged = bool(after.flags) and bool(events)
    assert changed or flagged, (
        f"route {route.name}: the message left no visible effect "
        f"(status {before.status} -> {after.status}, flags {after.flags}, "
        f"events naming it: {[e.type for e in events]})"
    )


def test_the_table_covers_every_review_reason_of_m5a_so_far() -> None:
    names = " ".join(r.name for r in ROUTES)
    for reason in (
        "model_unavailable",
        "erp_unavailable",
        "cross_buyer_sender",
        "classification_schema_error",
        "low_confidence",
        "graph_version_incompatible",
        "step_budget_exceeded",
        "tool_not_allowed",
        "needs_info",
        "buyer_message_needs_reply",
        "unsupported_change",
        "unverified_sender",
        "lookup_unavailable",
        "action_proposed",
        "action_blocked",
        "verdict_escalate",  # M5.5: was `escalation_required`
        "payment_details_change",
        "legal_or_chargeback",
        "sanctions_hit",
    ):
        assert reason in names
    assert len({r.name for r in ROUTES}) == len(ROUTES)
