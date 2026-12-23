# ruff: noqa: PT018
"""Owner rulings 2 and 3 (second bullet) of 2026-12-17: who may change a ticket, and a
never-triaged ticket that a human still owns.

Ruling 2: only a message whose sender is verified as a contact of the ticket's buyer may change
the ticket's state (reopen, status, priority, sla_due_at, primary intent). Any other message that
threads onto a ticket is appended and classified, changes none of those, and sets the ticket flag
`unverified_reply` with one `ticket.unverified_reply` event (actor "system"; payload: the message
id and the verification reasons, no address and no email text).

Readings these tests pin (put to the owner):
 a. only a message that THREADS onto an existing ticket is covered; the message that creates a
    ticket is triaged as before, verified or not, and gets no `unverified_reply`;
 b. "verified as a contact of the ticket's buyer" = the message's own `sender_verified` and its
    `buyer_id` equal to `tickets.buyer_id` once the set-once rule ran (the first verified
    message of a ticket without a buyer sets it and counts);
 c. "changes none of those" includes the status: an unverified reply that is low-confidence,
    schema-failed or hits a model outage does not move the ticket to human_review either;
 d. a reply to a resolved ticket is appended at the webhook with the status still `resolved`;
    the worker reopens it only for a verified contact of the ticket's buyer; the routing to a
    new linked ticket (closed ticket, resolved more than 14 days ago) stays at the webhook;
 e. a verified contact of ANOTHER buyer: owner ruling 3 (2026-12-17) replaces item A's "run
    ends in human_review": the message is appended, the flag `cross_account_reference` and an
    event `ticket.cross_account_reference` {message_id, reason cross_buyer_sender} are written,
    the ticket's status stays; it ALSO gets `unverified_reply` (literal reading of "any other
    message");
 g. flag in `tickets.flags` (set once), event `ticket.unverified_reply`, payload exactly
    {message_id, reasons}; reasons are those of the message's `auth_results` and `cross_buyer`
    for a verified contact of another buyer.

Ruling 3: a never-triaged ticket gets its first confident classification from a verified sender
of its buyer. In human_review with low_confidence / classification_schema_error /
model_unavailable the reason is gone: intent, priority and sla_due_at are set, status -> triaged
(one human_review -> triaged status change) and one `ticket.triaged`. In human_review for any
other reason, or escalated: status stays, the fields are set, no `ticket.triaged`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from common.errors import Conflict, Unavailable
from common.tickets.models import Ticket
from common.tickets.service import set_status
from common.tickets.status import TicketStatus
from fakes.classify_env import classification_response, invalid_json_response
from fakes.contacts import (
    ANNA,
    ANNA_CONTACT,
    BUYER_A,
    OTHER_BUYER_CONTACT,
    FakeContactLookup,
)
from fakes.eml import FAILING_AUTH_RESULTS
from fakes.fake_chat_model import FakeResponse
from fakes.intake_env import FIXED_NOW, IntakeEnv
from fakes.own_address import build_eml, use

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _own_address(intake: IntakeEnv) -> None:
    """Owner rule 2026-12-21: this test sends from and to its OWN verified address."""
    use(intake)


OUT = "<out-unv-1@harborline.example>"
KYSTBO_AUTH = (
    "mx.harborline.example; spf=pass smtp.mailfrom=kystbo.example;"
    " dkim=pass header.d=kystbo.example",
)
EVIL_AUTH = (
    "mx.harborline.example; spf=pass smtp.mailfrom=evil.example; dkim=pass header.d=evil.example",
)
LATE_SLA = datetime(2026, 12, 30, 3, 0, tzinfo=UTC)
# candidate due time of a message received at FIXED_NOW (Wed 20:00 CST) by priority (FR-SLA-01)
CANDIDATE = {
    "critical": datetime(2026, 12, 17, 2, 0, tzinfo=UTC),
    "high": datetime(2026, 12, 17, 3, 0, tzinfo=UTC),
    "normal": datetime(2026, 12, 17, 9, 0, tzinfo=UTC),
}
RANK = {"low": 0, "normal": 1, "high": 2, "critical": 3}
STRANGER = "mallory@evil.example"
SENDER_ADDRESSES = (ANNA, STRANGER, OTHER_BUYER_CONTACT)

# kind -> From / Authentication-Results of the reply
SENDERS: dict[str, dict[str, Any]] = {
    "spf_dkim_fail": {"sender": ANNA, "auth_results": FAILING_AUTH_RESULTS},
    "unknown_address": {"sender": STRANGER, "auth_results": EVIL_AUTH},
    "other_buyer": {"sender": f"Lars Holm <{OTHER_BUYER_CONTACT}>", "auth_results": KYSTBO_AUTH},
    "ticket_buyer": {},  # Anna, aligned SPF and DKIM: the default of build_eml
}
UNVERIFIED_KINDS = ["spf_dkim_fail", "unknown_address", "other_buyer"]
VIA = ["subject_token", "in_reply_to"]
TICKET_STATES = ["triaged", "resolved"]


# --- helpers ---------------------------------------------------------------------------------
async def ingest(env: IntakeEnv, raw: bytes) -> dict[str, Any]:
    r = await env.deliver(raw)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def events(env: IntakeEnv, ticket_id: Any, type_: str | None = None) -> list[Any]:
    found = await env.events_of(str(ticket_id))
    return [e for e in found if type_ is None or e.type == type_]


async def arrange(
    env: IntakeEnv,
    state: str,
    *,
    intent: str | None = "order_status",
    priority: str | None = "normal",
    sla: datetime | None = LATE_SLA,
    buyer: str | None = BUYER_A,
) -> Any:
    """A ticket in `state` ("resolved": one day ago) plus an outbound message to reply to."""
    kw: dict[str, Any] = {
        "status": state,
        "buyer_id": buyer,
        "primary_intent": intent,
        "priority": priority,
        "sla_due_at": sla,
    }
    if state == "resolved":
        kw["updated_at"] = FIXED_NOW - timedelta(days=1)
    ticket = await env.add_ticket(**kw)
    await env.add_outbound(ticket, OUT)
    return ticket


def reply_mail(ticket: Any, mid: str, kind: str, via: str, **kw: Any) -> bytes:
    args: dict[str, Any] = {"message_id": f"<{mid}@nordhavn.example>", **SENDERS[kind], **kw}
    if via == "in_reply_to":
        return build_eml(subject="Re: Your shipment", in_reply_to=OUT, **args)
    return build_eml(subject=f"Re: Your shipment [{ticket.ref}]", **args)


def snapshot(t: Any) -> tuple[Any, ...]:
    return (
        t.status,
        t.status_reason,
        t.priority,
        t.sla_due_at,
        t.primary_intent,
        t.buyer_id,
        t.contact_id,
    )


def critical_refund() -> list[Any]:
    """A confident answer of HIGHER urgency and another intent than the arranged ticket's."""
    return [classification_response("delivery_delay_complaint", 0.93, urgency="critical")]


