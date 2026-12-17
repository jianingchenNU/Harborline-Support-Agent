"""State of the ticket graph (plan §4.2; full schema in contracts/agent-state.md).

M3.4 carries only what its nodes need. The state must stay serialisable (the checkpointer
arrives in M5.1): ids, flags and routes only; no bytes, no ORM objects, no sessions.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, Required, TypedDict


class TicketState(TypedDict, total=False):
    ticket_id: Required[str]
    message_id: Required[str]
    language: str | None
    auto_reply: bool  # FR-INT-04 headers (set by guard_input)
    # `guards.sender.SenderIdentity` (as a plain dict) of the message processed in THIS run; set
    # by identify_sender, never read from an earlier message or from the ticket (owner item A).
    sender: dict[str, Any] | None
    # The validated `agent.classification.Classification` of THIS message as JSON (set by
    # classify; absent when the model failed or answered outside the schema twice). It holds
    # nothing about the sender (owner item A).
    classification: dict[str, Any] | None
    # `agent.plan.Subtask` records in risk-descending order (set by plan_subtasks).
    subtasks: list[dict[str, Any]]
    flags: Annotated[list[str], operator.add]  # per-run flags (not `tickets.flags`)
    review_reason: str | None  # set by a node that needs a human; read by human_review
    path: Annotated[list[str], operator.add]  # node names in the order they ran


__all__ = ["TicketState"]
