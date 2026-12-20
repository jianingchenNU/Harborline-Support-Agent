"""Tickets: status machine, ORM models, audit events (schema `app`)."""

from common.tickets.actionable import NOT_ACTIONABLE_FLAGS, agent_actionable
from common.tickets.events import append_event
from common.tickets.models import Attachment, Message, Ticket, TicketEvent
from common.tickets.service import set_status
from common.tickets.status import ALLOWED, TicketStatus, can_transition, validate_transition

__all__ = [
    "ALLOWED",
    "NOT_ACTIONABLE_FLAGS",
    "Attachment",
    "Message",
    "Ticket",
    "TicketEvent",
    "TicketStatus",
    "agent_actionable",
    "append_event",
    "can_transition",
    "set_status",
    "validate_transition",
]
