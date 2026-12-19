"""Node `close_silently`: noise and automatic mail get no reply (FR-INT-04).

A ticket is closed with reason `auto_reply_or_noise` only when THIS message created it and it is
still `new`. An automatic mail threaded onto an existing ticket changes nothing on it, whatever
its status, also when it is still `new` because the creating message has not been processed
yet: anyone can send an out-of-office note onto a thread, and the order of the queue must not
decide whether a case is closed. Such a mail leaves a log line only. Nothing is sent either way.
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import load_message, load_ticket, message_created_ticket, record_effect, run_context
from agent.state import TicketState
from common.logging import get_logger
from common.tickets.service import set_status
from common.tickets.status import TicketStatus

NAME = "close_silently"
ACTOR = "system"  # decided by headers, not by a model (owner ruling 1, 2026-12-17)
REASON = "auto_reply_or_noise"

_log = get_logger(__name__)


async def _write(session: AsyncSession, state: TicketState) -> dict[str, Any]:
    ticket = await load_ticket(session, state)
    message = await load_message(session, state)
    if ticket.status == TicketStatus.NEW.value and await message_created_ticket(
        session, ticket, message
    ):
        await set_status(session, ticket, TicketStatus.CLOSED, reason=REASON, actor=ACTOR)
    else:
        _log.info(
            "auto_reply_ignored",
            ticket_id=str(ticket.id),
            message_id=state["message_id"],
            status=ticket.status,
        )
    return {"path": [NAME]}


async def close_silently(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    async def write(session: AsyncSession) -> dict[str, Any]:
        return await _write(session, state)

    return await record_effect(run_context(config), NAME, write)


__all__ = ["NAME", "REASON", "close_silently"]
