"""Node `update_ticket`: last node of every path that changed the ticket. M3.2: touch
`updated_at` with the injected clock (later tasks add SLA and summary fields)."""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig

from agent.deps import load_ticket, run_context
from agent.state import TicketState

NAME = "update_ticket"


async def update_ticket(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    ticket = await load_ticket(ctx.session, state)
    ticket.updated_at = ctx.deps.clock()
    await ctx.session.flush()
    return {"path": [NAME]}


__all__ = ["NAME", "update_ticket"]
