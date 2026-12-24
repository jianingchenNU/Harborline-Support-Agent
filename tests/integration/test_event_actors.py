"""Who wrote each audit event (owner ruling 1, 2026-12-17), over every M3 flow.

`actor == "system"` for deterministic code: the webhook, the normaliser, sender verification,
validators, and the status changes they cause (auto-reply close, cross-buyer, ERP or model
outage). `actor == "agent"` only for what model output caused: the stored classification, the
triage that follows from it, the review caused by a low confidence or a schema failure, a
priority change caused by a classification. Humans get their user id from M7; no M3 event has
any other actor.
"""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import pytest

from common.errors import Unavailable
from fakes.attachments import fixture_bytes
from fakes.classify_env import classification_response, invalid_json_response
from fakes.contacts import OTHER_BUYER_CONTACT, FakeContactLookup
from fakes.eml import FAILING_AUTH_RESULTS, build_eml, build_eml_with_attachments, load_eml
from fakes.fake_chat_model import FakeChatModel, FakeResponse
from fakes.intake_env import FIXED_NOW, IntakeEnv

pytestmark = pytest.mark.integration

KYSTBO_AUTH = (
    "mx.harborline.example; spf=pass smtp.mailfrom=kystbo.example;"
    " dkim=pass header.d=kystbo.example",
)

# event key -> actor. A status change is keyed by ("ticket.status_changed", to, reason).
SYSTEM, AGENT = "system", "agent"
STATUS = "ticket.status_changed"
EXPECTED: dict[tuple[str | None, ...], str] = {
    ("ticket.created",): SYSTEM,
    ("ticket.linked",): SYSTEM,
    ("message.received",): SYSTEM,
    ("message.normalized",): SYSTEM,
    ("attachment.quarantined",): SYSTEM,
    ("attachment.vision_failed",): SYSTEM,
    ("sender.identified",): SYSTEM,
    ("ticket.unverified_reply",): SYSTEM,  # owner ruling 2, 2026-12-17
    ("sop.started",): SYSTEM,  # M5.2: the registry lookup is deterministic code
    ("sop.tool_not_allowed",): AGENT,  # M5.2: the refused proposal is model output
    # gate fix 1 (constitution V): the engine's verdict and the gate's outcome are deterministic
    # code; the proposed action is built from facts a model stated
    ("sop.verdict",): SYSTEM,
    ("sop.action_proposed",): AGENT,
    ("risk_gate.decided",): SYSTEM,
    ("sop.proposal_invalid",): SYSTEM,
    ("sop.proposal_repeated",): SYSTEM,
    # M6.1 (owner ruling): the draft is model output, its hold is the code of the send gate
    ("draft.created",): AGENT,
    ("draft.held",): SYSTEM,
    # M6.3: sending, the holds and the latch are deterministic code (the draft stays model output)
    ("reply.sent",): SYSTEM,
    ("reply.failed",): SYSTEM,
    ("message.reply_uncertain",): SYSTEM,
    ("ticket.human_requested",): SYSTEM,
    (STATUS, "in_progress", None): SYSTEM,
    (STATUS, "resolved", None): SYSTEM,
    (STATUS, "awaiting_customer", "needs_info"): SYSTEM,
    (STATUS, "human_review", "autonomy_review"): SYSTEM,
    (STATUS, "human_review", "reply_rate_limited"): SYSTEM,
    (STATUS, "human_review", "injection_suspected"): SYSTEM,
    (STATUS, "human_review", "unverified_recipient"): SYSTEM,
    (STATUS, "human_review", "human_requested"): SYSTEM,
    (STATUS, "human_review", "send_failed"): SYSTEM,
    (STATUS, "human_review", "reply_uncertain"): SYSTEM,
    (STATUS, "human_review", "decline_review"): SYSTEM,
    ("message.classified",): AGENT,
    ("ticket.triaged",): AGENT,
    ("ticket.priority_raised",): AGENT,
    ("ticket.sla_restarted",): AGENT,
    (STATUS, "reopened", None): SYSTEM,  # reopen at intake
    (STATUS, "triaged", None): AGENT,  # follows from the classification
    (STATUS, "human_review", "low_confidence"): AGENT,
    (STATUS, "human_review", "classification_schema_error"): AGENT,
    (STATUS, "human_review", "model_unavailable"): SYSTEM,  # an outage is not model output
    ("ticket.cross_account_reference",): SYSTEM,  # owner ruling 3: no status change any more
    (STATUS, "human_review", "erp_unavailable"): SYSTEM,
    # M5.2 part 2a: deterministic code decided each of these (the SOP ran on the facts it
    # gathered; the sender check and the retry are code)
    ("ticket.lookup_unavailable",): SYSTEM,
    ("ticket.unverified_sender",): SYSTEM,
    (STATUS, "human_review", "unverified_sender"): SYSTEM,
    (STATUS, "human_review", "buyer_message_needs_reply"): SYSTEM,
    (STATUS, "human_review", "unsupported_change"): SYSTEM,
    (STATUS, "closed", "auto_reply_or_noise"): SYSTEM,
}
Key = tuple[str | None, ...]
Flow = Callable[[IntakeEnv], Awaitable[str]]  # returns the ticket id


