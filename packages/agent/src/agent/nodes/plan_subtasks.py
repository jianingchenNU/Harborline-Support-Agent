"""Node `plan_subtasks` (FR-CLS-03): the accepted classification as ordered subtasks.

Routing is the static intent → SOP map (`policy.sops.intent_map`, data from spec §5) and the
pure function `agent.plan.plan_subtasks`. M3.4 only plans: the SOPs run from M5.
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig

from agent.classification import Classification
from agent.plan import plan_subtasks as order_subtasks
from agent.state import TicketState
from policy.sops.intent_map import load_intent_map

NAME = "plan_subtasks"


async def plan_subtasks(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    classification = Classification.model_validate(state.get("classification"))
    subtasks = order_subtasks(classification, load_intent_map())
    return {"path": [NAME], "subtasks": [s.model_dump(mode="json") for s in subtasks]}


__all__ = ["NAME", "plan_subtasks"]
