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

M5.4c (m5b-plan §4.1 S12, §6.4): while ANOTHER message of the ticket has a pending request
(awaiting a decision, or approved and not closed), the status stays `awaiting_approval`: the
ticket gets the flag `review_requested` (once) and the event `ticket.review_requested`
{message_id, reason} instead. After a takeover (reason `taken_over`) the status the taker set
stays. An `escalated` ticket keeps its status whatever the reason (M5.5, m5b-plan §4.2 rule 3:
"The status stays").

The review record (M7 gate rounds 1 and 2): every run that ends here leaves its reason with its
message id, except in the branches above that keep out (`may_change_ticket` false, taken over,
escalated). The move into review names the message in `ticket.status_changed`; a ticket that is in
`human_review` already keeps its status and its reason and gets the event
`ticket.review_requested` {message_id, reason}, also for the same reason (no flag: the ticket is
in the queue already). `agent.held_reply` reads the records: a reply whose run needs a person is
not released under the ticket's older reason, and no sent reply ends a ticket on which another
message still needs a person.

M6.3: a run whose draft was held (`reply_hold`) gives the ticket the hold reason when its own
review reason names no human-needed condition (None, `needs_info`, `reply_required`):
`effective_reason`.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.approvals import other_pending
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
TAKEN_OVER = "taken_over"  # review reason after a takeover (M5.4c)
REVIEW_REQUESTED = "review_requested"  # ticket flag while another request is pending (S12)
EVENT_REVIEW_REQUESTED = "ticket.review_requested"


# M6.3: the run's own reasons that name no human-needed condition; a held draft's reason
# (`reply_hold`, from `send_gate` or `send_reply`) replaces them on the ticket.
REPLACEABLE_REASONS: frozenset[str | None] = frozenset({None, "needs_info", "reply_required"})


def effective_reason(state: TicketState) -> str:
    """The reason the ticket gets: the run's own, or (M6.3) the hold reason of a held draft when
    the run's own names no human-needed condition."""
    reason = state.get("review_reason")
    hold: object = (state.get("reply_hold") or {}).get("reason")
    if isinstance(hold, str) and hold and reason in REPLACEABLE_REASONS:
        return hold
    return reason or DEFAULT_REASON


def actor_for(reason: str) -> str:
    return "agent" if reason in MODEL_OUTPUT_REASONS else "system"


def needs_person(state: TicketState) -> bool:
    """This run went through `human_review`: it needs a person, for `effective_reason`. The routes
    of the graph decide that; nothing after this node decides it again."""
    return NAME in (state.get("path") or [])


_log = get_logger(__name__)


async def hand_to_human(session: AsyncSession, state: TicketState) -> None:
    """Set the ticket to `human_review` with the run's review reason (shared with human_triage);
    runs inside the node's effect transaction."""
    ticket = await load_ticket(session, state)
    reason = effective_reason(state)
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
    if reason == TAKEN_OVER or ticket.status == TicketStatus.ESCALATED.value:
        # m5b-plan §6.4: the taker owns the ticket; its status stays. M5.5 (§4.2 rule 3,
        # FR-ESC-02): an escalated ticket is the compliance case; the agent never moves it.
        _log.info(
            "human_review_status_kept",
            ticket_id=str(ticket.id),
            message_id=state["message_id"],
            status=ticket.status,
            reason=reason,
        )
        return
    if await other_pending(session, ticket.id, UUID(state["message_id"])):
        # m5b-plan §4.1 S12: another message's request is pending; the status stays
        # `awaiting_approval`, the review is asked for with a flag and an event instead.
        if REVIEW_REQUESTED not in ticket.flags:
            ticket.flags = [*ticket.flags, REVIEW_REQUESTED]
        await append_event(
            session,
            ticket_id=ticket.id,
            type=EVENT_REVIEW_REQUESTED,
            actor=actor_for(reason),
            payload={"message_id": state["message_id"], "reason": reason},
        )
        return
    if can_transition(TicketStatus(ticket.status), TicketStatus.HUMAN_REVIEW):
        await set_status(
            session,
            ticket,
            TicketStatus.HUMAN_REVIEW,
            reason=reason,
            actor=actor_for(reason),
            message_id=UUID(state["message_id"]),
        )
    else:  # already with a human (or closed): the status and its reason stay
        if ticket.status == TicketStatus.HUMAN_REVIEW.value:
            await append_event(
                session,
                ticket_id=ticket.id,
                type=EVENT_REVIEW_REQUESTED,
                actor=actor_for(reason),
                payload={"message_id": state["message_id"], "reason": reason},
            )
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


__all__ = [
    "EVENT_REVIEW_REQUESTED",
    "EVENT_UNVERIFIED_SENDER",
    "NAME",
    "REVIEW_REQUESTED",
    "TAKEN_OVER",
    "UNVERIFIED_SENDER",
    "actor_for",
    "effective_reason",
    "hand_to_human",
    "human_review",
    "needs_person",
]
