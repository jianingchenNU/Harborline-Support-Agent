"""Node `guard_input`. M3.2: the FR-INT-04 loop guard on headers only (auto-replies, bulk mail).

The other input guards of plan §8 (injection, BEC, sanctions) arrive with their tasks.
`is_auto_reply` lives in `common.mailheaders` (the webhook uses it too) and is re-exported here.
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig

from agent.deps import load_message, run_context
from agent.state import TicketState
from common.mailheaders import NOISE_PRECEDENCE, is_auto_reply

NAME = "guard_input"


async def guard_input(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    async with ctx.session() as session:  # a short read; the node writes nothing
        message = await load_message(session, state)
        headers = message.headers
    return {"path": [NAME], "auto_reply": is_auto_reply(headers)}


__all__ = ["NAME", "NOISE_PRECEDENCE", "guard_input", "is_auto_reply"]
