"""Node `human_review`: hand the ticket to a person, always with a reason (constitution VIII).

A run whose message may not change the ticket (`may_change_ticket` false: a threaded message not
from a verified contact of the ticket's buyer, owner rulings 2 and 3 of 2026-12-17) still ends
here, but the ticket's status stays; the ticket flags and events written by identify_sender are
what the human sees.

Review reason `unverified_sender` (M5.2; owner ruling 2026-12-19: "unverified sender gets its
own reason and flag"): for a message that may change the ticket (the creating message of a
ticket without a buyer) the ticket also gets the flag `unverified_sender` (once) and one event
`ticket.unverified_sender` {message_id} (actor `system`), in this node's one effect. A threaded
message that may not change the ticket already carries `unverified_reply` and its event from
`identify_sender`: no second flag for the same message.
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import load_ticket, record_effect, run_context
from agent.state import TicketState
from common.logging import get_logger
from common.tickets.events import append_event
from common.tickets.service import set_status
from common.tickets.status import TicketStatus, can_transition

NAME = "human_review"
DEFAULT_REASON = "unspecified"
# Owner ruling 1 (2026-12-17): actor "agent" only when model output caused the review (an unsure
# or malformed classification); every other reason comes from deterministic code or an outage.
MODEL_OUTPUT_REASONS = frozenset({"low_confidence", "classification_schema_error"})
UNVERIFIED_SENDER = "unverified_sender"  # review reason and ticket flag (M5.2)
EVENT_UNVERIFIED_SENDER = "ticket.unverified_sender"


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
    if reason == UNVERIFIED_SENDER:
        if UNVERIFIED_SENDER not in ticket.flags:
            ticket.flags = [*ticket.flags, UNVERIFIED_SENDER]
        await append_event(
            session,
            ticket_id=ticket.id,
            type=EVENT_UNVERIFIED_SENDER,
            actor=actor_for(reason),
            payload={"message_id": state["message_id"]},
        )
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


__all__ = ["EVENT_UNVERIFIED_SENDER", "NAME", "UNVERIFIED_SENDER", "hand_to_human", "human_review"]