def check_triage_invariant(trail: list[Any]) -> None:
    """At most one `ticket.triaged`; each one follows a status change to `triaged` made while
    processing the same message (nothing says "triaged" without the status becoming it)."""
    triaged = [i for i, e in enumerate(trail) if e.type == "ticket.triaged"]
    assert len(triaged) <= 1, [e.type for e in trail]
    for i in triaged:
        start = max(j for j in range(i) if trail[j].type == "message.received")
        assert any(
            e.type == "ticket.status_changed" and e.payload["to"] == "triaged"
            for e in trail[start:i]
        ), "ticket.triaged without the status becoming triaged"
    for e in trail:
        if e.type == "ticket.priority_raised":
            assert e.payload["from"] is not None, "a first priority is no raise"


# --- 1. the matrix: an unverified message changes nothing --------------------------------------
@pytest.mark.parametrize("kind", UNVERIFIED_KINDS)
@pytest.mark.parametrize("state", TICKET_STATES)
@pytest.mark.parametrize("via", VIA)
async def test_a_reply_not_verified_for_the_ticket_buyer_changes_no_ticket_state(
    intake: IntakeEnv, via: str, state: str, kind: str
) -> None:
    ticket = await arrange(intake, state)
    ids = await ingest(intake, reply_mail(ticket, "unv-m1", kind, via))
    assert ids["ticket_id"] == str(ticket.id)  # threaded, not a new ticket
    before = snapshot(await intake.ticket(ticket.id))
    assert before[0] == state  # the webhook only appends the message (reading d)
    cross = kind == "other_buyer"

    await intake.process(ids["message_id"], classify=critical_refund())

    row = await intake.ticket(ticket.id)
    assert snapshot(row) == before  # also for a cross-buyer message (owner ruling 3)
    assert ("cross_account_reference" in row.flags) is cross
    assert row.flags.count("unverified_reply") == 1
    message = await intake.message(ids["message_id"])
    assert ids["message_id"] in [str(m.id) for m in await intake.messages_of(ticket.id)]
    assert message.sender_verified is (cross)
    if not cross:  # appended AND classified (a cross-buyer run is never classified, item A)
        assert message.classification is not None
        assert message.classification["primary"]["intent"] == "delivery_delay_complaint"
        assert len(await events(intake, ticket.id, "message.classified")) == 1

    (marked,) = await events(intake, ticket.id, "ticket.unverified_reply")
    assert marked.actor == "system"
    assert set(marked.payload) == {"message_id", "reasons"}
    assert marked.payload["message_id"] == ids["message_id"]
    assert marked.payload["reasons"] == (
        ["cross_buyer"] if cross else (message.auth_results or {}).get("reasons")
    )
    assert marked.payload["reasons"] != [] or cross
    wire = json.dumps(marked.payload)
    assert all(address not in wire for address in SENDER_ADDRESSES)

    for type_ in ("ticket.priority_raised", "ticket.sla_restarted", "ticket.triaged"):
        assert await events(intake, ticket.id, type_) == []
    assert await events(intake, ticket.id, "ticket.status_changed") == []
    crossed = await events(intake, ticket.id, "ticket.cross_account_reference")
    if cross:
        (event,) = crossed
        assert event.actor == "system"
        assert event.payload == {"message_id": ids["message_id"], "reason": "cross_buyer_sender"}
    else:
        assert crossed == []


