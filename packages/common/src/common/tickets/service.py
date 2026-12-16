"""Ticket operations that must leave an audit event."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from common.tickets.events import append_event
from common.tickets.models import Ticket, TicketEvent
from common.tickets.status import TicketStatus, validate_transition
from common.time import utcnow

STATUS_CHANGED = "ticket.status_changed"


async def set_status(
    session: AsyncSession,
    ticket: Ticket,
    new: TicketStatus,
    *,
    reason: str | None = None,
    actor: str,
) -> TicketEvent:
    """Move `ticket` to `new` and record one `ticket.status_changed` event (no commit).

    Raises `Conflict` / `ValidationError` before anything is changed.
    """
    current = TicketStatus(ticket.status)
    validate_transition(current, new, reason)
    ticket.status = new.value
    ticket.status_reason = reason
    ticket.updated_at = utcnow()
    return await append_event(
        session,
        ticket_id=ticket.id,
        type=STATUS_CHANGED,
        actor=actor,
        payload={"from": current.value, "to": new.value, "reason": reason},
    )


__all__ = ["STATUS_CHANGED", "set_status"]
