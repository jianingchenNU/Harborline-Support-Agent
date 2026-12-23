"""Whether the agent may still act on a ticket (m5b-plan §4.2 rule 3, §3.3 check 7, §5 (f)).

One predicate for the worker's routing, `revalidate` and the API's decision check: a ticket is
not agent-actionable when it is `escalated`, taken over by a human (`assignee_id` set), or
carries a flag in `NOT_ACTIONABLE_FLAGS` (FR-ESC-01, FR-ESC-02). It lives in `packages/common`
so `apps/api` needs no import of `packages/agent` (N-R2-3).
"""

from __future__ import annotations

from collections.abc import Iterable

from common.tickets.status import TicketStatus

# M6.3: `human_requested` (the HUMAN latch, features/09 "Buyer asks for a human"): the buyer
# asked for a person, so later messages on the ticket get no reply from the agent.
NOT_ACTIONABLE_FLAGS: frozenset[str] = frozenset(
    {"sanctions_hit", "bec_suspected", "escalation_signal", "human_requested"}
)


def agent_actionable(status: str, assignee_id: str | None, flags: Iterable[str]) -> bool:
    """True when the agent may act on a ticket in this state."""
    if status == TicketStatus.ESCALATED.value or assignee_id is not None:
        return False
    return not (NOT_ACTIONABLE_FLAGS & set(flags))


__all__ = ["NOT_ACTIONABLE_FLAGS", "agent_actionable"]
