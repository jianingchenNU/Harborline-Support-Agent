"""Node `close_silently`: noise and automatic mail get no reply (FR-INT-04).

A ticket that this message created (`new`) is closed with reason `auto_reply_or_noise`. An
automatic mail threaded onto an existing ticket leaves that ticket's status alone: an
out-of-office note must not close a case that is being worked on. Nothing is sent either way.
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig

from agent.deps import load_ticket, run_context
from agent.state import TicketState
from common.logging import get_logger
from common.tickets.service import set_status
from common.tickets.status import TicketStatus

NAME = "close_silently"
ACTOR = "system"  # decided by headers, not by a model (owner ruling 1, 2026-12-17)
REASON = "auto_reply_or_noise"

_log = get_logger(__name__)


async def close_silently(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    ticket = await load_ticket(ctx.session, state)
    if ticket.status == TicketStatus.NEW.value:
        await set_status(ctx.session, ticket, TicketStatus.CLOSED, reason=REASON, actor=ACTOR)
    else:
        _log.info(
            "auto_reply_ignored",
            ticket_id=str(ticket.id),
            message_id=state["message_id"],
            status=ticket.status,
        )
    return {"path": [NAME]}


__all__ = ["NAME", "REASON", "close_silently"]
