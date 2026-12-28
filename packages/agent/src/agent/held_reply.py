# ruff: noqa: S608 - the interpolated text is written in this repository, never input
"""What `agent.release_policy` needs to judge a held or released reply, read from the rows
(M7.B5, M7.B6): the same facts for the ticket page, the release and discard decisions of the API
and the worker's check before the send. And `other_open_need`, the one rule that keeps a ticket
in review after a reply was sent (M7 gate round 2)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from agent.nodes.human_review import DEFAULT_REASON, EVENT_REVIEW_REQUESTED
from agent.nodes.send_gate import EVENT_HELD, holding_reply_facts, verified_address
from agent.nodes.send_reply import count_replies
from agent.release_policy import RELEASABLE, HeldState
from agent.reply_send import (
    EVENT_FAILED,
    EVENT_SENT,
    EVENT_UNCERTAIN,
    KIND,
    REPLY_UNCERTAIN,
    SEND_FAILED,
    SENDING,
)
from agent.sop.context import from_ticket_buyer
from common.approvals.models import ReplyDraft
from common.db import session_now
from common.tickets.models import Message, Ticket, TicketEvent
from common.tickets.service import STATUS_CHANGED
from common.tickets.status import TicketStatus

EVENT_RELEASED = "reply.released"  # written by the API with the decision (`api.replies`)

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


def held_draft(of: str) -> str:
    """SQL: the newest of the drafts `of` (a condition on `app.reply_drafts`) when it is held and
    nobody has decided it since: `draft_id`, `message_id`, `reason`, `at` of the hold.

    An approver's text keeps the status `approved` when it is held, so the `draft.held` event says
    that it is; a decision older than the last hold does not count (the worker held the reply
    again)."""
    return f"""
   SELECT d.id AS draft_id, d.message_id, h.reason, h.at
   FROM (SELECT id, ticket_id, message_id, status FROM app.reply_drafts WHERE {of}
         ORDER BY created_at DESC, version DESC, id DESC LIMIT 1) d
   JOIN LATERAL (SELECT e.at, coalesce(e.payload ->> 'reason', '') AS reason
         FROM app.ticket_events e WHERE e.ticket_id = d.ticket_id AND e.type = 'draft.held'
         AND e.payload ->> 'draft_id' = d.id::text ORDER BY e.id DESC LIMIT 1) h ON true
   WHERE d.status IN ('held', 'approved') AND NOT EXISTS (
         SELECT 1 FROM app.reply_decisions r WHERE r.draft_id = d.id AND r.at > h.at)"""


# `other_open_need`, which says what it means
_OPEN_NEED = text(
    f"""
 WITH ended AS (
   SELECT coalesce(max(e.id), 0) AS id FROM app.ticket_events e WHERE e.ticket_id = :t
   AND e.type = '{STATUS_CHANGED}' AND e.payload ->> 'to' IN ('resolved', 'closed')
 ), record AS (
   SELECT e.id, e.payload ->> 'message_id' AS message_id,
          coalesce(nullif(e.payload ->> 'reason', ''), :unspecified) AS reason
   FROM app.ticket_events e
   WHERE e.ticket_id = :t AND (
     (e.type = '{EVENT_REVIEW_REQUESTED}' AND e.id > (SELECT id FROM ended))
     OR (:in_review AND e.id =
        (SELECT max(x.id) FROM app.ticket_events x WHERE x.ticket_id = :t
         AND x.type = '{STATUS_CHANGED}' AND x.payload ->> 'to' = 'human_review')))
 ), newest AS (
   SELECT DISTINCT ON (coalesce(message_id, id::text)) id, message_id, reason
   FROM record ORDER BY coalesce(message_id, id::text), id DESC
 ), lost AS (
   SELECT e.id, d.message_id,
          CASE e.type WHEN '{EVENT_FAILED}' THEN '{SEND_FAILED}' ELSE '{REPLY_UNCERTAIN}' END
            AS reason
   FROM app.ticket_events e JOIN app.reply_drafts d ON d.id::text = e.payload ->> 'draft_id'
   WHERE e.ticket_id = :t AND d.ticket_id = :t AND e.id > (SELECT id FROM ended)
     AND e.type IN ('{EVENT_FAILED}', '{EVENT_UNCERTAIN}')
   UNION ALL
   SELECT NULL, d.message_id, '{REPLY_UNCERTAIN}'
   FROM app.outbound_messages o JOIN app.reply_drafts d ON d.id = o.draft_id
   WHERE o.ticket_id = :t AND o.kind = '{KIND}' AND o.status = '{SENDING}' AND NOT EXISTS (
     SELECT 1 FROM app.ticket_events e WHERE e.ticket_id = :t AND e.type = '{EVENT_UNCERTAIN}'
     AND e.payload ->> 'draft_id' = d.id::text)
   UNION ALL
   SELECT coalesce(h.id, r.id), d.message_id,
          coalesce(nullif(coalesce(h.reason, r.reason), ''), :unspecified)
   FROM app.reply_drafts d
   JOIN LATERAL (SELECT e.id, e.payload ->> 'reason' AS reason FROM app.ticket_events e
     WHERE e.ticket_id = :t AND e.type = '{EVENT_RELEASED}'
     AND e.payload ->> 'draft_id' = d.id::text ORDER BY e.id DESC LIMIT 1) r ON true
   LEFT JOIN LATERAL (SELECT e.id, e.payload ->> 'reason' AS reason FROM app.ticket_events e
     WHERE e.ticket_id = :t AND e.type = '{EVENT_HELD}' AND e.id > r.id
     AND e.payload ->> 'draft_id' = d.id::text ORDER BY e.id DESC LIMIT 1) h ON true
   WHERE d.ticket_id = :t AND r.id > (SELECT id FROM ended) AND NOT EXISTS (
     SELECT 1 FROM app.reply_decisions x WHERE x.draft_id = d.id AND x.decision = 'discard')
 ), need AS (
   SELECT id, message_id, reason, false AS lost FROM newest
   UNION ALL
   SELECT l.id, l.message_id::text, l.reason, true FROM lost l WHERE NOT EXISTS (
     SELECT 1 FROM app.ticket_events e
     JOIN app.reply_drafts d ON d.id::text = e.payload ->> 'draft_id'
     WHERE e.ticket_id = :t AND e.type = '{EVENT_SENT}' AND d.ticket_id = :t
       AND d.message_id = l.message_id)
 )
 SELECT n.message_id, n.reason FROM need n
 WHERE n.message_id IS DISTINCT FROM :m AND (
   n.lost OR n.reason <> ALL(CAST(:releasable AS text[]))
   OR (NOT :person_released AND NOT EXISTS (
     SELECT 1 FROM need l WHERE l.lost AND l.message_id = n.message_id) AND EXISTS (
     {held_draft("ticket_id = :t AND message_id::text = n.message_id")})))
 ORDER BY n.id DESC NULLS FIRST LIMIT 1"""
)


@dataclass(frozen=True, slots=True)
class OpenNeed:
    """A message that still needs a person, and why."""

    message_id: UUID | None  # None: a record of an older version, which did not name it
    reason: str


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


async def other_open_need(
    session: AsyncSession, ticket: Ticket, message_id: UUID, *, person_released: bool
) -> OpenNeed | None:
    """The one rule of who still needs a person (M7 gate round 2), asked after the reply to
    `message_id` was sent and before the ticket is ended: the newest open need of ANOTHER message
    that keeps the ticket in `human_review`, or None.

    The open needs of a ticket are, for each message, the newest record of a run that needed a person:

    | Record | Written when the run | Counts |
    |---|---|---|
    | `ticket.status_changed` to `human_review` | brought the ticket into review | the last one, while the ticket is still in `human_review` |
    | `ticket.review_requested` | found it in review already, or another request pending | after the last change to `resolved` or `closed` |

    and beside it every reply to the message that was to go out and did not surely do so, whoever
    sent it. No other record overtakes these, only a `reply.sent` for the same message does:

    | Record | Reason | Counts |
    |---|---|---|
    | `reply.failed` | `send_failed` | after the last change to `resolved` or `closed` |
    | `message.reply_uncertain` | `reply_uncertain` | the same |
    | a mail row still `sending` without that event (the job was cut off) | `reply_uncertain` | always: sends of one ticket run under its lease, so none is in flight now |
    | `reply.released` of a draft that nobody discarded since (a discard is final): the job has not run, or held it again | that of the draft's last `draft.held` after the release (`ticket_changed`, ...), else that of the release: the hold it decided | when the release is after the last change to `resolved` or `closed`, by event id: one order for all records, whatever the clocks say |

    A record without a message id (an older row) belongs to no message, so to another one.

    | Reason of the need | A person released the reply | The graph sent it |
    |---|---|---|
    | any, of a reply in the second table | keeps | keeps |
    | in `RELEASABLE`: only a held reply waits | does not keep: the person saw the ticket | keeps while the newest draft of that message is held and undecided; the reason of a reply in the second table goes first |
    | any other, or none | keeps | keeps |
    """  # noqa: E501 - tables
    found = await session.execute(
        _OPEN_NEED,
        {
            "t": ticket.id,
            "m": str(message_id),
            "in_review": ticket.status == TicketStatus.HUMAN_REVIEW.value,
            "person_released": person_released,
            "releasable": sorted(RELEASABLE),
            "unspecified": DEFAULT_REASON,
        },
    )
    row = found.one_or_none()
    if row is None:
        return None
    return OpenNeed(None if row.message_id is None else UUID(row.message_id), row.reason)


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


async def draft_time(session: AsyncSession, ticket_id: UUID) -> datetime:
    """`created_at` of a new draft: the run clock, but always later than the ticket's other drafts,
    because the newest one is found by it and the clock of a demo may stand still."""
    now = session_now(session)
    newest = await session.scalar(
        select(func.max(ReplyDraft.created_at)).where(ReplyDraft.ticket_id == ticket_id)
    )
    return now if newest is None else max(now, newest + timedelta(microseconds=1))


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
    "OpenNeed",
    "ReplyFacts",
    "draft_time",
    "held_draft",
    "newest_draft_id",
    "other_open_need",
    "reply_facts",
    "reply_recipient",
]