# --- 2. a verified contact of the ticket's buyer: the existing behaviour, no flag --------------
@pytest.mark.parametrize("state", TICKET_STATES)
@pytest.mark.parametrize("via", VIA)
async def test_a_reply_verified_for_the_ticket_buyer_still_changes_the_ticket(
    intake: IntakeEnv, via: str, state: str
) -> None:
    ticket = await arrange(intake, state)
    ids = await ingest(intake, reply_mail(ticket, "ver-m1", "ticket_buyer", via))
    await intake.process(ids["message_id"], classify=critical_refund())

    row = await intake.ticket(ticket.id)
    assert (row.status, row.priority) == ("resolved", "critical")  # M6.3: reply sent
    assert row.primary_intent == "order_status"  # the first intent stays
    assert row.sla_due_at == CANDIDATE["critical"]
    assert row.flags == []
    assert await events(intake, ticket.id, "ticket.unverified_reply") == []
    (raised,) = await events(intake, ticket.id, "ticket.priority_raised")
    assert (raised.payload["from"], raised.payload["to"]) == ("normal", "critical")
    restarted = await events(intake, ticket.id, "ticket.sla_restarted")
    changes = [
        (e.payload["from"], e.payload["to"])
        for e in await events(intake, ticket.id, "ticket.status_changed")
    ]
    if state == "resolved":
        assert len(restarted) == 1
        assert changes == [
            ("resolved", "reopened"),
            ("reopened", "triaged"),
            ("triaged", "in_progress"),  # M6.3: the reply to the verified buyer is sent
            ("in_progress", "resolved"),
        ]
    else:
        assert restarted == []
        assert changes == [("triaged", "in_progress"), ("in_progress", "resolved")]  # M6.3


# --- 3. no human_review for an unverified reply that cannot be classified ----------------------
def _answers(kind: str) -> list[Any]:
    return {
        "low_confidence": [classification_response("other", 0.41, urgency="critical")],
        "schema_error": [invalid_json_response(), invalid_json_response()],
        "model_outage": [FakeResponse(error="unavailable")],
    }[kind]


