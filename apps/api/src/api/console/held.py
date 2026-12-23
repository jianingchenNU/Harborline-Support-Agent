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

from agent.held_reply import held_draft, reply_facts
from agent.release_policy import ReleaseCheck, release_check
from common.tickets.models import Message, Ticket

# The newest draft of the ticket `t` when it is held and undecided (`agent.held_reply`)
HELD_JOIN = f" LEFT JOIN LATERAL ({held_draft('ticket_id = t.id')}) held ON true"

_HELD = text(
    "SELECT held.draft_id, held.message_id, held.reason, held.at,"
    " (SELECT o.status FROM app.outbound_messages o WHERE o.draft_id = held.draft_id"
    "  AND o.kind = 'reply') AS mail_status"
    f" FROM app.tickets t{HELD_JOIN} WHERE t.id = :t AND held.draft_id IS NOT NULL"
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
    facts = await reply_facts(
        session,
        ticket,
        await session.get_one(Message, row.message_id),
        hold_reason=row.reason,
        mail_status=row.mail_status,
        wall_now=wall_now,
    )
    check = release_check(facts.state)
    return Held(row.draft_id, row.message_id, row.reason, row.at, facts.to_addr, check)


__all__ = ["HELD_JOIN", "Held", "load_held"]
