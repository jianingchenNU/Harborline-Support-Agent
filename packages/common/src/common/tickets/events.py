"""Append to the ticket audit trail (`app.ticket_events`, append-only)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from common.db import session_now
from common.tickets.models import TicketEvent
from common.tracing import current_trace_id


async def append_event(
    session: AsyncSession,
    *,
    ticket_id: UUID,
    type: str,
    actor: str,
    payload: dict[str, Any] | None = None,
    policy_version: str | None = None,
    trace_id: str | None = None,
    at: datetime | None = None,
) -> TicketEvent:
    """Add one event and flush it (the caller owns the transaction). `at`: None is the
    run clock now (`session_now`)."""
    event = TicketEvent(
        ticket_id=ticket_id,
        type=type,
        actor=actor,
        payload=dict(payload) if payload else {},
        policy_version=policy_version,
        trace_id=trace_id if trace_id is not None else current_trace_id(),
        at=session_now(session) if at is None else at,
    )
    session.add(event)
    await session.flush()
    return event


__all__ = ["append_event"]
