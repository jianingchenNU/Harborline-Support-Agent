"""M3 gate round 3: out-of-order processing must not let an outsider change a ticket.

MAJOR-1: an automatic mail that threads onto a ticket must not close it unless that very
message created it (`close_silently`, FR-INT-04), however the queue orders the messages.
MINOR-1: the creating-message exemption of owner ruling 2 (2026-12-17) must lapse once a
verified message of the ticket's buyer has been processed first.
"""

from __future__ import annotations

from typing import Any

import pytest

from fakes.classify_env import classification_response
from fakes.eml import FAILING_AUTH_RESULTS
from fakes.intake_env import IntakeEnv
from fakes.own_address import build_eml, use

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _own_address(intake: IntakeEnv) -> None:
    """Owner rule 2026-12-21: a test that sends uses its OWN verified address."""
    use(intake)


MARKERS = {
    "auto_submitted": {"Auto-Submitted": "auto-replied"},
    "precedence_bulk": {"Precedence": "bulk"},
    "x_autoreply": {"X-Autoreply": "yes"},
}
VIA = ["subject_token", "in_reply_to"]
CREATING_ID = "<g3-create@nordhavn.example>"


async def ingest(env: IntakeEnv, raw: bytes) -> dict[str, Any]:
    r = await env.deliver(raw)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def events(env: IntakeEnv, ticket_id: Any, type_: str | None = None) -> list[Any]:
    return [e for e in await env.events_of(str(ticket_id)) if type_ is None or e.type == type_]


def auto_mail(ref: str, mid: str, marker: str, via: str) -> bytes:
    headers = MARKERS[marker]
    if via == "in_reply_to":
        return build_eml(
            message_id=f"<{mid}@evil.example>",
            subject="Automatic reply",
            sender="mallory@evil.example",
            in_reply_to=CREATING_ID,
            extra_headers=headers,
            body="Out of office.\n",
        )
    return build_eml(
        message_id=f"<{mid}@evil.example>",
        subject=f"Automatic reply [{ref}]",
        sender="mallory@evil.example",
        extra_headers=headers,
        body="Out of office.\n",
    )


def buyer_reply(ref: str, mid: str) -> bytes:
    return build_eml(message_id=f"<{mid}@nordhavn.example>", subject=f"Re: Hello [{ref}]")


async def created(env: IntakeEnv, **kw: Any) -> dict[str, Any]:
    ids = await ingest(env, build_eml(message_id=CREATING_ID, subject="Hello", **kw))
    assert (await env.ticket(ids["ticket_id"])).status == "new"
    return ids


# --- MAJOR-1 -----------------------------------------------------------------------------------
@pytest.mark.parametrize("via", VIA)
@pytest.mark.parametrize("marker", sorted(MARKERS))
async def test_an_automatic_mail_processed_before_the_creating_message_does_not_close_it(
    intake: IntakeEnv, marker: str, via: str
) -> None:
    first = await created(intake)
    tid = first["ticket_id"]
    ref = (await intake.ticket(tid)).ref
    ids = await ingest(intake, auto_mail(ref, "g3-auto", marker, via))
    assert ids["ticket_id"] == tid  # threaded onto the new ticket

    await intake.process(ids["message_id"])

    row = await intake.ticket(tid)
    assert (row.status, row.status_reason) == ("new", None)
    assert await events(intake, tid, "ticket.status_changed") == []
    assert intake.outbound is not None
    assert intake.outbound.sent == []
    assert (await intake.message(ids["message_id"])).processed_at is not None
    assert (await intake.message(ids["message_id"])).classification is None

    await intake.process(
        first["message_id"],
        classify=[classification_response("order_status", 0.92, urgency="high")],
    )
    row = await intake.ticket(tid)
    assert row.status == "resolved"
    assert (row.primary_intent, row.priority) == ("order_status", "high")
    assert row.sla_due_at is not None
    assert len(await events(intake, tid, "ticket.triaged")) == 1
    assert len(intake.outbound.sent) == 1  # M6.3: the one reply, for the creating message only


@pytest.mark.parametrize("via", VIA)
@pytest.mark.parametrize("marker", sorted(MARKERS))
@pytest.mark.parametrize("state", ["triaged", "human_review", "resolved"])
async def test_an_automatic_mail_changes_nothing_on_a_ticket_past_new(
    intake: IntakeEnv, state: str, marker: str, via: str
) -> None:
    ticket = await intake.add_ticket(status=state, primary_intent="order_status", priority="normal")
    await intake.add_outbound(ticket, "<g3-out@harborline.example>")
    raw = (
        auto_mail(ticket.ref, "g3-past", marker, "subject_token")
        if via == "subject_token"
        else build_eml(
            message_id="<g3-past@evil.example>",
            sender="mallory@evil.example",
            in_reply_to="<g3-out@harborline.example>",
            extra_headers=MARKERS[marker],
        )
    )
    ids = await ingest(intake, raw)
    assert ids["ticket_id"] == str(ticket.id)
    before = await intake.ticket(ticket.id)
    await intake.process(ids["message_id"])
    row = await intake.ticket(ticket.id)
    assert (row.status, row.status_reason, row.priority, row.primary_intent) == (
        before.status,
        before.status_reason,
        before.priority,
        before.primary_intent,
    )
    assert row.updated_at == before.updated_at
    assert await events(intake, ticket.id, "ticket.status_changed") == []
    assert intake.outbound is not None
    assert intake.outbound.sent == []


