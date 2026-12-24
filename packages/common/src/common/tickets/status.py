"""Ticket status machine (contracts/rest-api.md "Ticket status machine").

`closed` is terminal. The 14-day rule for `resolved → reopened` is enforced by the intake code
(M3.1), not by this table.

The API closes a ticket from any status when the person who has taken it gives a reason (M7b.4).

`human_review → triaged` (owner ruling 2026-12-17) is in the table; `tickets.service.set_status`
takes it only when the ticket's current review reason is one of `REVIEW_EXIT_REASONS` (the
reason a model could not classify the first message is gone once a classification is accepted).
That the classified message comes from a verified contact of the ticket's buyer is the caller's
condition (`agent.nodes.update_ticket`).
"""

from __future__ import annotations

from enum import StrEnum

from common.errors import Conflict, ValidationError


class TicketStatus(StrEnum):
    NEW = "new"
    TRIAGED = "triaged"
    IN_PROGRESS = "in_progress"
    AWAITING_APPROVAL = "awaiting_approval"
    AWAITING_CUSTOMER = "awaiting_customer"
    RESOLVED = "resolved"
    CLOSED = "closed"
    ESCALATED = "escalated"
    HUMAN_REVIEW = "human_review"
    REOPENED = "reopened"


_S = TicketStatus

# Statuses owned by a human; reachable from every status except `closed`, always with a reason.
HUMAN_OWNED: frozenset[TicketStatus] = frozenset({_S.ESCALATED, _S.HUMAN_REVIEW})

# Review reasons that end with the first accepted classification (`human_review → triaged`).
REVIEW_EXIT_REASONS: frozenset[str] = frozenset(
    {"low_confidence", "classification_schema_error", "model_unavailable", "budget_exceeded"}
)

_HUMAN_EXITS = {_S.IN_PROGRESS, _S.AWAITING_CUSTOMER, _S.RESOLVED, _S.CLOSED}

_BASE: dict[TicketStatus, set[TicketStatus]] = {
    _S.NEW: {_S.TRIAGED, _S.CLOSED},
    _S.TRIAGED: {_S.IN_PROGRESS, _S.CLOSED},
    _S.IN_PROGRESS: {_S.AWAITING_APPROVAL, _S.AWAITING_CUSTOMER, _S.RESOLVED, _S.CLOSED},
    _S.AWAITING_APPROVAL: {_S.IN_PROGRESS},
    _S.AWAITING_CUSTOMER: {_S.RESOLVED, _S.IN_PROGRESS, _S.CLOSED},
    _S.RESOLVED: {_S.CLOSED, _S.REOPENED},
    _S.REOPENED: {_S.TRIAGED, _S.IN_PROGRESS, _S.CLOSED},
    _S.ESCALATED: set(_HUMAN_EXITS),
    _S.HUMAN_REVIEW: {*_HUMAN_EXITS, _S.TRIAGED},
    _S.CLOSED: set(),
}

ALLOWED: dict[TicketStatus, frozenset[TicketStatus]] = {
    s: frozenset(targets if s is _S.CLOSED else (targets | HUMAN_OWNED) - {s})
    for s, targets in _BASE.items()
}


def can_transition(current: TicketStatus, new: TicketStatus) -> bool:
    return new in ALLOWED[current]


def reason_required(current: TicketStatus, new: TicketStatus) -> bool:
    return new in HUMAN_OWNED or (current is _S.NEW and new is _S.CLOSED)


def review_exit_allowed(current: TicketStatus, current_reason: str | None) -> bool:
    """True when a ticket in `current` with `current_reason` may go to `triaged` from review."""
    return current is _S.HUMAN_REVIEW and current_reason in REVIEW_EXIT_REASONS


def validate_transition(current: TicketStatus, new: TicketStatus, reason: str | None) -> None:
    """Raise `Conflict` for an edge not in the table, `ValidationError` for a missing reason."""
    if not can_transition(current, new):
        raise Conflict(
            f"ticket status transition {current.value} → {new.value} is not allowed",
            details={"from": current.value, "to": new.value},
        )
    if reason_required(current, new) and (reason is None or not reason.strip()):
        raise ValidationError(
            f"ticket status transition {current.value} → {new.value} needs a reason",
            details={"from": current.value, "to": new.value},
        )


__all__ = [
    "ALLOWED",
    "HUMAN_OWNED",
    "REVIEW_EXIT_REASONS",
    "TicketStatus",
    "can_transition",
    "reason_required",
    "review_exit_allowed",
    "validate_transition",
]
