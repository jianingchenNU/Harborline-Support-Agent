"""Node `human_review`: hand the ticket to a person, always with a reason (constitution VIII).

A run whose message may not change the ticket (`may_change_ticket` false: a threaded message not
from a verified contact of the ticket's buyer, owner rulings 2 and 3 of 2026-12-17) still ends
here, but the ticket's status stays; the ticket flags and events written by identify_sender are
what the human sees.
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import load_ticket, record_effect, run_context
from agent.state import TicketState
from common.logging import get_logger
from common.tickets.service import set_status
from common.tickets.status import TicketStatus, can_transition

NAME = "human_review"
DEFAULT_REASON = "unspecified"
# Owner ruling 1 (2026-12-17): actor "agent" only when model output caused the review (an unsure
# or malformed classification); every other reason comes from deterministic code or an outage.
MODEL_OUTPUT_REASONS = frozenset({"low_confidence", "classification_schema_error"})


def actor_for(reason: str) -> str:
    return "agent" if reason in MODEL_OUTPUT_REASONS else "system"


_log = get_logger(__name__)


async def hand_to_human(session: AsyncSession, state: TicketState) -> None:
    """Set the ticket to `human_review` with the run's review reason (shared with human_triage);
    runs inside the node's effect transaction."""
    ticket = await load_ticket(session, state)
    reason = state.get("review_reason") or DEFAULT_REASON
    if state.get("may_change_ticket") is False:
        _log.info(
            "human_review_status_kept",
            ticket_id=str(ticket.id),
            message_id=state["message_id"],
            status=ticket.status,
            reason=reason,
            not_from_ticket_buyer=True,
        )
        return
    if can_transition(TicketStatus(ticket.status), TicketStatus.HUMAN_REVIEW):
        await set_status(
            session, ticket, TicketStatus.HUMAN_REVIEW, reason=reason, actor=actor_for(reason)
        )
    else:  # already with a human (or closed): the status stays, the reason is in the log
        _log.info(
            "human_review_status_kept",
            ticket_id=str(ticket.id),
            message_id=state["message_id"],
            status=ticket.status,
            reason=reason,
        )


async def human_review(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    async def write(session: AsyncSession) -> dict[str, Any]:
        await hand_to_human(session, state)
        return {"path": [NAME]}

    return await record_effect(run_context(config), NAME, write)


__all__ = ["NAME", "hand_to_human", "human_review"]
