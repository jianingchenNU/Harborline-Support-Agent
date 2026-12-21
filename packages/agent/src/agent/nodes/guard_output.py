"""Node `guard_output` (graph 1.3, M6.1): the output guard's place in the graph.

Every draft passes here before `request_approval` or `send_gate`; nothing skips it (graph
contract). In M6.1 it adds no check of its own: the drafter's code checks (citations only of the
context, one repair) ran in `draft_reply`, and an unverified sender's draft is held by
`send_gate` whatever its text. The grounding, commitment, cross-buyer, internal-data, tone and
language checks are M6.2b (plan §8 "Output"); they will set a review reason here.
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig

from agent.deps import record_update, run_context
from agent.drafting.version import draft_seq
from agent.state import TicketState

NAME = "guard_output"


async def guard_output(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    return await record_update(run_context(config), NAME, {"path": [NAME]}, seq=draft_seq(state))


__all__ = ["NAME", "guard_output"]
