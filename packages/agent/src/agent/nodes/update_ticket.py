"""Node `update_ticket`: last node of every path that changed the ticket.

Only a run whose classification was accepted (classified, planned, no review reason) changes
the ticket's intent, priority or SLA (FR-SLA-01; owner rulings 3 and 4 of 2026-12-17):

- priority = `raise_priority(current, PRIORITY_BY_URGENCY[urgency])`: the model proposes an
  urgency, code sets the priority, and it only ever goes up;
- candidate = the message's receipt time + the FR-SLA-01 business hours of the priority AFTER
  this message;
- first triage (no primary intent yet, and the status machine allows `→ triaged`: a `new` or
  `reopened` ticket): status `triaged`, `primary_intent`, `sla_due_at` = candidate, event
  `ticket.triaged` (carries priority and urgency; emitted once per ticket);
- a ticket that was resolved and reopened by this message (status `reopened` when the run gets
  here; intake set it) and already has an intent: back to `triaged`, the old due time is stale,
  `sla_due_at` = candidate (may be later), event `ticket.sla_restarted`; the intent stays;
- any other open ticket: status and intent stay, `sla_due_at` = min(current, candidate) (the
  candidate when there is none): earlier, never later;
- event `ticket.priority_raised` whenever the priority changes outside the first triage
  (`ticket.triaged` carries the first priority; an open ticket that was never triaged and has
  no priority yet gets the event with `from` null).

These events and the `→ triaged` change follow from model output: actor "agent" (ruling 1).

`updated_at` is set to the run clock for every message a person wrote. Automatic mail
(FR-INT-04) never touches it: the 14-day reopen window of a resolved ticket counts from
`updated_at` and must not be extended by an out-of-office note.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.classification import Classification
from agent.deps import load_message, load_ticket, run_context
from agent.state import TicketState
from common.logging import get_logger
from common.tickets.events import append_event
from common.tickets.models import Ticket
from common.tickets.priority import PRIORITY_BY_URGENCY, raise_priority
from common.tickets.service import set_status
from common.tickets.status import TicketStatus, can_transition
from common.time import BusinessCalendar

NAME = "update_ticket"
ACTOR = "agent"  # only runs with an accepted classification get here (owner ruling 1)
EVENT_TRIAGED = "ticket.triaged"
EVENT_PRIORITY_RAISED = "ticket.priority_raised"
EVENT_SLA_RESTARTED = "ticket.sla_restarted"
# FR-SLA-01: first-response SLA in business hours (spec A3) per priority.
SLA_BUSINESS_HOURS: dict[str, int] = {"critical": 1, "high": 2, "normal": 8, "low": 24}
_NOT_OPEN = frozenset({TicketStatus.RESOLVED, TicketStatus.CLOSED})

_log = get_logger(__name__)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


async def _apply_classification(session: AsyncSession, state: TicketState, ticket: Ticket) -> None:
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
    candidate = BusinessCalendar().add_business_hours(message.received_at, timedelta(hours=hours))

    to_triaged = can_transition(status, TicketStatus.TRIAGED)
    first_triage = to_triaged and ticket.primary_intent is None
    restarted = status is TicketStatus.REOPENED and not first_triage
    due = candidate
    if old_due is not None and not first_triage and not restarted:
        due = min(old_due, candidate)  # an open ticket: earlier, never later

    ticket.priority = priority
    ticket.sla_due_at = due
    if to_triaged:
        await set_status(session, ticket, TicketStatus.TRIAGED, actor=ACTOR)
    message_id = str(message.id)
    if first_triage:
        ticket.primary_intent = classification.primary.intent.value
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
    if priority != old_priority:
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


async def update_ticket(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    ticket = await load_ticket(ctx.session, state)
    planned = state.get("subtasks")
    if planned and state.get("classification") and not state.get("review_reason"):
        await _apply_classification(ctx.session, state, ticket)
    if not state.get("auto_reply"):
        ticket.updated_at = ctx.deps.clock()
    await ctx.session.flush()
    return {"path": [NAME]}


__all__ = [
    "EVENT_PRIORITY_RAISED",
    "EVENT_SLA_RESTARTED",
    "EVENT_TRIAGED",
    "NAME",
    "SLA_BUSINESS_HOURS",
    "update_ticket",
]
