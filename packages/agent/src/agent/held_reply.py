# ruff: noqa: S608 - the interpolated text is a module constant, never input
"""What `agent.release_policy` needs to judge a held or released reply, read from the rows
(M7.B5, M7.B6): the same facts for the ticket page, the release and discard decisions of the API
and the worker's check before the send."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from agent.nodes.human_review import DEFAULT_REASON, EVENT_REVIEW_REQUESTED
from agent.nodes.send_gate import holding_reply_facts, verified_address
from agent.nodes.send_reply import count_replies
from agent.release_policy import RELEASABLE_TICKET_REASONS, HeldState
from agent.sop.context import from_ticket_buyer
from common.approvals.models import ReplyDraft
from common.tickets.models import Message, Ticket, TicketEvent
from common.tickets.service import STATUS_CHANGED
from common.tickets.status import TicketStatus

# The place of the message `m` among those of the same `received_at` (a fixed demo clock)
MESSAGE_SEQ = (
    "coalesce((SELECT max(e.id) FROM app.ticket_events e WHERE e.ticket_id = m.ticket_id"
    " AND ((e.type = 'message.received' AND e.payload ->> 'message_id' = m.id::text)"
    " OR (e.type = 'reply.sent' AND e.payload ->> 'message_id' = m.message_id))), 0)"
)
# A message the worker has not finished counts too: it may be the buyer's. So does the answered
# message itself: its run may still give a reason that needs a person.
_NEWER = text(
    "WITH m AS (SELECT m.id, m.received_at, m.direction, m.processed_at, m.sender_verified,"
    f" m.buyer_id, {MESSAGE_SEQ} AS seq FROM app.messages m WHERE m.ticket_id = :t)"
    " SELECT EXISTS (SELECT 1 FROM m a WHERE a.id = :m AND a.processed_at IS NULL)"
    " OR EXISTS (SELECT 1 FROM m n, m a WHERE a.id = :m AND n.id <> a.id"
    " AND n.direction = 'inbound' AND (n.received_at, n.seq) > (a.received_at, a.seq)"
    " AND (n.processed_at IS NULL OR (n.sender_verified AND n.buyer_id = :buyer)))"
)


@dataclass(frozen=True, slots=True)
class ReplyFacts:
    to_addr: str | None  # the only address a release may send to
    state: HeldState
    counted_at: datetime | None  # the time the rate count used; None without an address


def reply_recipient(ticket: Ticket, message: Message) -> str | None:
    """The verified address of `message`'s sender, a contact of the ticket's buyer, or None."""
    return verified_address(message.auth_results) if from_ticket_buyer(message, ticket) else None


async def reply_facts(
    session: AsyncSession,
    ticket: Ticket,
    message: Message,
    *,
    hold_reason: str,
    mail_status: str | None,
    wall_now: Callable[[], datetime],
) -> ReplyFacts:
    """Read now. A decision needs the ticket row and then the recipient locked by the caller."""
    to_addr = reply_recipient(ticket, message)
    recent, counted_at = 0, None
    if to_addr is not None:
        recent, counted_at = await count_replies(session, to_addr, wall_now)
    newer = await session.execute(
        _NEWER, {"t": ticket.id, "m": message.id, "buyer": ticket.buyer_id}
    )
    state = HeldState(
        ticket_status=ticket.status,
        ticket_reason=ticket.status_reason,
        assigned=ticket.assignee_id is not None,
        hold_reason=hold_reason,
        mail_status=mail_status,
        newer_message=bool(newer.scalar_one()),
        facts=holding_reply_facts(ticket, message, to_addr or "", recent),
        run_reason=await _run_reason(session, ticket.id, message.id),
    )
    return ReplyFacts(to_addr, state, counted_at)


async def other_needs_person(
    session: AsyncSession, ticket_id: UUID, message_id: UUID
) -> str | None:
    """Why another message of the ticket still needs a person, None when none does: the reason of
    the newest `ticket.review_requested` event of another message that has a reason which may not
    be released and was written after the ticket was last `resolved` or `closed`. A sent reply,
    the graph's own (`update_ticket`) or a released one (`worker.release`), ends no such ticket."""
    reason = func.coalesce(func.nullif(TicketEvent.payload["reason"].astext, ""), DEFAULT_REASON)
    last_end = (
        select(func.coalesce(func.max(TicketEvent.id), 0))
        .where(
            TicketEvent.ticket_id == ticket_id,
            TicketEvent.type == STATUS_CHANGED,
            TicketEvent.payload["to"].astext.in_(
                (TicketStatus.RESOLVED.value, TicketStatus.CLOSED.value)
            ),
        )
        .scalar_subquery()
    )
    stmt = (
        select(reason)
        .where(
            TicketEvent.ticket_id == ticket_id,
            TicketEvent.type == EVENT_REVIEW_REQUESTED,
            TicketEvent.payload["message_id"].astext != str(message_id),
            reason.not_in(RELEASABLE_TICKET_REASONS),
            TicketEvent.id > last_end,
        )
        .order_by(TicketEvent.id.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def _run_reason(session: AsyncSession, ticket_id: UUID, message_id: UUID) -> str | None:
    """The reason of the newest `ticket.review_requested` event of the message, None without an
    event. An event without a reason gives "", which is not releasable."""
    stmt = (
        select(func.coalesce(TicketEvent.payload["reason"].astext, ""))
        .where(
            TicketEvent.ticket_id == ticket_id,
            TicketEvent.type == EVENT_REVIEW_REQUESTED,
            TicketEvent.payload["message_id"].astext == str(message_id),
        )
        .order_by(TicketEvent.id.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def newest_draft_id(session: AsyncSession, ticket_id: UUID) -> UUID | None:
    """The order of `api.console.held.HELD_JOIN`."""
    stmt = (
        select(ReplyDraft.id)
        .where(ReplyDraft.ticket_id == ticket_id)
        .order_by(ReplyDraft.created_at.desc(), ReplyDraft.version.desc(), ReplyDraft.id.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


__all__ = [
    "MESSAGE_SEQ",
    "ReplyFacts",
    "newest_draft_id",
    "other_needs_person",
    "reply_facts",
    "reply_recipient",
]
