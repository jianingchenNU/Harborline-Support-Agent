"""Node `update_ticket`: last node of every path that changed the ticket.

Only a run whose classification was accepted (classified, planned, and no review reason or
only one that arose after the classification, from the SOP or the risk gate:
`applies_classification`; orchestrator ruling of 2026-12-19, M5.2) AND whose
message may change the ticket (`may_change_ticket`: a message from a verified contact of the
ticket's buyer, or the creating message while the ticket has no buyer; owner ruling 2 of
2026-12-17, second set) changes the
ticket's intent, priority or SLA (FR-SLA-01; owner rulings 3 and 4 of 2026-12-17):

- priority = `raise_priority(current, PRIORITY_BY_URGENCY[urgency])`: the model proposes an
  urgency, code sets the priority, and it only ever goes up;
- candidate = the message's receipt time + the FR-SLA-01 business hours of the priority AFTER
  this message;
- first triage = the ticket has no primary intent yet (no accepted classification so far),
  whatever its status (owner ruling of 2026-12-17 on a never-triaged ticket): `primary_intent`,
  priority and `sla_due_at` = candidate (an earlier due time that an escalation set stays, M10.4)
  are set together, no `ticket.priority_raised`, no
  `ticket.sla_restarted`. An existing intent is never overwritten;
- status: `→ triaged` from `new` or `reopened`, and at the first triage from `human_review`
  when the review reason is `low_confidence`, `classification_schema_error` or
  `model_unavailable` AND the message is from a verified contact of the ticket's buyer (the
  reason is gone; owner rulings 2 and 3, second set; an unverified creating message never
  takes this exit, it sets the fields and the status stays). When this same run needs a person
  itself (it went through `human_review`: a held draft, a handoff), the ticket then goes
  `triaged → human_review` with the run's own reason (M7 gate round 1), and is not resolved,
  also when the run sent its reply. A ticket in
  `human_review` for any other reason, a ticket in `human_review` that already has an intent,
  and an `escalated` ticket keep their status: a human owns it;
- event `ticket.triaged` (carries priority and urgency): at most one per ticket, emitted at the
  first triage when the status becomes `triaged`; a first triage that leaves the status alone
  sets the fields without it;
- a ticket that was resolved and reopened by this message (status `reopened` when the run gets
  here; identify_sender set it) and already has an intent: back to `triaged`, the old due time
  is stale,
  `sla_due_at` = candidate (may be later), event `ticket.sla_restarted`; the intent stays;
- any other open ticket: status and intent stay, `sla_due_at` = min(current, candidate) (the
  candidate when there is none): earlier, never later;
- event `ticket.priority_raised` whenever the priority changes outside the first triage: only
  a raise from an existing priority, `from` is never null (`ticket.triaged` carries the first
  priority).

After a sent reply the ticket is `resolved`, or `awaiting_customer` after a clarifying question
(M6.3). When another message of the ticket still needs a person (the rule and its table:
`agent.held_reply.other_open_need`) it goes to `human_review` with that message's reason instead.

These events and the `→ triaged` change follow from model output: actor "agent" (ruling 1). The
move back to `human_review` has the actor of its reason, as in `human_review`.

`updated_at` is set to the run clock for every message that may change the ticket. Automatic
mail (FR-INT-04) and a message not from the ticket's buyer never touch it: the 14-day reopen
window of a resolved ticket counts from `updated_at` and must not be extended by an
out-of-office note or by an outsider.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.approvals import other_pending
from agent.classification import Classification
from agent.deps import load_message, load_ticket, record_effect, run_context
from agent.held_reply import other_open_need
from agent.nodes.human_review import actor_for, effective_reason, needs_person
from agent.state import TicketState
from common.logging import get_logger
from common.tickets.actionable import agent_actionable
from common.tickets.events import append_event
from common.tickets.models import Ticket
from common.tickets.priority import PRIORITY_BY_URGENCY, raise_priority
from common.tickets.service import set_status
from common.tickets.status import TicketStatus, review_exit_allowed
from common.time import BusinessCalendar

NAME = "update_ticket"
ACTOR = "agent"  # only runs with an accepted classification get here (owner ruling 1)
EVENT_TRIAGED = "ticket.triaged"
EVENT_PRIORITY_RAISED = "ticket.priority_raised"
EVENT_SLA_RESTARTED = "ticket.sla_restarted"
# FR-SLA-01: first-response SLA in business hours (spec A3) per priority.
SLA_BUSINESS_HOURS: dict[str, int] = {"critical": 1, "high": 2, "normal": 8, "low": 24}
_NOT_OPEN = frozenset({TicketStatus.RESOLVED, TicketStatus.CLOSED})
# The only statuses the graph moves to `triaged`; a human-owned status is left to the human.
_TRIAGE_FROM = frozenset({TicketStatus.NEW, TicketStatus.REOPENED})

# Review reasons that arise AFTER an accepted classification (the SOP subgraph and the risk
# gate, M5.2): the classification still applies (orchestrator ruling of 2026-12-19, M5.2 part
# 1: a human must see the ticket prioritised and on its SLA clock). Any other reason (a failed
# or unreliable classification, a sender issue, an incompatible graph version, or one not
# listed here) applies nothing: fail closed.
SOP_REVIEW_REASONS: frozenset[str] = frozenset(
    {
        "step_budget_exceeded",
        "erp_unavailable",
        "needs_info",
        "action_proposed",
        "escalation_required",
        "action_blocked",
        # M5.2 part 2a: SOP-NOI-01 for a verified buyer, an address change, an unverified
        # sender whose SOP needs account data (owner notes of M5.2, ruling 2026-12-19)
        "buyer_message_needs_reply",
        "unsupported_change",
        "unverified_sender",
        # gate fix 1 (F5): a proposal the tool's input schema refuses
        "invalid_proposal",
        # M5.4c (m5b-plan §4.2): the approval path's reasons arise after the classification
        "agent_not_actionable",
        "approval_pending",
        "approval_rejected",
        "taken_over",
        "reply_required",
        "execution_refused",
        "execution_unconfirmed",
        "approval_rounds_exceeded",
        # M6.1: the drafter's reasons and the document recipient check arise after it too
        "unverified_recipient",
        "no_grounding",
        "kb_unavailable",
        "draft_failed",
        # M6.3: the send gate's holds and the send's own outcomes arise after it too
        "escalated",
        "human_requested",
        "injection_suspected",
        "reply_rate_limited",
        "decline_review",
        "autonomy_review",
        "send_failed",
        "reply_uncertain",
        # M6.5a: a draft's handoff to a person arises after it too
        "conflicting_records",
        "missing_data",
        "needs_specialist",
        # M8.1: no money left after the classification. The ticket keeps its intent, so a later
        # mail does not take it out of review with the first one unanswered.
        "budget_exceeded",
    }
)

_log = get_logger(__name__)


def applies_classification(reason: str | None) -> bool:
    """Whether a planned run with this review reason applies its classification to the ticket.

    `erp_unavailable` also names an outage of the contact lookup, and `budget_exceeded` a refused
    classification: such a run was never classified, so it has no planned subtasks."""
    return reason is None or reason in SOP_REVIEW_REASONS


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


async def apply_classification(
    session: AsyncSession, state: TicketState, ticket: Ticket, calendar: BusinessCalendar
) -> None:
    classification = Classification.model_validate(state.get("classification"))
    status = TicketStatus(ticket.status)
    if status in _NOT_OPEN:  # intake never threads a buyer message onto such a ticket
        _log.info(
            "classification_not_applied",
            ticket_id=str(ticket.id),
            message_id=state["message_id"],
            status=ticket.status,
        )
        return
    message = await load_message(session, state)
    old_priority, old_due = ticket.priority, ticket.sla_due_at
    priority = raise_priority(old_priority, PRIORITY_BY_URGENCY[classification.urgency])
    hours = SLA_BUSINESS_HOURS[priority]
    candidate = calendar.add_business_hours(message.received_at, timedelta(hours=hours))

    first_triage = ticket.primary_intent is None  # no accepted classification so far
    # The review reason of a never-triaged ticket is gone with this classification (ruling 3).
    # Only a verified contact of the ticket's buyer takes that exit; the creating-message
    # exemption (`may_change_ticket`) is not enough (ruling 2, gate round 3).
    from_ticket_buyer = (
        message.sender_verified is True
        and message.buyer_id is not None
        and message.buyer_id == ticket.buyer_id
    )
    review_exit = (
        first_triage and from_ticket_buyer and review_exit_allowed(status, ticket.status_reason)
    )
    to_triaged = status in _TRIAGE_FROM or review_exit
    restarted = status is TicketStatus.REOPENED and not first_triage
    due = candidate
    if old_due is not None and status is not TicketStatus.REOPENED:
        due = min(old_due, candidate)  # an open ticket: earlier, never later

    ticket.priority = priority
    ticket.sla_due_at = due
    if to_triaged:
        await set_status(session, ticket, TicketStatus.TRIAGED, actor=ACTOR)
    message_id = str(message.id)
    if first_triage:
        ticket.primary_intent = classification.primary.intent.value
        if not to_triaged:  # a human keeps the ticket: the fields are set, nothing is announced
            return
        await append_event(
            session,
            ticket_id=ticket.id,
            type=EVENT_TRIAGED,
            actor=ACTOR,
            payload={
                "message_id": message_id,
                "primary_intent": ticket.primary_intent,
                "urgency": classification.urgency,
                "priority": priority,
                "sla_business_hours": hours,
                "sla_due_at": due.isoformat(),
                "subtasks": list(state.get("subtasks") or []),
            },
        )
        return
    if priority != old_priority and old_priority is not None:
        await append_event(
            session,
            ticket_id=ticket.id,
            type=EVENT_PRIORITY_RAISED,
            actor=ACTOR,
            payload={
                "from": old_priority,
                "to": priority,
                "message_id": message_id,
                "sla_due_at_from": _iso(old_due),
                "sla_due_at_to": _iso(due),
            },
        )
    if restarted:
        await append_event(
            session,
            ticket_id=ticket.id,
            type=EVENT_SLA_RESTARTED,
            actor=ACTOR,
            payload={
                "message_id": message_id,
                "sla_due_at_from": _iso(old_due),
                "sla_due_at_to": _iso(due),
                "priority": priority,
            },
        )


# M6.1 (m6-plan "on `needs_info`, as a clarifying question, with status `awaiting_customer`"),
# M6.3 (the question is SENT): the statuses a sent clarifying question moves to
# `awaiting_customer` from (through `in_progress` where the status machine needs it).
# `awaiting_approval` as in `_RESOLVE_FROM`: the reply after an approved action may still ask for
# what another question of the mail lacks. A human-owned, escalated or closed ticket keeps its
# status.
_AWAIT_FROM = frozenset(
    {
        TicketStatus.TRIAGED,
        TicketStatus.REOPENED,
        TicketStatus.IN_PROGRESS,
        TicketStatus.AWAITING_APPROVAL,
    }
)
# M6.3: the statuses a sent reply or decline resolves the ticket from (through `in_progress`
# where needed). `awaiting_approval` only when no other message of the ticket has a pending
# request; a human-owned, escalated, taken-over or not-actionable ticket never auto-resolves.
_RESOLVE_FROM = frozenset(
    {
        TicketStatus.TRIAGED,
        TicketStatus.REOPENED,
        TicketStatus.IN_PROGRESS,
        TicketStatus.AWAITING_CUSTOMER,
        TicketStatus.AWAITING_APPROVAL,
    }
)
_VIA_IN_PROGRESS = frozenset(
    {TicketStatus.TRIAGED, TicketStatus.REOPENED, TicketStatus.AWAITING_APPROVAL}
)
NEEDS_INFO = "needs_info"
CLARIFYING_QUESTION = "clarifying_question"
ACTOR_SYSTEM = "system"


def asks_customer(state: TicketState) -> bool:
    """A run whose sent reply is a clarifying question (M6.3: only a SENT question waits for
    the customer; a held one is with a human)."""
    draft = state.get("draft") or {}
    return draft.get("kind") == CLARIFYING_QUESTION and state.get("reply_sent") is not None


def resolves(state: TicketState) -> bool:
    """A run whose sent reply is a reply or a decline (M6.3)."""
    draft = state.get("draft") or {}
    return draft.get("kind") != CLARIFYING_QUESTION and state.get("reply_sent") is not None


async def _kept_for_other(session: AsyncSession, state: TicketState, ticket: Ticket) -> bool:
    """Instead of ending the ticket after a sent reply: `human_review` with the reason of another
    message that still needs a person. False when there is none."""
    need = await other_open_need(session, ticket, UUID(state["message_id"]), person_released=False)
    if need is None:
        return False
    await set_status(
        session,
        ticket,
        TicketStatus.HUMAN_REVIEW,
        reason=need.reason,
        actor=actor_for(need.reason),
        message_id=need.message_id,
    )
    return True


async def resolve(session: AsyncSession, state: TicketState, ticket: Ticket) -> None:
    status = TicketStatus(ticket.status)
    if status not in _RESOLVE_FROM or not agent_actionable(
        ticket.status, ticket.assignee_id, ticket.flags or []
    ):
        return
    if status is TicketStatus.AWAITING_APPROVAL and await other_pending(
        session, ticket.id, UUID(state["message_id"])
    ):
        return
    if await _kept_for_other(session, state, ticket):
        return
    if status in _VIA_IN_PROGRESS:
        await set_status(session, ticket, TicketStatus.IN_PROGRESS, actor=ACTOR_SYSTEM)
    await set_status(session, ticket, TicketStatus.RESOLVED, actor=ACTOR_SYSTEM)


async def await_customer(session: AsyncSession, state: TicketState, ticket: Ticket) -> None:
    status = TicketStatus(ticket.status)
    if status not in _AWAIT_FROM:
        return
    if status is TicketStatus.AWAITING_APPROVAL and await other_pending(
        session, ticket.id, UUID(state["message_id"])
    ):
        return
    if await _kept_for_other(session, state, ticket):
        return
    if status is not TicketStatus.IN_PROGRESS:
        await set_status(session, ticket, TicketStatus.IN_PROGRESS, actor=ACTOR_SYSTEM)
    await set_status(
        session, ticket, TicketStatus.AWAITING_CUSTOMER, reason=NEEDS_INFO, actor=ACTOR_SYSTEM
    )


async def update_ticket(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)

    async def write(session: AsyncSession) -> dict[str, Any]:
        ticket = await load_ticket(session, state)
        planned = state.get("subtasks")
        may_change = state.get("may_change_ticket") is not False
        accepted = (
            planned
            and state.get("classification")
            and applies_classification(state.get("review_reason"))
        )
        # `request_approval` applies it before the run parks (M5.4c): never twice
        if may_change and accepted and not state.get("classification_applied"):
            before = ticket.status
            await apply_classification(session, state, ticket, ctx.deps.calendar)
            if (
                before == TicketStatus.HUMAN_REVIEW.value
                and ticket.status == TicketStatus.TRIAGED.value
                and needs_person(state)
            ):  # the review exit ended the old reason; this run has its own
                reason = effective_reason(state)
                await set_status(
                    session,
                    ticket,
                    TicketStatus.HUMAN_REVIEW,
                    reason=reason,
                    actor=actor_for(reason),
                    message_id=UUID(state["message_id"]),
                )
        if may_change and asks_customer(state):
            await await_customer(session, state, ticket)
        elif may_change and resolves(state):
            await resolve(session, state, ticket)
        if may_change and not state.get("auto_reply"):
            ticket.updated_at = ctx.deps.clock()
        return {"path": [NAME]}

    return await record_effect(ctx, NAME, write)


__all__ = [
    "EVENT_PRIORITY_RAISED",
    "EVENT_SLA_RESTARTED",
    "EVENT_TRIAGED",
    "NAME",
    "SLA_BUSINESS_HOURS",
    "SOP_REVIEW_REASONS",
    "applies_classification",
    "apply_classification",
    "update_ticket",
]
