"""Node `update_ticket`: last node of every path that changed the ticket.

Triage (FR-SLA-01), only for a run that was classified, planned and has no review reason, and
only when the status machine allows `→ triaged` (a `new` or `reopened` ticket): status
`triaged`, `primary_intent`, `sla_due_at` = the message's receipt time + the first-response SLA
of its urgency in business hours, and a `ticket.triaged` event. A reply on a ticket that
already moved on keeps the ticket's status, intent and SLA: its classification lives on the
message row only.

`updated_at` is set to the run clock for every message a person wrote. Automatic mail
(FR-INT-04) never touches it: the 14-day reopen window of a resolved ticket counts from
`updated_at` and must not be extended by an out-of-office note.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.classification import Classification
from agent.deps import load_message, load_ticket, run_context
from agent.state import TicketState
from common.logging import get_logger
from common.tickets.events import append_event
from common.tickets.models import Ticket
from common.tickets.service import set_status
from common.tickets.status import TicketStatus, can_transition
from common.time import BusinessCalendar

NAME = "update_ticket"
ACTOR = "system"  # deterministic code
EVENT_TRIAGED = "ticket.triaged"
# FR-SLA-01: first-response SLA in business hours (spec A3) per urgency.
SLA_BUSINESS_HOURS: dict[str, int] = {"critical": 1, "high": 2, "normal": 8, "low": 24}

_log = get_logger(__name__)


async def _triage(session: AsyncSession, state: TicketState, ticket: Ticket) -> None:
    classification = Classification.model_validate(state.get("classification"))
    if not can_transition(TicketStatus(ticket.status), TicketStatus.TRIAGED):
        _log.info(
            "triage_status_kept",
            ticket_id=str(ticket.id),
            message_id=state["message_id"],
            status=ticket.status,
        )
        return
    message = await load_message(session, state)
    hours = SLA_BUSINESS_HOURS[classification.urgency]
    due = BusinessCalendar().add_business_hours(message.received_at, timedelta(hours=hours))
    await set_status(session, ticket, TicketStatus.TRIAGED, actor=ACTOR)
    ticket.primary_intent = classification.primary.intent.value
    ticket.sla_due_at = due
    await append_event(
        session,
        ticket_id=ticket.id,
        type=EVENT_TRIAGED,
        actor=ACTOR,
        payload={
            "message_id": str(message.id),
            "primary_intent": ticket.primary_intent,
            "urgency": classification.urgency,
            "sla_business_hours": hours,
            "sla_due_at": due.isoformat(),
            "subtasks": list(state.get("subtasks") or []),
        },
    )


async def update_ticket(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    ticket = await load_ticket(ctx.session, state)
    planned = state.get("subtasks")
    if planned and state.get("classification") and not state.get("review_reason"):
        await _triage(ctx.session, state, ticket)
    if not state.get("auto_reply"):
        ticket.updated_at = ctx.deps.clock()
    await ctx.session.flush()
    return {"path": [NAME]}


__all__ = ["EVENT_TRIAGED", "NAME", "SLA_BUSINESS_HOURS", "update_ticket"]
