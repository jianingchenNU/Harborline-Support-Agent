"""Urgency -> `tickets.priority` and a second message on a ticket that already has an intent
(owner rulings 3 and 4, 2026-12-17). Same environment as test_classify_pipeline.

Ruling 3: the model proposes an urgency, code sets the priority (the same four words) and the
SLA (FR-SLA-01). Ruling 4 with the owner's correction: a ticket keeps its first primary intent;
a later accepted message adds its own classification and an event, and may only RAISE the
priority (event `ticket.priority_raised`, actor "agent", payload from / to / message_id /
sla_due_at_from / sla_due_at_to). On every such message candidate = receipt + FR-SLA-01 hours of
the priority AFTER the message; a resolved-then-reopened ticket takes the candidate (event
`ticket.sla_restarted`), an open one takes min(current, candidate), a NULL one the candidate.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from common.tickets.service import set_status
from common.tickets.status import TicketStatus
from fakes.classify_env import classification_calls, classification_response
from fakes.contacts import BUYER_A, OTHER_BUYER_CONTACT
from fakes.eml import build_eml
from fakes.fake_chat_model import FakeResponse
from fakes.intake_env import FIXED_NOW, IntakeEnv

pytestmark = pytest.mark.integration

KYSTBO_AUTH = (
    "mx.harborline.example; spf=pass smtp.mailfrom=kystbo.example;"
    " dkim=pass header.d=kystbo.example",
)
URGENCIES = ["low", "normal", "high", "critical"]
LATE_SLA = datetime(2026, 12, 30, 3, 0, tzinfo=UTC)  # later than every candidate below
EARLY_SLA = datetime(2026, 12, 16, 13, 0, tzinfo=UTC)  # earlier than every candidate below
# candidate due time of a reply received at FIXED_NOW (Wed 20:00 CST), by priority (FR-SLA-01)
CANDIDATE = {
    "critical": datetime(2026, 12, 17, 2, 0, tzinfo=UTC),
    "high": datetime(2026, 12, 17, 3, 0, tzinfo=UTC),
    "normal": datetime(2026, 12, 17, 9, 0, tzinfo=UTC),
    "low": datetime(2026, 12, 21, 7, 0, tzinfo=UTC),
}
RANK = {p: i for i, p in enumerate(URGENCIES)}


async def ingest(env: IntakeEnv, raw: bytes) -> dict[str, Any]:
    r = await env.deliver(raw)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


def mail(
    mid: str, body: str = "Hello,\n\nWhere is our order with PO NH-4471?\n", **kw: Any
) -> bytes:
    return build_eml(message_id=f"<{mid}@nordhavn.example>", body=body, **kw)


async def events(env: IntakeEnv, ticket_id: Any, type_: str) -> list[Any]:
    return [e for e in await env.events_of(str(ticket_id)) if e.type == type_]


async def reply(
    env: IntakeEnv, ticket: Any, mid: str, *, intent: str = "delivery_delay_complaint", urgency: str
) -> tuple[dict[str, Any], Any]:
    ids = await ingest(env, mail(mid, subject=f"Re: Hello [{ticket.ref}]"))
    assert ids["ticket_id"] == str(ticket.id)
    result = await env.process(
        ids["message_id"], classify=[classification_response(intent, 0.9, urgency=urgency)]
    )
    return ids, result


# --- ruling 3: the first triage ------------------------------------------------------------------
@pytest.mark.parametrize(
    ("urgency", "due"),
    [  # FR-SLA-01 (critical 1, high 2, normal 8, low 24 business hours) from Wed 20:00 CST
        ("critical", datetime(2026, 12, 17, 2, 0, tzinfo=UTC)),
        ("high", datetime(2026, 12, 17, 3, 0, tzinfo=UTC)),
        ("normal", datetime(2026, 12, 17, 9, 0, tzinfo=UTC)),
        ("low", datetime(2026, 12, 21, 7, 0, tzinfo=UTC)),
    ],
)
async def test_a_triaged_ticket_gets_the_priority_of_the_urgency_and_the_sla_of_it(
    intake: IntakeEnv, urgency: str, due: datetime
) -> None:
    ids = await ingest(intake, mail(f"pri-{urgency}"))
    await intake.process(ids["message_id"], classify=[classification_response(urgency=urgency)])
    ticket = await intake.ticket(ids["ticket_id"])
    assert ticket.status == "resolved"
    assert ticket.priority == urgency
    assert ticket.sla_due_at == due
    (triaged,) = await events(intake, ids["ticket_id"], "ticket.triaged")
    assert triaged.payload["priority"] == urgency
    assert triaged.payload["urgency"] == urgency
    # the first priority is carried by ticket.triaged; it is no "raise"
    assert await events(intake, ids["ticket_id"], "ticket.priority_raised") == []


# --- ruling 4: a message on an open ticket that already has an intent --------------------------
OPEN = ["triaged", "in_progress", "awaiting_customer", "human_review", "escalated"]


@pytest.mark.parametrize("status", OPEN)
async def test_a_reply_raising_normal_to_critical_brings_the_due_time_forward(
    intake: IntakeEnv, status: str
) -> None:
    ticket = await intake.add_ticket(
        ticket_no=100401,
        status=status,
        primary_intent="order_status",
        priority="normal",
        sla_due_at=CANDIDATE["normal"],
    )
    ids, result = await reply(intake, ticket, "rp-up", urgency="critical")
    assert result.review_reason is None
    row = await intake.ticket(ticket.id)
    # the status machine has no way back to triaged from here; M6.3: a ticket the agent may act
    # on ends `resolved` once its reply is sent, one a human owns is not touched
    assert row.status == (status if status in ("human_review", "escalated") else "resolved")
    assert row.primary_intent == "order_status"  # the first intent stays
    assert row.priority == "critical"
    assert row.sla_due_at == CANDIDATE["critical"]  # 1 business hour from THIS reply
    assert row.sla_due_at is not None
    assert row.sla_due_at < CANDIDATE["normal"]
    message = await intake.message(ids["message_id"])
    assert message.classification is not None
    assert message.classification["primary"]["intent"] == "delivery_delay_complaint"
    assert len(await events(intake, ticket.id, "message.classified")) == 1
    (raised,) = await events(intake, ticket.id, "ticket.priority_raised")
    assert raised.actor == "agent"
    assert raised.payload == {
        "from": "normal",
        "to": "critical",
        "message_id": ids["message_id"],
        "sla_due_at_from": CANDIDATE["normal"].isoformat(),
        "sla_due_at_to": CANDIDATE["critical"].isoformat(),
    }
    assert await events(intake, ticket.id, "ticket.sla_restarted") == []


@pytest.mark.parametrize("sla", ["earlier", "later", "none"])
@pytest.mark.parametrize("urgency", URGENCIES)
@pytest.mark.parametrize("current", URGENCIES)
async def test_an_open_ticket_never_gets_a_later_due_time_or_a_lower_priority(
    intake: IntakeEnv, current: str, urgency: str, sla: str
) -> None:
    old_sla = {"earlier": EARLY_SLA, "later": LATE_SLA, "none": None}[sla]
    ticket = await intake.add_ticket(
        ticket_no=100402,
        status="in_progress",
        primary_intent="order_status",
        priority=current,
        sla_due_at=old_sla,
    )
    await reply(intake, ticket, "rp-grid", urgency=urgency)
    row = await intake.ticket(ticket.id)
    after = current if RANK[current] >= RANK[urgency] else urgency
    assert row.priority == after
    assert RANK[row.priority or ""] >= RANK[current]
    assert row.primary_intent == "order_status"
    assert row.status == "resolved"
    candidate = CANDIDATE[after]
    expected = candidate if old_sla is None else min(old_sla, candidate)
    assert row.sla_due_at == expected
    if old_sla is not None:
        assert row.sla_due_at is not None
        assert row.sla_due_at <= old_sla  # never later
    raised = await events(intake, ticket.id, "ticket.priority_raised")
    assert len(raised) == (1 if after != current else 0)
    assert await events(intake, ticket.id, "ticket.sla_restarted") == []
    assert len(await events(intake, ticket.id, "message.classified")) == 1


async def test_the_priority_follows_the_highest_urgency_seen_and_the_due_time_only_tightens(
    intake: IntakeEnv,
) -> None:
    ticket = await intake.add_ticket(
        ticket_no=100403,
        status="in_progress",
        primary_intent="order_status",
        priority="low",
        sla_due_at=LATE_SLA,
    )
    for n, urgency in enumerate(["high", "normal", "critical", "low"]):
        await reply(intake, ticket, f"rp-seq-{n}", urgency=urgency)
    row = await intake.ticket(ticket.id)
    assert (row.priority, row.sla_due_at) == ("critical", CANDIDATE["critical"])
    raised = await events(intake, ticket.id, "ticket.priority_raised")
    assert [
        (
            e.payload["from"],
            e.payload["to"],
            e.payload["sla_due_at_from"],
            e.payload["sla_due_at_to"],
        )
        for e in raised
    ] == [
        ("low", "high", LATE_SLA.isoformat(), CANDIDATE["high"].isoformat()),
        ("high", "critical", CANDIDATE["high"].isoformat(), CANDIDATE["critical"].isoformat()),
    ]


@pytest.mark.parametrize("kind", ["low_confidence", "auto_reply"])
async def test_a_run_that_is_not_accepted_changes_neither_priority_nor_due_time(
    intake: IntakeEnv, kind: str
) -> None:
    ticket = await intake.add_ticket(
        ticket_no=100405,
        status="in_progress",
        primary_intent="order_status",
        priority="normal",
        sla_due_at=LATE_SLA,
    )
    if kind == "low_confidence":
        ids = await ingest(intake, mail("rp-lc", subject=f"Re: Hello [{ticket.ref}]"))
        await intake.process(
            ids["message_id"], classify=[classification_response("other", 0.41, urgency="critical")]
        )
    else:
        raw = mail(
            "rp-auto",
            body="Out of office.\n",
            subject=f"Re: Hello [{ticket.ref}]",
            extra_headers={"Auto-Submitted": "auto-replied"},
        )
        ids = await ingest(intake, raw)
        await intake.process(ids["message_id"])
    row = await intake.ticket(ticket.id)
    assert (row.priority, row.sla_due_at, row.primary_intent) == (
        "normal",
        LATE_SLA,
        "order_status",
    )
    assert await events(intake, ticket.id, "ticket.priority_raised") == []
    assert await events(intake, ticket.id, "ticket.sla_restarted") == []


# --- a resolved ticket reopened: the old due time is stale, the clock restarts -----------------
async def test_a_resolved_ticket_reopened_by_a_reply_restarts_the_clock_from_that_reply(
    intake: IntakeEnv,
) -> None:
    first = await ingest(intake, mail("ro-1"))
    await intake.process(
        first["message_id"],
        classify=[classification_response("order_status", 0.9, urgency="normal")],
    )
    before = await intake.ticket(first["ticket_id"])
    assert (before.status, before.primary_intent, before.priority) == (
        "resolved",  # M6.3: the first run's reply was sent
        "order_status",
        "normal",
    )
    first_sla = before.sla_due_at
    assert first_sla == CANDIDATE["normal"]
    assert first_sla is not None
    intake.now = FIXED_NOW + timedelta(days=3)  # Sat 20:00 CST; the reply is 3 days later
    await intake.age_ticket(before, days=1, status="resolved")

    ids, _ = await reply(intake, before, "ro-2", urgency="critical")
    restart = datetime(2026, 12, 21, 2, 0, tzinfo=UTC)  # Mon 09:00 CST + 1 business hour
    after = await intake.ticket(first["ticket_id"])
    assert after.status == "resolved"  # M6.3: the reply to the reopened ticket was sent
    assert after.primary_intent == "order_status"  # not delivery_delay_complaint
    assert after.priority == "critical"  # raise_priority(normal, critical)
    assert after.sla_due_at == restart  # LATER than the old one: allowed here and only here
    assert restart > first_sla
    assert (await intake.message(ids["message_id"])).classification is not None
    assert len(await events(intake, first["ticket_id"], "message.classified")) == 2
    assert len(await events(intake, first["ticket_id"], "ticket.triaged")) == 1  # first triage only
    (restarted,) = await events(intake, first["ticket_id"], "ticket.sla_restarted")
    assert restarted.actor == "agent"
    assert restarted.payload == {
        "message_id": ids["message_id"],
        "sla_due_at_from": first_sla.isoformat(),
        "sla_due_at_to": restart.isoformat(),
        "priority": "critical",
    }
    (raised,) = await events(intake, first["ticket_id"], "ticket.priority_raised")
    assert (raised.actor, raised.payload["from"], raised.payload["to"]) == (
        "agent",
        "normal",
        "critical",
    )
    assert raised.payload["message_id"] == ids["message_id"]
    changes = await events(intake, first["ticket_id"], "ticket.status_changed")
    assert [(e.payload["from"], e.payload["to"]) for e in changes] == [
        ("new", "triaged"),
        ("triaged", "in_progress"),  # M6.3: each run's reply is sent: in_progress, then resolved
        ("in_progress", "resolved"),
        ("resolved", "reopened"),
        ("reopened", "triaged"),
        ("triaged", "in_progress"),
        ("in_progress", "resolved"),
    ]


async def test_a_reopening_reply_with_a_lower_urgency_keeps_the_priority_and_restarts_the_clock(
    intake: IntakeEnv,
) -> None:
    first = await ingest(intake, mail("ro-3"))
    await intake.process(first["message_id"], classify=[classification_response(urgency="high")])
    before = await intake.ticket(first["ticket_id"])
    intake.now = FIXED_NOW + timedelta(days=3)
    await intake.age_ticket(before, days=1, status="resolved")
    await reply(intake, before, "ro-4", urgency="low")
    after = await intake.ticket(first["ticket_id"])
    assert after.status == "resolved"
    assert after.priority == "high"  # never lowered
    assert after.sla_due_at == datetime(2026, 12, 21, 3, 0, tzinfo=UTC)  # Mon 09:00 CST + 2 h
    assert await events(intake, first["ticket_id"], "ticket.priority_raised") == []
    (restarted,) = await events(intake, first["ticket_id"], "ticket.sla_restarted")
    assert restarted.payload["priority"] == "high"
    assert len(await events(intake, first["ticket_id"], "ticket.triaged")) == 1


async def test_a_reopened_ticket_row_takes_the_candidate_even_when_the_old_one_is_earlier(
    intake: IntakeEnv,
) -> None:
    ticket = await intake.add_ticket(
        ticket_no=100406,
        status="reopened",
        primary_intent="order_status",
        priority="normal",
        sla_due_at=EARLY_SLA,
    )
    ids, _ = await reply(intake, ticket, "ro-5", urgency="normal")
    row = await intake.ticket(ticket.id)
    assert (row.status, row.priority) == ("resolved", "normal")
    assert row.sla_due_at == CANDIDATE["normal"]  # later than EARLY_SLA: stale, so replaced
    (restarted,) = await events(intake, ticket.id, "ticket.sla_restarted")
    assert restarted.payload["message_id"] == ids["message_id"]


# --- a reopened ticket that never had an intent is triaged like a new one -----------------------
async def test_a_reopened_ticket_without_an_intent_is_triaged_normally(intake: IntakeEnv) -> None:
    ticket = await intake.add_ticket(ticket_no=100404, status="reopened")
    ids, _ = await reply(intake, ticket, "ro-new", intent="invoice_payment_inquiry", urgency="high")
    row = await intake.ticket(ticket.id)
    assert row.status == "resolved"
    assert row.primary_intent == "invoice_payment_inquiry"
    assert row.priority == "high"
    assert row.sla_due_at == CANDIDATE["high"]
    (triaged,) = await events(intake, ticket.id, "ticket.triaged")
    assert triaged.payload["priority"] == "high"
    assert await events(intake, ticket.id, "ticket.priority_raised") == []
    assert (await intake.message(ids["message_id"])).classification is not None


@pytest.mark.parametrize(
    ("status", "reason"),
    [("human_review", "cross_buyer_sender"), ("escalated", "customer_request")],
)
async def test_a_never_triaged_human_owned_ticket_gets_its_fields_but_keeps_its_status(
    intake: IntakeEnv, status: str, reason: str
) -> None:
    """Owner ruling 3, second bullet (2026-12-17): no intent, priority or due time yet and a
    human owns the ticket for a reason that is not low_confidence / classification_schema_error /
    model_unavailable (or it is escalated): the first accepted classification of a verified
    sender of its buyer sets intent, priority and sla_due_at, the status stays, and there is NO
    `ticket.triaged` ("at most one, emitted when the status becomes triaged"), no
    `priority_raised` from null, no `sla_restarted`."""
    ticket = await intake.add_ticket(ticket_no=100407, status="triaged", buyer_id=BUYER_A)
    async with intake.factory() as session:
        row = await session.get(type(ticket), ticket.id)
        assert row is not None
        await set_status(session, row, TicketStatus(status), reason=reason, actor="system")
        await session.commit()
    _, _ = await reply(intake, ticket, "rp-first", intent="invoice_payment_inquiry", urgency="high")
    row = await intake.ticket(ticket.id)
    assert (row.status, row.status_reason) == (status, reason)
    assert row.primary_intent == "invoice_payment_inquiry"
    assert row.priority == "high"
    assert row.sla_due_at == CANDIDATE["high"]
    assert await events(intake, ticket.id, "ticket.triaged") == []
    assert await events(intake, ticket.id, "ticket.priority_raised") == []
    assert await events(intake, ticket.id, "ticket.sla_restarted") == []
    assert len(await events(intake, ticket.id, "message.classified")) == 1

    # a second accepted reply follows the normal open-ticket rule
    ids2, _ = await reply(
        intake, ticket, "rp-second", intent="delivery_delay_complaint", urgency="critical"
    )
    row = await intake.ticket(ticket.id)
    assert row.primary_intent == "invoice_payment_inquiry"  # kept
    assert row.priority == "critical"
    assert row.sla_due_at == CANDIDATE["critical"]  # min(high, critical candidate)
    assert await events(intake, ticket.id, "ticket.triaged") == []  # the status never moved
    (raised,) = await events(intake, ticket.id, "ticket.priority_raised")
    assert (raised.payload["from"], raised.payload["to"]) == ("high", "critical")
    assert raised.payload["message_id"] == ids2["message_id"]
    assert raised.payload["sla_due_at_from"] == CANDIDATE["high"].isoformat()
    assert raised.payload["sla_due_at_to"] == CANDIDATE["critical"].isoformat()
    assert await events(intake, ticket.id, "ticket.sla_restarted") == []


# --- runs that are not accepted leave priority and due time alone -------------------------------
async def test_a_cross_buyer_reply_changes_neither_priority_nor_due_time(
    intake: IntakeEnv,
) -> None:
    ticket = await intake.add_ticket(
        ticket_no=100408,
        status="triaged",
        buyer_id=BUYER_A,
        primary_intent="order_status",
        priority="normal",
        sla_due_at=LATE_SLA,
    )
    raw = build_eml(
        message_id="<cross-prio@kystbo.example>",
        subject=f"Re: Where is PO NH-4471? [{ticket.ref}]",
        sender=f"Lars Holm <{OTHER_BUYER_CONTACT}>",
        auth_results=KYSTBO_AUTH,
    )
    ids = await ingest(intake, raw)
    result = await intake.process(
        ids["message_id"], classify=[classification_response(urgency="critical")]
    )
    assert result.review_reason == "cross_buyer_sender"
    assert intake.fast_model is not None
    assert classification_calls(intake.fast_model) == []
    row = await intake.ticket(ticket.id)
    assert row.status == "triaged"  # owner ruling 3 (2026-12-17): the status stays as it was
    assert (row.priority, row.sla_due_at, row.primary_intent) == (
        "normal",
        LATE_SLA,
        "order_status",
    )
    for type_ in ("ticket.priority_raised", "ticket.sla_restarted", "ticket.triaged"):
        assert await events(intake, ticket.id, type_) == []


async def test_a_model_outage_at_classify_changes_neither_priority_nor_due_time(
    intake: IntakeEnv,
) -> None:
    ticket = await intake.add_ticket(
        ticket_no=100409,
        status="triaged",
        primary_intent="order_status",
        priority="normal",
        sla_due_at=LATE_SLA,
    )
    ids = await ingest(intake, mail("rp-out", subject=f"Re: Hello [{ticket.ref}]"))
    result = await intake.process(ids["message_id"], classify=[FakeResponse(error="unavailable")])
    assert result.review_reason == "model_unavailable"
    row = await intake.ticket(ticket.id)
    assert (row.priority, row.sla_due_at, row.primary_intent) == (
        "normal",
        LATE_SLA,
        "order_status",
    )
    assert (await intake.message(ids["message_id"])).classification is None
    for type_ in ("ticket.priority_raised", "ticket.sla_restarted", "ticket.triaged"):
        assert await events(intake, ticket.id, type_) == []
