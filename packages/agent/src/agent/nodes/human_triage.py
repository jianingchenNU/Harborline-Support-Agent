"""Node `human_triage` (FR-CLS-02): the classifier was unsure or answered outside the schema.

There is no separate triage status: the ticket goes to `human_review` with the reason
`low_confidence` or `classification_schema_error`, exactly as node `human_review` does it.
Nothing follows: no subtask, no SOP, no tool call, no reply (owner item G).
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import record_effect, run_context
from agent.nodes.human_review import hand_to_human
from agent.state import TicketState

NAME = "human_triage"


async def human_triage(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    async def write(session: AsyncSession) -> dict[str, Any]:
        await hand_to_human(session, state)
        return {"path": [NAME]}

    return await record_effect(run_context(config), NAME, write)


__all__ = ["NAME", "human_triage"]
