"""State of the ticket graph (plan §4.2; full schema in contracts/agent-state.md).

M3.2 carries only what its nodes need. The state must stay serialisable (the checkpointer
arrives in M5.1): ids, flags and routes only; no bytes, no ORM objects, no sessions.
"""

from __future__ import annotations

import operator
from typing import Annotated, Required, TypedDict


class TicketState(TypedDict, total=False):
    ticket_id: Required[str]
    message_id: Required[str]
    language: str | None
    auto_reply: bool  # FR-INT-04 headers (set by guard_input)
    review_reason: str | None  # set by a node that needs a human; read by human_review
    path: Annotated[list[str], operator.add]  # node names in the order they ran


__all__ = ["TicketState"]