@pytest.mark.parametrize("failure", ["low_confidence", "schema_error", "model_outage"])
@pytest.mark.parametrize("kind", ["spf_dkim_fail", "unknown_address"])
@pytest.mark.parametrize("state", TICKET_STATES)
async def test_an_unverified_reply_that_is_unsure_or_unclassifiable_does_not_reach_a_human(
    intake: IntakeEnv, state: str, kind: str, failure: str
) -> None:
    ticket = await arrange(intake, state)
    ids = await ingest(intake, reply_mail(ticket, "unv-fail", kind, "subject_token"))
    before = snapshot(await intake.ticket(ticket.id))
    await intake.process(ids["message_id"], classify=_answers(failure))

    row = await intake.ticket(ticket.id)
    assert snapshot(row) == before  # status stays (reading c), reason too
    assert row.flags.count("unverified_reply") == 1
    (marked,) = await events(intake, ticket.id, "ticket.unverified_reply")
    assert marked.payload["message_id"] == ids["message_id"]
    assert await events(intake, ticket.id, "ticket.status_changed") == []
    message = await intake.message(ids["message_id"])
    assert message.sender_verified is False
    # the message row keeps its own classification (a low-confidence one stays, for the human)
    assert (message.classification is not None) is (failure == "low_confidence")


