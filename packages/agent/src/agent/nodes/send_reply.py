"""Node `send_reply` (graph 1.3, M6.1): the only way a reply leaves (from `send_gate`).

Never taken in M6.1: `send_gate` holds every draft. M6.3 writes the outbound row of kind
'reply' (with its `draft_id`) here. Until then the node sends nothing and writes nothing.
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig

from agent.deps import record_update, run_context
from agent.drafting.version import draft_seq
from agent.state import TicketState
from common.logging import get_logger

NAME = "send_reply"

_log = get_logger(__name__)


async def send_reply(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    _log.error("send_reply_not_enabled", ticket_id=state["ticket_id"])  # M6.3
    return await record_update(run_context(config), NAME, {"path": [NAME]}, seq=draft_seq(state))


__all__ = ["NAME", "send_reply"]
