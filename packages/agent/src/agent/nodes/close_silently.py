"""Node `close_silently`: noise and automatic mail get no reply (FR-INT-04).

A ticket is closed with reason `auto_reply_or_noise` only when THIS message created it and it is
still `new`. An automatic mail threaded onto an existing ticket changes nothing on it, whatever
its status, also when it is still `new` because the creating message has not been processed
yet: anyone can send an out-of-office note onto a thread, and the order of the queue must not
decide whether a case is closed. Nothing is sent either way.

Owner note (M5.1, ruling 2026-12-17 at the M3 merge): "a threaded automatic mail gets its own
event `message.auto_ignored` on the ticket." Such a mail writes one `message.auto_ignored`
event (actor `system`; payload `message_id` and `reason`, the FR-INT-04 header that made it
automatic, `common.mailheaders.auto_reply_reason`) and changes nothing else on the ticket (no
status, no `updated_at`). It replaces the log line of M3. An automatic mail on a ticket closed
between webhook and worker is ignored here too; it is not moved to a new ticket (M5.1c,
`agent.runs.move`).
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import load_message, load_ticket, message_created_ticket, record_effect, run_context
from agent.state import TicketState
from common.mailheaders import auto_reply_reason
from common.tickets.events import append_event
from common.tickets.service import set_status
from common.tickets.status import TicketStatus

NAME = "close_silently"
ACTOR = "system"  # decided by headers, not by a model (owner ruling 1, 2026-12-17)
REASON = "auto_reply_or_noise"
EVENT_AUTO_IGNORED = "message.auto_ignored"


async def _write(session: AsyncSession, state: TicketState) -> dict[str, Any]:
    ticket = await load_ticket(session, state)
    message = await load_message(session, state)
    if ticket.status == TicketStatus.NEW.value and await message_created_ticket(
        session, ticket, message
    ):
        await set_status(session, ticket, TicketStatus.CLOSED, reason=REASON, actor=ACTOR)
    else:
        await append_event(
            session,
            ticket_id=ticket.id,
            type=EVENT_AUTO_IGNORED,
            actor=ACTOR,
            payload={
                "message_id": state["message_id"],
                # the graph routes here only for automatic mail (guard_input)
                "reason": auto_reply_reason(message.headers) or REASON,
            },
        )
    return {"path": [NAME]}


async def close_silently(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    async def write(session: AsyncSession) -> dict[str, Any]:
        return await _write(session, state)

    return await record_effect(run_context(config), NAME, write)


__all__ = ["EVENT_AUTO_IGNORED", "NAME", "REASON", "close_silently"]
