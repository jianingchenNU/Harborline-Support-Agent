"""Ticket operations that must leave an audit event.

Linking (M5.1c, owner note 3 of M5.1 / M3 gate round 4: "Move such a message to a new linked
ticket in the worker, as the webhook does for closed tickets"): the webhook (`api.inbound`) and
the worker (`agent.runs.move`) route a message to a new linked ticket with the SAME two
functions, `routes_to_new_ticket` and `open_linked_ticket`; nothing else writes `ticket.linked`.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from common.db import session_now
from common.errors import Conflict
from common.tickets.events import append_event
from common.tickets.models import Ticket, TicketEvent
from common.tickets.status import TicketStatus, review_exit_allowed, validate_transition

STATUS_CHANGED = "ticket.status_changed"
TICKET_CREATED = "ticket.created"
TICKET_LINKED = "ticket.linked"
# A resolved ticket older than this (by `updated_at`) gets no more messages: a reply opens a new
# linked ticket (rest-api.md "Threading"). Exactly 14 days is still inside the window.
REOPEN_WINDOW = timedelta(days=14)
ACTOR_SYSTEM = "system"


def routes_to_new_ticket(ticket: Ticket, now: datetime) -> bool:
    """True when a message for `ticket` must go to a new linked ticket instead: the ticket is
    `closed`, or `resolved` and `now - updated_at` is more than `REOPEN_WINDOW` (14 days)."""
    if ticket.status == TicketStatus.CLOSED.value:
        return True
    return ticket.status == TicketStatus.RESOLVED.value and now - ticket.updated_at > REOPEN_WINDOW


async def open_ticket(session: AsyncSession, now: datetime) -> Ticket:
    """A new ticket (`new`, created and updated at `now`) and its `ticket.created` event
    (actor `system`; payload `ticket_no`). Flushed, not committed."""
    ticket = Ticket(status=TicketStatus.NEW.value, created_at=now, updated_at=now)
    session.add(ticket)
    await session.flush()
    await session.refresh(ticket)  # ticket_no comes from the sequence
    await append_event(
        session,
        ticket_id=ticket.id,
        type=TICKET_CREATED,
        actor=ACTOR_SYSTEM,
        payload={"ticket_no": ticket.ticket_no},
    )
    return ticket


async def open_linked_ticket(session: AsyncSession, previous: Ticket, now: datetime) -> Ticket:
    """A new ticket linked to `previous`: `ticket.created`, then `ticket.linked`
    (`previous_ticket_id`, `previous_ticket_no`; actor `system`) on the new ticket, nothing on
    `previous`. Flushed, not committed.

    The caller writes the moved or received message's `message.received` on the new ticket in
    the same transaction, right after: `agent.deps.message_created_ticket` recognises the
    creating message only when nothing but `ticket.linked` stands between `ticket.created` and
    its `message.received`.
    """
    ticket = await open_ticket(session, now)
    await append_event(
        session,
        ticket_id=ticket.id,
        type=TICKET_LINKED,
        actor=ACTOR_SYSTEM,
        payload={"previous_ticket_id": str(previous.id), "previous_ticket_no": previous.ticket_no},
    )
    return ticket


async def set_status(
    session: AsyncSession,
    ticket: Ticket,
    new: TicketStatus,
    *,
    reason: str | None = None,
    actor: str,
    message_id: UUID | None = None,
) -> TicketEvent:
    """Move `ticket` to `new` and record one `ticket.status_changed` event (no commit).

    Raises `Conflict` / `ValidationError` before anything is changed. `human_review → triaged`
    needs a current `status_reason` in `status.REVIEW_EXIT_REASONS` (else `Conflict`).
    `message_id`: the message whose run needs a person, for a move to `human_review`; the event
    names it (`agent.held_reply.other_open_need` reads it).
    """
    current = TicketStatus(ticket.status)
    validate_transition(current, new, reason)
    if (
        current is TicketStatus.HUMAN_REVIEW
        and new is TicketStatus.TRIAGED
        and not review_exit_allowed(current, ticket.status_reason)
    ):
        # Owner ruling 2026-12-17: only a review for a model-side reason has this exit.
        raise Conflict(
            "ticket status transition human_review → triaged is not allowed for this review reason",
            details={"from": current.value, "to": new.value, "status_reason": ticket.status_reason},
        )
    ticket.status = new.value
    ticket.status_reason = reason
    ticket.updated_at = session_now(session)
    payload = {"from": current.value, "to": new.value, "reason": reason}
    if message_id is not None:
        payload["message_id"] = str(message_id)
    return await append_event(
        session,
        ticket_id=ticket.id,
        type=STATUS_CHANGED,
        actor=actor,
        payload=payload,
    )


__all__ = [
    "REOPEN_WINDOW",
    "STATUS_CHANGED",
    "TICKET_CREATED",
    "TICKET_LINKED",
    "open_linked_ticket",
    "open_ticket",
    "routes_to_new_ticket",
    "set_status",
]
