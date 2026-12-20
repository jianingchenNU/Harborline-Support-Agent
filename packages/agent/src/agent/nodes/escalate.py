"""Node `escalate` (m5b-plan §4.2, §6.3): the route of every escalation the graph finds.

M5.4c adds the node and its routes only (a public node name, plan §4.6): the gate's
`escalation_required` (any action outcome `escalate`, or the run flag `sanctions_hit`) and a fresh
`escalate` verdict at `revalidate` come here, then `update_ticket`. Until M5.5 binds the
escalation itself (status `escalated`, case file, watchers, notifications), the node hands the
ticket to a human with the reason `escalation_required`, exactly as M5a's `human_review` did for
that reason, in one recorded effect (seq 0: once per message). No tool is called and no reply is
sent.
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import record_effect, run_context
from agent.nodes.human_review import hand_to_human
from agent.state import TicketState

NAME = "escalate"
ESCALATION_REQUIRED = "escalation_required"


async def escalate(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    reason = state.get("review_reason") or ESCALATION_REQUIRED

    async def write(session: AsyncSession) -> dict[str, Any]:
        await hand_to_human(session, {**state, "review_reason": reason})  # type: ignore[typeddict-item]
        return {"path": [NAME], "review_reason": reason}

    return await record_effect(run_context(config), NAME, write)


__all__ = ["ESCALATION_REQUIRED", "NAME", "escalate"]