def key_of(event: Any) -> Key:
    if event.type == STATUS:
        return (STATUS, event.payload["to"], event.payload.get("reason"))
    return (event.type,)


async def ingest(env: IntakeEnv, raw: bytes) -> dict[str, Any]:
    r = await env.deliver(raw)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def run(env: IntakeEnv, raw: bytes, **kw: Any) -> str:
    ids = await ingest(env, raw)
    await env.process(ids["message_id"], **kw)
    return str(ids["ticket_id"])


def mail(mid: str, **kw: Any) -> bytes:
    return build_eml(message_id=f"<{mid}@nordhavn.example>", **kw)


async def verified_triaged(env: IntakeEnv) -> str:
    return await run(env, load_eml("sender_verified.eml"))


async def low_confidence(env: IntakeEnv) -> str:
    return await run(env, mail("act-lc"), classify=[classification_response("other", 0.41)])


async def schema_failure(env: IntakeEnv) -> str:
    return await run(
        env, mail("act-sf"), classify=[invalid_json_response(), invalid_json_response()]
    )


async def outage_at_classify(env: IntakeEnv) -> str:
    return await run(env, mail("act-out"), classify=[FakeResponse(error="unavailable")])


async def translation_outage(env: IntakeEnv) -> str:
    return await run(
        env,
        load_eml("german_order_question.eml"),
        fast=FakeChatModel(responses=[FakeResponse(error="unavailable")]),
    )


async def auto_reply(env: IntakeEnv) -> str:
    raw = mail(
        "act-auto", body="Out of office.\n", extra_headers={"Auto-Submitted": "auto-replied"}
    )
    return await run(env, raw)


async def cross_buyer(env: IntakeEnv) -> str:
    lookup = FakeContactLookup()
    first = await ingest(env, load_eml("sender_verified.eml"))
    await env.process(first["message_id"], contacts=lookup)
    ref = (await env.ticket(first["ticket_id"])).ref
    raw = build_eml(
        message_id="<act-cross@kystbo.example>",
        subject=f"Re: Where is PO NH-4471? [{ref}]",
        sender=f"Lars Holm <{OTHER_BUYER_CONTACT}>",
        auth_results=KYSTBO_AUTH,
    )
    await run(env, raw, contacts=lookup)
    return str(first["ticket_id"])


async def lookup_unavailable(env: IntakeEnv) -> str:
    lookup = FakeContactLookup(error=Unavailable("commerce-mcp is down"))
    return await run(env, load_eml("sender_verified.eml"), contacts=lookup)


async def unverified_creating(env: IntakeEnv) -> str:
    return await run(env, load_eml("sender_spf_dkim_fail.eml"))


async def noise_from_the_buyer(env: IntakeEnv) -> str:
    return await run(
        env, mail("act-noi"), classify=[classification_response("auto_reply_or_noise", 0.93)]
    )


async def address_change(env: IntakeEnv) -> str:
    sop_env: Any = importlib.import_module("fakes.sop_env")
    router: Any = importlib.import_module("agent.llm.router").StaticModelRouter
    model = sop_env.SopScriptModel(
        responses=[],
        classification=sop_env.classification_for("order_modification"),
        script=[sop_env.call("get_order", ref="NH-4471")],
        extract_facts={"requested_change": "ship it elsewhere", "change_kind": "ship_to"},
    )
    return await run(env, mail("act-addr"), router=router({"fast": model, "reasoning": model}))


async def quarantine(env: IntakeEnv) -> str:
    files = [("a.exe", "application/x-msdownload", b"MZ1")]
    raw = build_eml_with_attachments(message_id="<act-q@nordhavn.example>", attachments=files)
    return await run(env, raw)


async def vision_failure(env: IntakeEnv) -> str:
    jpeg = fixture_bytes("damage_photo_1.jpg")
    raw = build_eml_with_attachments(
        message_id="<act-vf@nordhavn.example>", attachments=[("p.jpg", "image/jpeg", jpeg)]
    )
    return await run(env, raw, fast=FakeChatModel(responses=[FakeResponse(error="unavailable")]))


