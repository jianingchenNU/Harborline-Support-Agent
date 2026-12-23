# ruff: noqa: S608 - the interpolated text is a module constant, never input
"""The held reply of a ticket, read from the rows (M7.B5; rest-api.md "Held reply").

`load_held` is for the ticket page and for the release and discard decisions (M7.B6, on a ticket
it has locked): the same rows, judged by the one `agent.release_policy.release_check`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from agent.nodes.send_gate import holding_reply_facts, verified_address
from agent.nodes.send_reply import count_replies
from agent.release_policy import HeldState, ReleaseCheck, release_check
from agent.sop.context import from_ticket_buyer
from common.tickets.models import Message, Ticket

# The newest draft of the ticket `t` when it is held and nobody has decided it since. An approver's
# text keeps the status `approved` when it is held, so the `draft.held` event says that it is; a
# decision older than the last hold does not count (the worker held the reply again).
HELD_JOIN = """
 LEFT JOIN LATERAL (
   SELECT d.id AS draft_id, d.message_id, h.reason, h.at
   FROM (SELECT id, message_id, status FROM app.reply_drafts WHERE ticket_id = t.id
         ORDER BY created_at DESC, version DESC, id DESC LIMIT 1) d
   JOIN LATERAL (SELECT e.at, coalesce(e.payload ->> 'reason', '') AS reason
         FROM app.ticket_events e WHERE e.ticket_id = t.id AND e.type = 'draft.held'
         AND e.payload ->> 'draft_id' = d.id::text ORDER BY e.id DESC LIMIT 1) h ON true
   WHERE d.status IN ('held', 'approved') AND NOT EXISTS (
         SELECT 1 FROM app.reply_decisions r WHERE r.draft_id = d.id AND r.at > h.at)
 ) held ON true"""

# The place of the message `m` among those of the same `received_at` (a fixed demo clock)
MESSAGE_SEQ = (
    "coalesce((SELECT max(e.id) FROM app.ticket_events e WHERE e.ticket_id = m.ticket_id"
    " AND ((e.type = 'message.received' AND e.payload ->> 'message_id' = m.id::text)"
    " OR (e.type = 'reply.sent' AND e.payload ->> 'message_id' = m.message_id))), 0)"
)

_HELD = text(
    "SELECT held.draft_id, held.message_id, held.reason, held.at,"
    " (SELECT o.status FROM app.outbound_messages o WHERE o.draft_id = held.draft_id"
    "  AND o.kind = 'reply') AS mail_status"
    f" FROM app.tickets t{HELD_JOIN} WHERE t.id = :t AND held.draft_id IS NOT NULL"
)
# A message the worker has not finished counts too: it may be the buyer's.
_NEWER = text(
    "WITH m AS (SELECT m.id, m.received_at, m.direction, m.processed_at, m.sender_verified,"
    f" m.buyer_id, {MESSAGE_SEQ} AS seq FROM app.messages m WHERE m.ticket_id = :t)"
    " SELECT EXISTS (SELECT 1 FROM m n, m a WHERE a.id = :m AND n.id <> a.id"
    " AND n.direction = 'inbound' AND (n.received_at, n.seq) > (a.received_at, a.seq)"
    " AND (n.processed_at IS NULL OR (n.sender_verified AND n.buyer_id = :buyer)))"
)


@dataclass(frozen=True, slots=True)
class Held:
    draft_id: UUID
    message_id: UUID
    reason: str
    held_at: datetime
    to_addr: str | None  # the only address a release may send to
    check: ReleaseCheck


async def load_held(
    session: AsyncSession, ticket: Ticket, *, wall_now: Callable[[], datetime]
) -> Held | None:
    """`wall_now`: the clock of the rate window (`GraphDeps.wall_now`)."""
    row = (await session.execute(_HELD, {"t": ticket.id})).one_or_none()
    if row is None:
        return None
    message = await session.get_one(Message, row.message_id)
    to_addr = verified_address(message.auth_results) if from_ticket_buyer(message, ticket) else None
    recent = 0 if to_addr is None else (await count_replies(session, to_addr, wall_now))[0]
    newer = await session.execute(
        _NEWER, {"t": ticket.id, "m": message.id, "buyer": ticket.buyer_id}
    )
    check = release_check(
        HeldState(
            ticket_status=ticket.status,
            ticket_reason=ticket.status_reason,
            assigned=ticket.assignee_id is not None,
            hold_reason=row.reason,
            mail_status=row.mail_status,
            newer_message=bool(newer.scalar_one()),
            facts=holding_reply_facts(ticket, message, to_addr or "", recent),
        )
    )
    return Held(row.draft_id, row.message_id, row.reason, row.at, to_addr, check)


__all__ = ["HELD_JOIN", "MESSAGE_SEQ", "Held", "load_held"]
