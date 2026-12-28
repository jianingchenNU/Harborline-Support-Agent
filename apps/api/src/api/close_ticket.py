"""The person who has taken a ticket closes it with a reason (M7b.4). No mail is sent; a later mail
of the buyer opens a new ticket (`common.tickets.service.routes_to_new_ticket`)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from agent.held_reply import MESSAGE_SEQ
from api.approvals.errors import ApiError
from api.auth import AuthenticatedUser
from api.own_reply import require_owner
from common.tickets.events import append_event
from common.tickets.models import Ticket, TicketEvent
from common.tickets.service import set_status
from common.tickets.status import TicketStatus

EVENT_CLOSED = "ticket.closed"

# A released reply without a mail row, or a mail that is going out. One that may have gone out
# (`message.reply_uncertain`) gets no other result, so it does not count.
_ON_ITS_WAY = text(
    "SELECT EXISTS (SELECT 1 FROM app.reply_drafts d WHERE d.ticket_id = :t"
    " AND d.status = 'released' AND NOT EXISTS ("
    " SELECT 1 FROM app.outbound_messages o WHERE o.draft_id = d.id)) OR EXISTS ("
    " SELECT 1 FROM app.outbound_messages o WHERE o.ticket_id = :t AND o.kind = 'reply'"
    " AND o.status = 'sending' AND NOT EXISTS (SELECT 1 FROM app.ticket_events e"
    " WHERE e.ticket_id = :t AND e.type = 'message.reply_uncertain'"
    " AND e.payload ->> 'draft_id' = o.draft_id::text))"
)


_NEWEST_INBOUND = text(
    "SELECT m.id FROM app.messages m WHERE m.ticket_id = :t AND m.direction = 'inbound'"  # noqa: S608
    f" ORDER BY m.received_at DESC, {MESSAGE_SEQ} DESC, m.id DESC LIMIT 1"
)


async def close_ticket(
    session: AsyncSession,
    user: AuthenticatedUser,
    ticket_id: UUID,
    reason: str,
    note: str,
    *,
    last_message_id: UUID | None = None,
) -> None:
    """Close, or raise `ApiError`; returns also when this person closed it like this before.
    `last_message_id`: the newest inbound message the person has seen; None: not checked."""
    ticket = await session.get(Ticket, ticket_id, with_for_update=True, populate_existing=True)
    if ticket is None:
        raise ApiError(404, "not_found")
    require_owner(ticket, user)
    actor = f"user:{user.user_id}"
    payload: dict[str, Any] = {"reason": reason, "text": note}
    if ticket.status == TicketStatus.CLOSED.value:
        last = await session.scalar(
            select(TicketEvent)
            .where(TicketEvent.ticket_id == ticket_id, TicketEvent.type == EVENT_CLOSED)
            .order_by(TicketEvent.id.desc())
            .limit(1)
        )
        if last is not None and last.actor == actor and last.payload == payload:
            return
        raise ApiError(409, "ticket_closed")
    if last_message_id is not None:
        newest = await session.scalar(_NEWEST_INBOUND, {"t": ticket_id})
        if newest != last_message_id:
            raise ApiError(409, "new_message")
    if await session.scalar(_ON_ITS_WAY, {"t": ticket_id}):
        raise ApiError(409, "reply_in_progress")
    await set_status(session, ticket, TicketStatus.CLOSED, reason=reason, actor=actor)
    await append_event(
        session, ticket_id=ticket_id, type=EVENT_CLOSED, actor=actor, payload=payload
    )


__all__ = ["close_ticket"]
