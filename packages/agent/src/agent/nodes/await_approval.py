"""Node `await_approval` (m5b-plan §4.3; M5.4c): the run parks here until a decision.

No DB write and no recorded effect. Its only statement before `interrupt()` reads
`state["approval_id"]` (pure, LG1); the interrupt value and the resume value carry the approval
id only (ruling C: "the approval token is never in a checkpoint (resume value carries only the
approval id)"). On resume the value must name this run's request (else `RuntimeError`: fail
closed, nothing is written); one short read gives the API's decision: `approved` →
`approval_outcome` approved and `revalidate` in check mode; `rejected` → `human_review`
`approval_rejected`; `taken_over` → `human_review` `taken_over`. Any other status raises
`ApprovalNotDecided` (ids only: LangGraph stores a failed task's `repr(exc)`).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt

from agent.approvals import APPROVED, DECIDED, REJECTED, TAKEN_OVER, load_request
from agent.deps import run_context
from agent.state import TicketState

NAME = "await_approval"
CHECK = "check"
APPROVAL_REJECTED = "approval_rejected"
REVIEW_REASONS: dict[str, str] = {REJECTED: APPROVAL_REJECTED, TAKEN_OVER: TAKEN_OVER}


class ApprovalNotDecided(Exception):
    """The run was resumed for a request that has no decision (ids only)."""

    def __init__(self, approval_id: str) -> None:
        super().__init__(approval_id)
        self.approval_id = approval_id


async def await_approval(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    approval_id = state.get("approval_id")
    value = interrupt({"approval_id": approval_id})
    if not isinstance(approval_id, str) or value != approval_id:
        raise RuntimeError("the resume value does not name this run's approval request")
    ctx = run_context(config)
    async with ctx.session() as session:
        req = await load_request(session, UUID(approval_id))
        status = None if req is None else req.status
        await session.rollback()
    if status not in DECIDED:
        raise ApprovalNotDecided(approval_id)
    update: dict[str, Any] = {"path": [NAME], "approval_outcome": status}
    if status == APPROVED:
        update["revalidate_mode"] = CHECK
    else:
        update["review_reason"] = REVIEW_REASONS[str(status)]
    return update


__all__ = ["APPROVAL_REJECTED", "CHECK", "NAME", "ApprovalNotDecided", "await_approval"]