async def reopened_by_a_reply(env: IntakeEnv) -> str:
    first = await ingest(env, mail("act-ro-1"))
    await env.process(first["message_id"])
    await env.age_ticket(await env.ticket(first["ticket_id"]), days=1, status="resolved")
    ref = (await env.ticket(first["ticket_id"])).ref
    env.now = FIXED_NOW + timedelta(hours=1)
    await run(env, mail("act-ro-2", subject=f"Re: Hello [{ref}]"))
    return str(first["ticket_id"])


async def priority_raised(env: IntakeEnv) -> str:
    first = await ingest(env, mail("act-pr-1"))
    await env.process(first["message_id"], classify=[classification_response(urgency="low")])
    ref = (await env.ticket(first["ticket_id"])).ref
    await run(
        env,
        mail("act-pr-2", subject=f"Re: Hello [{ref}]"),
        classify=[classification_response(urgency="critical")],
    )
    return str(first["ticket_id"])


async def never_triaged_then_replied(env: IntakeEnv) -> str:
    first = await ingest(env, mail("act-nt-1"))
    await env.process(first["message_id"], classify=[classification_response("other", 0.41)])
    ref = (await env.ticket(first["ticket_id"])).ref
    await run(env, mail("act-nt-2", subject=f"Re: Hello [{ref}]"))
    return str(first["ticket_id"])


async def unverified_reply(env: IntakeEnv) -> str:
    first = await ingest(env, mail("act-uv-1"))
    await env.process(first["message_id"])
    ref = (await env.ticket(first["ticket_id"])).ref
    await run(
        env,
        mail("act-uv-2", subject=f"Re: Hello [{ref}]", auth_results=FAILING_AUTH_RESULTS),
        classify=[classification_response(urgency="critical")],
    )
    return str(first["ticket_id"])


async def outage_on_a_triaged_ticket(env: IntakeEnv) -> str:
    first = await ingest(env, mail("act-ot-1"))
    await env.process(first["message_id"])
    ref = (await env.ticket(first["ticket_id"])).ref
    await run(
        env,
        mail("act-ot-2", subject=f"Re: Hello [{ref}]"),
        classify=[FakeResponse(error="unavailable")],
    )
    return str(first["ticket_id"])


# flow -> a key that must be present (proves the flow reached the case it is named for)
FLOWS: list[tuple[Flow, Key]] = [
    (verified_triaged, ("ticket.triaged",)),
    (low_confidence, (STATUS, "human_review", "low_confidence")),
    (schema_failure, (STATUS, "human_review", "classification_schema_error")),
    (outage_at_classify, (STATUS, "human_review", "model_unavailable")),
    (translation_outage, (STATUS, "human_review", "model_unavailable")),
    (auto_reply, (STATUS, "closed", "auto_reply_or_noise")),
    (cross_buyer, ("ticket.cross_account_reference",)),
    (lookup_unavailable, (STATUS, "human_review", "erp_unavailable")),
    (lookup_unavailable, ("ticket.lookup_unavailable",)),
    (unverified_creating, ("ticket.unverified_sender",)),
    (unverified_creating, (STATUS, "human_review", "unverified_sender")),
    (noise_from_the_buyer, (STATUS, "human_review", "buyer_message_needs_reply")),
    (address_change, (STATUS, "human_review", "unsupported_change")),
    (quarantine, ("attachment.quarantined",)),
    (vision_failure, ("attachment.vision_failed",)),
    (reopened_by_a_reply, (STATUS, "reopened", None)),
    (priority_raised, ("ticket.priority_raised",)),
    (never_triaged_then_replied, ("ticket.triaged",)),
    (unverified_reply, ("ticket.unverified_reply",)),
    (outage_on_a_triaged_ticket, (STATUS, "human_review", "model_unavailable")),
]


@pytest.mark.parametrize(("flow", "must_have"), FLOWS, ids=[f.__name__ for f, _ in FLOWS])
async def test_every_event_of_the_flow_has_the_actor_the_ruling_gives(
    intake: IntakeEnv, flow: Flow, must_have: Key
) -> None:
    ticket_id = await flow(intake)
    events = await intake.events_of(ticket_id)
    keys = [key_of(e) for e in events]
    assert must_have in keys, keys
    wrong = {k: (e.actor, EXPECTED.get(k)) for e in events if (k := key_of(e)) in EXPECTED}
    wrong = {k: v for k, v in wrong.items() if v[0] != v[1]}
    assert wrong == {}, "key -> (actual actor, expected actor)"
    unknown = [k for k in keys if k not in EXPECTED]
    assert unknown == [], f"event without an actor ruling: {unknown}"
    assert {e.actor for e in events} <= {"system", "agent"}