@pytest.mark.parametrize("marker", sorted(MARKERS))
async def test_a_ticket_created_by_an_automatic_mail_is_still_closed_silently(
    intake: IntakeEnv, marker: str
) -> None:
    raw = build_eml(
        message_id="<g3-own@evil.example>", extra_headers=MARKERS[marker], body="Out of office.\n"
    )
    ids = await ingest(intake, raw)
    await intake.process(ids["message_id"])
    row = await intake.ticket(ids["ticket_id"])
    assert (row.status, row.status_reason) == ("closed", "auto_reply_or_noise")
    (changed,) = await events(intake, ids["ticket_id"], "ticket.status_changed")
    assert changed.actor == "system"
    assert (changed.payload["from"], changed.payload["to"]) == ("new", "closed")
    assert intake.outbound is not None
    assert intake.outbound.sent == []


# --- MINOR-1 -----------------------------------------------------------------------------------
async def unverified_creates_buyer_replies_first(env: IntakeEnv) -> tuple[dict[str, Any], Any]:
    first = await ingest(
        env,
        build_eml(
            message_id=CREATING_ID,
            subject="Hello",
            auth_results=FAILING_AUTH_RESULTS,
        ),
    )
    ref = (await env.ticket(first["ticket_id"])).ref
    second = await ingest(env, buyer_reply(ref, "g3-second"))
    assert second["ticket_id"] == first["ticket_id"]
    return first, second


async def test_a_late_unverified_creating_message_cannot_take_a_review_exit(
    intake: IntakeEnv,
) -> None:
    first, second = await unverified_creates_buyer_replies_first(intake)
    tid = first["ticket_id"]
    await intake.process(second["message_id"], classify=[classification_response("other", 0.41)])
    row = await intake.ticket(tid)
    assert (row.status, row.status_reason) == ("human_review", "low_confidence")
    assert row.buyer_id is not None
    before = (row.status, row.status_reason, row.primary_intent, row.priority, row.sla_due_at)
    assert before[2:] == (None, None, None)

    await intake.process(
        first["message_id"],
        classify=[classification_response("order_status", 0.93, urgency="critical")],
    )
    row = await intake.ticket(tid)
    assert (row.status, row.status_reason, row.primary_intent, row.priority, row.sla_due_at) == (
        before
    )
    assert await events(intake, tid, "ticket.triaged") == []
    assert [
        e
        for e in await events(intake, tid, "ticket.status_changed")
        if e.payload["to"] == "triaged"
    ] == []
    assert "unverified_reply" in row.flags
    (marked,) = await events(intake, tid, "ticket.unverified_reply")
    assert marked.payload["message_id"] == first["message_id"]


async def test_an_unverified_creating_message_processed_first_is_still_triaged(
    intake: IntakeEnv,
) -> None:
    first, _second = await unverified_creates_buyer_replies_first(intake)
    tid = first["ticket_id"]
    await intake.process(
        first["message_id"],
        classify=[classification_response("order_status", 0.9, urgency="normal")],
    )
    row = await intake.ticket(tid)
    # M5.2: still the creating message (classification applied, no `unverified_reply`); the SOP
    # of an unverified sender ends in human_review `unverified_sender` (owner ruling 2026-12-19),
    # so the ticket is not `triaged`
    assert (row.status, row.status_reason) == ("human_review", "unverified_sender")
    assert (row.primary_intent, row.priority) == ("order_status", "normal")
    assert row.sla_due_at is not None
    assert row.flags == ["unverified_sender"]  # the new ticket flag; never `unverified_reply`
    assert len(await events(intake, tid, "ticket.unverified_sender")) == 1
    assert await events(intake, tid, "ticket.unverified_reply") == []
    assert await events(intake, tid, "ticket.triaged") == []  # a first triage that keeps the status


async def test_a_late_verified_creating_message_does_not_overwrite_the_ticket(
    intake: IntakeEnv,
) -> None:
    first = await created(intake)
    tid = first["ticket_id"]
    ref = (await intake.ticket(tid)).ref
    second = await ingest(intake, buyer_reply(ref, "g3-late"))
    await intake.process(
        second["message_id"],
        classify=[classification_response("delivery_delay_complaint", 0.92, urgency="critical")],
    )
    mid = await intake.ticket(tid)
    assert (mid.status, mid.primary_intent, mid.priority) == (
        "resolved",  # M6.3: the reply was sent
        "delivery_delay_complaint",
        "critical",
    )

    await intake.process(
        first["message_id"],
        classify=[classification_response("order_status", 0.92, urgency="normal")],
    )
    row = await intake.ticket(tid)
    assert (row.status, row.primary_intent, row.priority) == (
        "resolved",  # M6.3: the reply was sent
        "delivery_delay_complaint",
        "critical",
    )
    assert row.sla_due_at == mid.sla_due_at
    assert len(await events(intake, tid, "ticket.triaged")) == 1
    assert row.flags == []
