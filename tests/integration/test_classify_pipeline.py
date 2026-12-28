# ruff: noqa: PT018
"""The M3.4 pipeline on the dev Postgres (outer transaction, rolled back): webhook -> worker job ->
`normalize -> guard_input -> close_silently | identify_sender -> (human_review) | classify ->
human_triage | plan_subtasks -> update_ticket`. FakeChatModel as the "fast" model, fake contact
lookup, in-memory object store; no network, no real model.

Covers what the BDD scenarios (tests/bdd/test_classification.py) do not: persistence and events,
the routes that must NOT classify, replies on tickets that already moved on, the SLA arithmetic
with a fixed clock (including a weekend), and the carried M3.3 review item: `update_ticket` must
not extend the 14-day reopen window of a resolved ticket for an automatic reply.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from common.errors import Unavailable
from fakes.agent_api import agent_module
from fakes.classify_env import (
    classification_calls,
    classification_response,
    dumps,
    invalid_json_response,
)
from fakes.contacts import FakeContactLookup, contacts_for
from fakes.fake_chat_model import FakeChatModel, FakeResponse
from fakes.intake_env import FIXED_NOW, IntakeEnv
from fakes.own_address import build_eml, load_eml, own, use

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _own_address(intake: IntakeEnv) -> None:
    """Owner rule 2026-12-21: a test that sends uses its OWN verified address."""
    use(intake)


FRIDAY_16_CST = datetime(2026, 12, 18, 8, 0, tzinfo=UTC)  # Fri 16:00 Asia/Shanghai
PATH_TRIAGED = [
    "normalize",
    "guard_input",
    "identify_sender",
    "classify",
    "plan_subtasks",
    "run_sop",
    "risk_gate",
    "draft_reply",  # M6.1 (graph 1.3)
    "guard_output",
    "send_gate",
    "send_reply",  # M6.3: an informational reply that passed every guard is sent
    "update_ticket",
]


async def ingest(env: IntakeEnv, raw: bytes) -> dict[str, Any]:
    r = await env.deliver(raw)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def run(
    env: IntakeEnv, raw: bytes, classify: list[FakeResponse] | None = None, **kw: Any
) -> tuple[dict[str, Any], Any]:
    ids = await ingest(env, raw)
    return ids, await env.process(ids["message_id"], classify=classify, **kw)


def mail(
    mid: str, body: str = "Hello,\n\nWhere is our order with PO NH-4471?\n", **kw: Any
) -> bytes:
    return build_eml(message_id=f"<{mid}@nordhavn.example>", body=body, **kw)


def classifier_calls(env: IntakeEnv) -> list[Any]:
    assert env.fast_model is not None
    return classification_calls(env.fast_model)


async def events(env: IntakeEnv, ticket_id: str, type_: str) -> list[Any]:
    return [e for e in await env.events_of(ticket_id) if e.type == type_]


# --- the success path ----------------------------------------------------------------------------
async def test_a_triaged_ticket_has_intent_sla_classification_and_both_events(
    intake: IntakeEnv,
) -> None:
    answer = classification_response(
        "order_status", 0.93, entities={"po_numbers": ["NH-4471"]}, urgency="normal"
    )
    ids, result = await run(intake, load_eml("sender_verified.eml"), [answer])
    assert result.sender["verified"] is True  # meaning kept: a verified sender (own address)
    assert result.path == PATH_TRIAGED
    assert result.review_reason is None

    ticket = await intake.ticket(ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("resolved", None)  # M6.3: reply sent
    assert ticket.primary_intent == "order_status"
    assert ticket.sla_due_at == datetime(2026, 12, 17, 9, 0, tzinfo=UTC)  # normal: 8 business h

    message = await intake.message(ids["message_id"])
    stored = message.classification
    assert stored is not None
    assert stored["primary"]["intent"] == "order_status"
    assert stored["primary"]["confidence"] == 0.93
    assert stored["entities"]["po_numbers"] == ["NH-4471"]
    assert stored["urgency"] == "normal"
    assert result.classification == stored
    model = agent_module("classification").Classification
    assert model.model_validate(stored).primary.intent == "order_status"  # exactly the schema
    assert message.processed_at is not None

    (classified,) = await events(intake, ids["ticket_id"], "message.classified")
    assert classified.actor == "agent"  # caused by model output (ruling 1)
    (triaged,) = await events(intake, ids["ticket_id"], "ticket.triaged")
    types = [e.type for e in await intake.events_of(ids["ticket_id"])]
    assert types.index("message.classified") < types.index("ticket.triaged")
    changes = await events(intake, ids["ticket_id"], "ticket.status_changed")
    assert [(e.payload["from"], e.payload["to"]) for e in changes] == [
        ("new", "triaged"),
        ("triaged", "in_progress"),  # M6.3: the reply is claimed, sent, and the ticket resolved
        ("in_progress", "resolved"),
    ]
    assert triaged.actor == "agent"  # follows from the classification (ruling 1)
    assert changes[0].actor == "agent"

    assert [s["sop_id"] for s in result.subtasks] == ["SOP-ORD-01"]
    assert set(result.subtasks[0]) >= {"intent", "sop_id", "risk_tier"}


async def test_the_classified_event_carries_the_result_but_no_email_text(
    intake: IntakeEnv,
) -> None:
    body = "Hello,\n\nHarbour-gate-marker: where is our order with PO NH-4471?\n"
    answer = classification_response(
        "order_status",
        0.93,
        secondary=(("shipping_docs_request", 0.6),),
        entities={"po_numbers": ["NH-4471"]},
        notes="short human note",
        evidence="where is our order with PO NH-4471",
    )
    ids, _ = await run(intake, mail("ev-1", body), [answer])
    (event,) = await events(intake, ids["ticket_id"], "message.classified")
    blob = dumps(event.payload)
    for expected in (
        "order_status",
        "0.93",
        "shipping_docs_request",
        "NH-4471",
        "short human note",
    ):
        assert expected in blob, expected
    version = agent_module("prompt_files").load_prompt("classify").version
    assert version in blob  # which prompt produced it
    assert "Harbour-gate-marker" not in blob
    assert "where is our order" not in blob  # the evidence quote is email text
    assert "anna.berg@nordhavn.example" not in blob


async def test_the_sla_is_counted_from_the_receipt_time_not_from_the_processing_time(
    intake: IntakeEnv,
) -> None:
    ids = await ingest(intake, mail("sla-0"))
    intake.now = FIXED_NOW + timedelta(days=2)  # the worker is late: Fri 20:00 CST
    await intake.process(ids["message_id"])
    ticket = await intake.ticket(ids["ticket_id"])
    assert ticket.sla_due_at == datetime(2026, 12, 17, 9, 0, tzinfo=UTC)  # from FIXED_NOW


@pytest.mark.parametrize(
    ("urgency", "due"),
    [
        ("critical", datetime(2026, 12, 17, 2, 0, tzinfo=UTC)),  # Wed 20:00 CST -> Thu 09:00 +1h
        ("high", datetime(2026, 12, 17, 3, 0, tzinfo=UTC)),
        ("normal", datetime(2026, 12, 17, 9, 0, tzinfo=UTC)),
        ("low", datetime(2026, 12, 21, 7, 0, tzinfo=UTC)),  # Thu 9 + Fri 9 + Mon 6 business hours
    ],
)
async def test_sla_due_time_by_urgency_after_hours(
    intake: IntakeEnv, urgency: str, due: datetime
) -> None:
    """FR-SLA-01: critical 1, high 2, normal 8, low 24 business hours (A3: Mon-Fri 09-18 CST).
    The mail arrives at FIXED_NOW = Wed 20:00 Asia/Shanghai, after hours: the clock starts
    Thu 09:00.
    """
    ids, _ = await run(intake, mail(f"sla-{urgency}"), [classification_response(urgency=urgency)])
    assert (await intake.ticket(ids["ticket_id"])).sla_due_at == due


@pytest.mark.parametrize(
    ("urgency", "due"),
    [
        ("critical", datetime(2026, 12, 18, 9, 0, tzinfo=UTC)),  # Fri 17:00 CST
        ("high", datetime(2026, 12, 18, 10, 0, tzinfo=UTC)),  # Fri 18:00 CST: exactly the close
        ("normal", datetime(2026, 12, 21, 7, 0, tzinfo=UTC)),  # 2h Fri + 6h Mon -> Mon 15:00 CST
        ("low", datetime(2026, 12, 23, 5, 0, tzinfo=UTC)),
    ],
)
async def test_sla_due_time_crosses_the_weekend(
    intake: IntakeEnv, urgency: str, due: datetime
) -> None:
    intake.now = FRIDAY_16_CST
    ids, _ = await run(intake, mail(f"wk-{urgency}"), [classification_response(urgency=urgency)])
    message = await intake.message(ids["message_id"])
    assert message.received_at == FRIDAY_16_CST
    assert (await intake.ticket(ids["ticket_id"])).sla_due_at == due


# --- routes to a human: low confidence and schema failure (item G) ---
async def test_low_confidence_makes_no_tool_call_and_proposes_none(intake: IntakeEnv) -> None:
    """Item G (changelog v1.1.5): no tool call after classification, none proposed by the model,
    no write tool at any point. The identify_sender contact lookup (before classification) is the
    one external call an M3 run records."""
    lookup = FakeContactLookup(contacts_for(own()))
    answer = classification_response("other", 0.41)
    ids, result = await run(intake, load_eml("sender_verified.eml"), [answer], contacts=lookup)
    ticket = await intake.ticket(ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("human_review", "low_confidence")
    assert result.path == [
        "normalize",
        "guard_input",
        "identify_sender",
        "classify",
        "human_triage",
        "update_ticket",
    ]
    assert lookup.calls == [own()]
    assert result.sender["verified"] is True  # meaning kept: a verified sender (own address)
    model = intake.fast_model
    assert model is not None
    assert model.bound_tool_names == []
    assert all(r.tool_calls == [] for r in model.responses[: model.cursor])
    assert intake.outbound is not None and intake.outbound.sent == []
    assert result.subtasks == []
    (event,) = await events(intake, ids["ticket_id"], "message.classified")
    assert event.actor == "agent"
    assert await events(intake, ids["ticket_id"], "ticket.triaged") == []


async def test_schema_failure_goes_through_human_triage(intake: IntakeEnv) -> None:
    ids, result = await run(
        intake, mail("sf-1"), [invalid_json_response(), invalid_json_response()]
    )
    assert len(classifier_calls(intake)) == 2
    assert "human_triage" in result.path
    assert result.path.index("classify") < result.path.index("human_triage")
    ticket = await intake.ticket(ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("human_review", "classification_schema_error")
    assert await events(intake, ids["ticket_id"], "message.classified") == []  # nothing stored
    assert (await intake.message(ids["message_id"])).classification is None


async def test_an_unavailable_contact_lookup_is_never_classified(intake: IntakeEnv) -> None:
    lookup = FakeContactLookup(error=Unavailable("commerce-mcp is down"))
    ids, result = await run(intake, load_eml("sender_verified.eml"), contacts=lookup)
    assert result.review_reason == "erp_unavailable"
    assert "classify" not in result.path
    assert intake.fast_model is not None and intake.fast_model.calls == []
    assert (await intake.message(ids["message_id"])).classification is None
    ticket = await intake.ticket(ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("human_review", "erp_unavailable")


async def test_a_translation_failure_is_never_classified(intake: IntakeEnv) -> None:
    ids = await ingest(intake, load_eml("german_order_question.eml"))
    result = await intake.process(
        ids["message_id"], fast=FakeChatModel(responses=[FakeResponse(error="unavailable")])
    )
    assert result.sender["verified"] is True  # meaning kept: a verified sender (own address)
    assert result.review_reason == "model_unavailable"
    assert "classify" not in result.path
    assert intake.fast_model is not None and classification_calls(intake.fast_model) == []


async def test_an_unverified_sender_is_still_classified_and_triaged(intake: IntakeEnv) -> None:
    ids, result = await run(intake, load_eml("sender_spf_dkim_fail.eml"))
    assert "unverified_sender" in result.flags
    # M5.2: it is classified and planned as before; the SOP has no account data to gather for
    # an unverified sender and hands the ticket to a human with its own reason (owner ruling
    # 2026-12-19: "unverified sender gets its own reason and flag"), classification applied
    # M6.1 (1.3): a held explanation is drafted and guarded first; the reason keeps it with a human
    assert result.path == [
        *PATH_TRIAGED[:5],
        "run_sop",
        "draft_reply",
        "guard_output",
        "send_gate",
        "human_review",
        "update_ticket",
    ]
    assert len(classifier_calls(intake)) == 1
    ticket = await intake.ticket(ids["ticket_id"])
    assert result.review_reason == "unverified_sender"
    assert (ticket.status, ticket.status_reason) == ("human_review", "unverified_sender")
    assert ticket.flags == ["unverified_sender"]
    assert len(await events(intake, ids["ticket_id"], "ticket.unverified_sender")) == 1
    assert ticket.primary_intent == "order_status"
    assert ticket.priority == "normal" and ticket.sla_due_at is not None
    assert ticket.buyer_id is None  # classification gives nobody a buyer
    message = await intake.message(ids["message_id"])
    assert message.classification is not None
    assert (message.sender_verified, message.buyer_id) == (False, None)


async def test_an_auto_reply_makes_no_model_call_at_all(intake: IntakeEnv) -> None:
    raw = mail(
        "auto-1", "I am out of the office.\n", extra_headers={"Auto-Submitted": "auto-replied"}
    )
    ids, result = await run(intake, raw)
    assert intake.fast_model is not None and intake.fast_model.calls == []
    assert result.path[-2:] == ["close_silently", "update_ticket"]
    assert "classify" not in result.path
    assert (await intake.message(ids["message_id"])).classification is None
    assert await events(intake, ids["ticket_id"], "message.classified") == []
    assert result.classification is None
    assert result.subtasks == []
    ticket = await intake.ticket(ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("closed", "auto_reply_or_noise")
    assert ticket.sla_due_at is None


# --- replies -------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "status", ["triaged", "in_progress", "awaiting_customer", "human_review", "escalated"]
)
async def test_a_reply_is_classified_but_the_ticket_status_does_not_move_back(
    intake: IntakeEnv, status: str
) -> None:
    """The status machine has no way back to `triaged` from these (rest-api.md); a second
    classification must not try. (What a reply DOES to such a ticket is M5/M6.)"""
    ticket = await intake.add_ticket(ticket_no=100301, status=status)
    raw = mail("rp-1", subject=f"Re: Hello [{ticket.ref}]")
    ids, result = await run(intake, raw, [classification_response("shipping_docs_request", 0.9)])
    assert ids["ticket_id"] == str(ticket.id)
    assert "classify" in result.path
    assert result.review_reason is None
    row = await intake.ticket(ticket.id)
    # M6.3: a ticket the agent may act on ends `resolved` once its informational reply is sent;
    # one a human owns (human_review, escalated) is not touched
    assert row.status == (status if status in ("human_review", "escalated") else "resolved")
    message = await intake.message(ids["message_id"])
    assert message.classification is not None  # the reply has its own classification
    assert message.classification["primary"]["intent"] == "shipping_docs_request"
    assert len(await events(intake, str(ticket.id), "message.classified")) == 1


async def test_a_second_message_gets_its_own_classification(intake: IntakeEnv) -> None:
    first_ids, _ = await run(
        intake,
        mail("two-1", "Hello,\n\nFirst-thread-marker: where is PO NH-4471?\n"),
        [classification_response("order_status", 0.9)],
    )
    ref = (await intake.ticket(first_ids["ticket_id"])).ref
    second = mail("two-2", "Hello,\n\nPlease refund the overpayment.\n", subject=f"Re: Hi [{ref}]")
    second_ids, _ = await run(
        intake, second, [classification_response("delivery_delay_complaint", 0.8)]
    )
    assert second_ids["ticket_id"] == first_ids["ticket_id"]
    one = await intake.message(first_ids["message_id"])
    two = await intake.message(second_ids["message_id"])
    assert one.classification is not None and two.classification is not None
    assert one.classification["primary"]["intent"] == "order_status"
    assert two.classification["primary"]["intent"] == "delivery_delay_complaint"
    assert (await intake.ticket(first_ids["ticket_id"])).status == "resolved"
    assert len(await events(intake, first_ids["ticket_id"], "message.classified")) == 2
    # M10: the second run reads the buyer's first mail too, before its own and in its own block
    (call,) = classifier_calls(intake)
    blocks = re.findall(r"<untrusted_email>(.*?)</untrusted_email>", str(call[-1].content), re.S)
    assert ["First-thread-marker" in b for b in blocks] == [True, False]
    assert "refund the overpayment" in blocks[-1]


# --- carried from the M3.3 review: update_ticket and `updated_at` ---
async def test_an_auto_reply_on_a_resolved_ticket_does_not_extend_the_reopen_window(
    intake: IntakeEnv,
) -> None:
    aged = FIXED_NOW - timedelta(days=13)
    ticket = await intake.add_ticket(ticket_no=100351, status="resolved", updated_at=aged)
    raw = mail(
        "win-1", subject=f"Automatic reply [{ticket.ref}]", extra_headers={"Precedence": "bulk"}
    )
    ids = await ingest(intake, raw)
    assert ids["ticket_id"] == str(ticket.id)
    before = await intake.ticket(ticket.id)
    assert (before.status, before.updated_at) == ("resolved", aged)
    intake.now = FIXED_NOW + timedelta(hours=1)
    result = await intake.process(ids["message_id"])
    assert result.path[-2:] == ["close_silently", "update_ticket"]
    after = await intake.ticket(ticket.id)
    assert after.status == "resolved"  # an automatic mail never changes the status
    assert after.updated_at == aged  # ... nor the clock of the 14-day reopen window


async def test_a_silently_closed_auto_reply_is_not_stamped_with_the_run_clock(
    intake: IntakeEnv,
) -> None:
    raw = mail("win-2", "Out of office.\n", extra_headers={"X-Autoreply": "yes"})
    ids = await ingest(intake, raw)
    later = FIXED_NOW + timedelta(days=3)
    intake.now = later
    await intake.process(ids["message_id"])
    ticket = await intake.ticket(ids["ticket_id"])
    assert ticket.status == "closed"
    assert ticket.updated_at != later  # update_ticket did not touch it for an automatic mail


async def test_an_ordinary_reply_still_touches_updated_at_with_the_run_clock(
    intake: IntakeEnv,
) -> None:
    ticket = await intake.add_ticket(
        ticket_no=100352, status="in_progress", updated_at=FIXED_NOW - timedelta(days=2)
    )
    ids = await ingest(intake, mail("win-3", subject=f"Re: Hello [{ticket.ref}]"))
    intake.now = FIXED_NOW + timedelta(hours=1)
    await intake.process(ids["message_id"])
    assert (await intake.ticket(ticket.id)).updated_at == intake.now