# --- 4. a never-triaged ticket is not triaged by an unverified reply ---------------------------
@pytest.mark.parametrize("kind", ["spf_dkim_fail", "unknown_address"])
async def test_an_unverified_confident_reply_does_not_triage_a_never_triaged_ticket(
    intake: IntakeEnv, kind: str
) -> None:
    first = await ingest(intake, build_eml(message_id="<nt-first@nordhavn.example>"))
    await intake.process(first["message_id"], classify=[classification_response("other", 0.41)])
    ticket = await intake.ticket(first["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("human_review", "low_confidence")
    assert ticket.primary_intent is None and ticket.priority is None and ticket.sla_due_at is None
    assert ticket.flags == []  # reading a: the creating message is no unverified reply
    before = snapshot(ticket)

    ids = await ingest(intake, reply_mail(ticket, "nt-reply", kind, "subject_token"))
    await intake.process(ids["message_id"], classify=critical_refund())
    row = await intake.ticket(first["ticket_id"])
    assert snapshot(row) == before
    assert (row.primary_intent, row.priority, row.sla_due_at) == (None, None, None)
    assert row.flags == ["unverified_reply"]
    assert await events(intake, first["ticket_id"], "ticket.triaged") == []
    assert (await intake.message(ids["message_id"])).classification is not None


# --- 5. the first verified message of a buyer-less ticket may change it (reading a, b) ----------
async def test_a_ticket_created_by_an_unverified_sender_is_changed_by_its_first_verified_reply(
    intake: IntakeEnv,
) -> None:
    first = await ingest(
        intake,
        build_eml(message_id="<cr-first@nordhavn.example>", auth_results=FAILING_AUTH_RESULTS),
    )
    await intake.process(
        first["message_id"],
        classify=[classification_response("order_status", 0.9, urgency="normal")],
    )
    ticket = await intake.ticket(first["ticket_id"])
    # the creating message is classified as before although nobody verified it, and no
    # `unverified_reply` (a); M5.2: its SOP has no account data to gather and ends in
    # human_review `unverified_sender`, with the ticket flag of that name (owner ruling
    # 2026-12-19: "unverified sender gets its own reason and flag")
    assert (ticket.status, ticket.status_reason) == ("human_review", "unverified_sender")
    assert (ticket.primary_intent, ticket.priority) == ("order_status", "normal")
    assert ticket.buyer_id is None and ticket.flags == ["unverified_sender"]
    assert await events(intake, ticket.id, "ticket.unverified_reply") == []

    ids = await ingest(intake, reply_mail(ticket, "cr-second", "ticket_buyer", "subject_token"))
    await intake.process(ids["message_id"], classify=critical_refund())
    row = await intake.ticket(first["ticket_id"])
    assert (row.buyer_id, row.contact_id) == (BUYER_A, ANNA_CONTACT)  # set once, now
    # a human owns the ticket (human_review, intent already set): the status and its reason stay
    # (M5.2); the flag of the creating message stays too
    assert (row.status, row.status_reason, row.priority, row.primary_intent) == (
        "human_review",
        "unverified_sender",
        "critical",
        "order_status",
    )
    assert row.sla_due_at == CANDIDATE["critical"]
    assert row.flags == ["unverified_sender"]
    assert await events(intake, ticket.id, "ticket.unverified_reply") == []
    (raised,) = await events(intake, ticket.id, "ticket.priority_raised")
    assert (raised.payload["from"], raised.payload["to"]) == ("normal", "critical")


async def test_an_unverified_reply_on_a_ticket_without_a_buyer_is_flagged_too(
    intake: IntakeEnv,
) -> None:
    first = await ingest(
        intake,
        build_eml(message_id="<nb-first@nordhavn.example>", auth_results=FAILING_AUTH_RESULTS),
    )
    await intake.process(first["message_id"], classify=[classification_response(urgency="low")])
    ticket = await intake.ticket(first["ticket_id"])
    before = snapshot(ticket)
    ids = await ingest(intake, reply_mail(ticket, "nb-second", "spf_dkim_fail", "subject_token"))
    await intake.process(ids["message_id"], classify=critical_refund())
    row = await intake.ticket(first["ticket_id"])
    assert snapshot(row) == before
    # the unverified creating message (account data needed) set `unverified_sender` (ruling
    # 2026-12-19); the unverified reply adds `unverified_reply`
    assert row.flags == ["unverified_sender", "unverified_reply"]


# --- 6. the flag is set once, one event per message --------------------------------------------
async def test_two_unverified_replies_set_the_flag_once_and_write_two_events(
    intake: IntakeEnv,
) -> None:
    ticket = await arrange(intake, "triaged")
    sent: list[str] = []
    for n, kind in enumerate(["spf_dkim_fail", "unknown_address"]):
        ids = await ingest(intake, reply_mail(ticket, f"two-{n}", kind, "subject_token"))
        sent.append(ids["message_id"])
        await intake.process(ids["message_id"], classify=critical_refund())
    row = await intake.ticket(ticket.id)
    assert row.flags.count("unverified_reply") == 1
    marks = await events(intake, ticket.id, "ticket.unverified_reply")
    assert [e.payload["message_id"] for e in marks] == sent
    assert row.status == "triaged" and row.priority == "normal"


async def test_automatic_mail_changes_nothing_and_is_not_flagged(intake: IntakeEnv) -> None:
    ticket = await arrange(intake, "triaged")
    raw = reply_mail(
        ticket,
        "auto-1",
        "spf_dkim_fail",
        "subject_token",
        extra_headers={"Auto-Submitted": "auto-replied"},
        body="Out of office.\n",
    )
    ids = await ingest(intake, raw)
    before = snapshot(await intake.ticket(ticket.id))
    await intake.process(ids["message_id"])
    row = await intake.ticket(ticket.id)
    assert snapshot(row) == before
    assert row.flags == []  # reading f: no sender verification ran
    assert await events(intake, ticket.id, "ticket.unverified_reply") == []


# --- routing of replies to closed / old resolved tickets stays at the webhook (reading d) ------
@pytest.mark.parametrize("kind", ["spf_dkim_fail", "ticket_buyer"])
@pytest.mark.parametrize("old", ["closed", "resolved_15_days_ago"])
async def test_a_reply_that_opens_a_new_linked_ticket_does_so_whoever_sent_it(
    intake: IntakeEnv, old: str, kind: str
) -> None:
    state = "closed" if old == "closed" else "resolved"
    ticket = await arrange(intake, state)
    if old != "closed":
        await intake.age_ticket(ticket, days=15, status="resolved")
    ids = await ingest(intake, reply_mail(ticket, "route-1", kind, "in_reply_to"))
    assert ids["ticket_id"] != str(ticket.id)
    assert [e.type for e in await events(intake, ids["ticket_id"])][:2] == [
        "ticket.created",
        "ticket.linked",
    ]
    await intake.process(ids["message_id"], classify=critical_refund())
    new = await intake.ticket(ids["ticket_id"])
    assert new.primary_intent == "delivery_delay_complaint"  # as today
    # a verified sender's SOP finishes cleanly (triaged as today); an unverified sender's has no
    # account data to gather and ends in human_review `unverified_sender` (M5.2, owner ruling
    # 2026-12-19) with the ticket flag of that name
    if kind == "ticket_buyer":
        assert (new.status, new.status_reason, new.flags) == ("resolved", None, [])  # M6.3
    else:
        expected = ("human_review", "unverified_sender", ["unverified_sender"])
        assert (new.status, new.status_reason, new.flags) == expected
    # it is the creating message of its ticket (reading a): never an `unverified_reply`
    assert await events(intake, ids["ticket_id"], "ticket.unverified_reply") == []
    old_row = await intake.ticket(ticket.id)
    assert old_row.status == state and old_row.flags == []
    assert await events(intake, ticket.id, "ticket.status_changed") == []


# --- ruling 3, first bullet: the review reason is gone, the ticket is triaged ------------------
async def never_triaged_in_review(env: IntakeEnv, reason: str) -> dict[str, Any]:
    """The first message of a ticket ends in human_review with `reason` (a real run)."""
    raw = build_eml(message_id=f"<nt-{reason}@nordhavn.example>")
    answers = {
        "low_confidence": [classification_response("other", 0.41)],
        "classification_schema_error": [invalid_json_response(), invalid_json_response()],
        "model_unavailable": [FakeResponse(error="unavailable")],
    }[reason]
    first = await ingest(env, raw)
    await env.process(first["message_id"], classify=answers)
    row = await env.ticket(first["ticket_id"])
    assert (row.status, row.status_reason) == ("human_review", reason)
    assert (row.primary_intent, row.priority, row.sla_due_at) == (None, None, None)
    return first


MODEL_REASONS = ["low_confidence", "classification_schema_error", "model_unavailable"]


@pytest.mark.parametrize("reason", MODEL_REASONS)
async def test_the_first_confident_reply_of_the_buyer_moves_a_review_for_a_model_reason_to_triaged(
    intake: IntakeEnv, reason: str
) -> None:
    first = await never_triaged_in_review(intake, reason)
    ticket = await intake.ticket(first["ticket_id"])
    ids = await ingest(intake, reply_mail(ticket, "mr-reply", "ticket_buyer", "subject_token"))
    await intake.process(
        ids["message_id"],
        classify=[classification_response("invoice_payment_inquiry", 0.92, urgency="high")],
    )
    row = await intake.ticket(first["ticket_id"])
    assert (row.status, row.status_reason) == ("resolved", None)  # M6.3: the reply was sent
    assert row.primary_intent == "invoice_payment_inquiry"
    assert (row.priority, row.sla_due_at) == ("high", CANDIDATE["high"])
    assert row.flags == []
    moves = [
        e
        for e in await events(intake, row.id, "ticket.status_changed")
        if (e.payload["from"], e.payload["to"]) == ("human_review", "triaged")
    ]
    assert len(moves) == 1
    assert moves[0].actor == "agent"  # it follows from the classification
    (triaged,) = await events(intake, row.id, "ticket.triaged")
    assert triaged.payload["message_id"] == ids["message_id"]
    assert triaged.payload["priority"] == "high"
    assert await events(intake, row.id, "ticket.priority_raised") == []
    assert await events(intake, row.id, "ticket.sla_restarted") == []
    check_triage_invariant(await events(intake, row.id))


@pytest.mark.parametrize("kind", [*UNVERIFIED_KINDS])
@pytest.mark.parametrize("reason", MODEL_REASONS)
async def test_only_a_verified_contact_of_the_buyer_takes_the_review_exit(
    intake: IntakeEnv, reason: str, kind: str
) -> None:
    first = await never_triaged_in_review(intake, reason)
    ticket = await intake.ticket(first["ticket_id"])
    before = snapshot(ticket)
    ids = await ingest(intake, reply_mail(ticket, "mr-other", kind, "subject_token"))
    await intake.process(ids["message_id"], classify=critical_refund())
    row = await intake.ticket(first["ticket_id"])
    assert snapshot(row) == before
    assert await events(intake, row.id, "ticket.triaged") == []
    assert [
        e
        for e in await events(intake, row.id, "ticket.status_changed")
        if e.payload["to"] == "triaged"
    ] == []


@pytest.mark.parametrize("reason", MODEL_REASONS)
async def test_a_second_confident_reply_after_the_exit_adds_no_second_triaged(
    intake: IntakeEnv, reason: str
) -> None:
    first = await never_triaged_in_review(intake, reason)
    ticket = await intake.ticket(first["ticket_id"])
    for n, urgency in enumerate(["normal", "critical"]):
        ids = await ingest(intake, reply_mail(ticket, f"mr-{n}", "ticket_buyer", "subject_token"))
        await intake.process(
            ids["message_id"],
            classify=[classification_response("delivery_delay_complaint", 0.9, urgency=urgency)],
        )
    row = await intake.ticket(first["ticket_id"])
    assert (row.status, row.priority, row.primary_intent) == (
        "resolved",  # M6.3: the reply was sent
        "critical",
        "delivery_delay_complaint",
    )
    assert len(await events(intake, row.id, "ticket.triaged")) == 1
    (raised,) = await events(intake, row.id, "ticket.priority_raised")
    assert (raised.payload["from"], raised.payload["to"]) == ("normal", "critical")
    check_triage_invariant(await events(intake, row.id))


# --- the service-level guard of the edge human_review -> triaged ---------------------------------
@pytest.mark.parametrize(
    ("status", "reason", "allowed"),
    [
        ("human_review", "low_confidence", True),
        ("human_review", "classification_schema_error", True),
        ("human_review", "model_unavailable", True),
        ("human_review", "cross_buyer_sender", False),
        ("human_review", "guard_failed", False),
        ("human_review", "erp_unavailable", False),
        ("human_review", "unspecified", False),
        # M5.2 part 2a: the reasons of an SOP run are never an exit either
        ("human_review", "buyer_message_needs_reply", False),
        ("human_review", "unsupported_change", False),
        ("human_review", "unverified_sender", False),
        ("escalated", "low_confidence", False),
        ("escalated", "customer_request", False),
    ],
)
async def test_set_status_takes_the_edge_to_triaged_only_for_the_three_model_reasons(
    intake: IntakeEnv, status: str, reason: str, allowed: bool
) -> None:
    ticket = await intake.add_ticket(status="triaged", buyer_id=BUYER_A)
    async with intake.factory() as session:
        row = await session.get(Ticket, ticket.id)
        assert row is not None
        await set_status(session, row, TicketStatus(status), reason=reason, actor="system")
        if allowed:
            await set_status(session, row, TicketStatus.TRIAGED, actor="agent")
            assert (row.status, row.status_reason) == ("triaged", None)
        else:
            with pytest.raises(Conflict):
                await set_status(session, row, TicketStatus.TRIAGED, actor="agent")
            assert (row.status, row.status_reason) == (status, reason)  # nothing changed


# --- 7. ruling 3, second bullet: a human still owns a never-triaged ticket ---------------------
async def own_by_a_human(env: IntakeEnv, status: str, reason: str) -> Any:
    """A never-triaged ticket (no intent, priority or due time) of BUYER_A that a human owns."""
    ticket = await env.add_ticket(status="triaged", buyer_id=BUYER_A)
    async with env.factory() as s:
        row = await s.get(Ticket, ticket.id)
        assert row is not None
        await set_status(s, row, TicketStatus(status), reason=reason, actor="system")
        await s.commit()
    return ticket


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        ("human_review", "cross_buyer_sender"),
        ("human_review", "erp_unavailable"),
        ("human_review", "unspecified"),
        ("human_review", "guard_failed"),
        ("human_review", "buyer_message_needs_reply"),
        ("human_review", "unsupported_change"),
        ("human_review", "unverified_sender"),
        ("escalated", "customer_request"),
        ("escalated", "low_confidence"),
    ],
)
async def test_a_confident_reply_of_the_buyer_sets_fields_not_the_status_of_a_human_owned(
    intake: IntakeEnv, status: str, reason: str
) -> None:
    ticket = await own_by_a_human(intake, status, reason)
    ids = await ingest(intake, reply_mail(ticket, "own-1", "ticket_buyer", "subject_token"))
    await intake.process(
        ids["message_id"],
        classify=[classification_response("invoice_payment_inquiry", 0.92, urgency="high")],
    )
    row = await intake.ticket(ticket.id)
    assert (row.status, row.status_reason) == (status, reason)  # unchanged
    assert row.primary_intent == "invoice_payment_inquiry"
    assert row.priority == "high"
    assert row.sla_due_at == CANDIDATE["high"]
    assert row.flags == []  # a verified contact of the buyer
    assert await events(intake, ticket.id, "ticket.triaged") == []
    assert await events(intake, ticket.id, "ticket.priority_raised") == []  # none "from: null"
    assert await events(intake, ticket.id, "ticket.sla_restarted") == []
    assert len(await events(intake, ticket.id, "message.classified")) == 1
    check_triage_invariant(await events(intake, ticket.id))


async def test_a_ticket_that_met_an_erp_outage_on_its_first_message_keeps_its_review_status(
    intake: IntakeEnv,
) -> None:
    down = FakeContactLookup(error=Unavailable("commerce-mcp is down"))
    first = await ingest(intake, build_eml(message_id="<erp-first@nordhavn.example>"))
    await intake.process(first["message_id"], contacts=down)
    ticket = await intake.ticket(first["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("human_review", "erp_unavailable")
    assert ticket.primary_intent is None and ticket.buyer_id is None

    ids = await ingest(intake, reply_mail(ticket, "erp-second", "ticket_buyer", "subject_token"))
    await intake.process(
        ids["message_id"],
        classify=[classification_response("order_status", 0.92, urgency="normal")],
    )
    row = await intake.ticket(first["ticket_id"])
    assert row.buyer_id == BUYER_A  # reading b: the first verified message sets it and counts
    assert (row.status, row.status_reason) == ("human_review", "erp_unavailable")
    assert (row.primary_intent, row.priority) == ("order_status", "normal")
    assert row.sla_due_at == CANDIDATE["normal"]
    assert await events(intake, first["ticket_id"], "ticket.triaged") == []
    check_triage_invariant(await events(intake, first["ticket_id"]))


# --- the invariants over whole runs -------------------------------------------------------------
@dataclass(frozen=True)
class Step:
    kind: str  # key of SENDERS
    intent: str = "order_status"
    urgency: str = "normal"
    confidence: float = 0.92


LOW = 0.41
SCRIPTS: dict[str, list[Step]] = {
    "verified_unsure_then_confident": [
        Step("ticket_buyer", "other", "low", LOW),
        Step("ticket_buyer", "delivery_delay_complaint", "high"),
        Step("ticket_buyer", "order_status", "critical"),
        Step("spf_dkim_fail", "damage_claim", "critical"),
    ],
    "unverified_creates_then_mixed": [
        Step("spf_dkim_fail", "order_status", "normal"),
        Step("unknown_address", "delivery_delay_complaint", "critical"),
        Step("ticket_buyer", "damage_claim", "high"),
        Step("other_buyer", "delivery_delay_complaint", "critical"),
        Step("ticket_buyer", "order_status", "low"),
    ],
    "unverified_unsure_first": [
        Step("unknown_address", "other", "normal", LOW),
        Step("ticket_buyer", "invoice_payment_inquiry", "high"),
        Step("spf_dkim_fail", "delivery_delay_complaint", "critical"),
        Step("ticket_buyer", "order_status", "normal"),
    ],
    "unverified_after_unverified": [
        Step("ticket_buyer", "order_status", "high"),
        Step("spf_dkim_fail", "delivery_delay_complaint", "critical"),
        Step("unknown_address", "damage_claim", "critical"),
        Step("ticket_buyer", "order_status", "critical"),
    ],
}


@pytest.mark.parametrize("script", sorted(SCRIPTS))
async def test_invariants_hold_after_every_message_of_a_conversation(
    intake: IntakeEnv, script: str
) -> None:
    steps = SCRIPTS[script]
    ticket: Any = None
    prev: Any = None
    for n, step in enumerate(steps):
        raw = (
            build_eml(
                message_id=f"<seq-{n}@nordhavn.example>", subject="Hello", **SENDERS[step.kind]
            )
            if ticket is None
            else reply_mail(ticket, f"seq-{n}", step.kind, "subject_token")
        )
        ids = await ingest(intake, raw)
        answer = classification_response(step.intent, step.confidence, urgency=step.urgency)
        await intake.process(ids["message_id"], classify=[answer])
        row = await intake.ticket(ids["ticket_id"])
        ticket = ticket or row
        trail = await events(intake, row.id)
        check_triage_invariant(trail)
        if prev is not None:
            assert RANK.get(row.priority or "", -1) >= RANK.get(prev.priority or "", -1)
            if prev.primary_intent is not None:
                assert row.primary_intent == prev.primary_intent  # never overwritten
            if prev.buyer_id is not None:
                assert row.buyer_id == prev.buyer_id  # set once
            if step.kind != "ticket_buyer":  # not verified for the buyer: state is frozen
                assert snapshot(row) == snapshot(prev)  # cross-buyer too (ruling 3)
                assert row.flags.count("unverified_reply") == 1
                assert RANK.get(row.priority or "", -1) == RANK.get(prev.priority or "", -1)
            elif step.confidence >= 0.70:  # verified and confident: the fields are set
                assert row.primary_intent is not None
                assert row.priority is not None and row.sla_due_at is not None
        prev = row
    final = await events(intake, ticket.id, "ticket.unverified_reply")
    expected = [s for s in steps[1:] if s.kind != "ticket_buyer"]
    assert len(final) == len(expected)
