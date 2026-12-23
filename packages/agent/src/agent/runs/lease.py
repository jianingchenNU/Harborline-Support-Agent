"""The fenced per-ticket run lease (M5.1b; plan §4.1, §10 `ticket_run_leases`).

Owner ruling B (2026-12-18): "Lease with fencing. Renewing the lease at node start is not
enough: a model call can outlast the lease, and a second worker then runs the same ticket. Every
node-effect transaction verifies that the lease is still held by this run (holder and a fencing
counter) and aborts without writing if not; the lease duration is stated and exceeds the longest
allowed model call plus the tool timeout."

One row per ticket. A run takes the row when there is none or when it has expired; every
takeover adds one to `fence`, so a stalled run's `(holder, fence)` never matches again. `release`
expires the row and never deletes it: the fence counter must survive. Each function is one short
transaction of its own (the lease row is locked only inside it); time is the caller's `now`, so
tests inject it.

M5.1 note (M3 gate round 1): "do not hold row locks across model or tool calls once live models
run". Nothing here calls a model or a tool.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from common.tickets.models import TicketRunLease

# The longest allowed model call (`agent.llm.live` client timeout) and the tool-call timeout
# (`agent.tools.mcp_http`); both modules read these constants.
MODEL_CALL_TIMEOUT_S = 60
TOOL_CALL_TIMEOUT_S = 10
# Ruling B: the lease outlasts the longest model call plus the tool timeout (70 s < 5 min). It
# is renewed at the start of every node, so a node has the whole duration for its calls.
LEASE_DURATION = timedelta(minutes=5)  # tests/unit/worker/test_durable_run_static.py checks it
# The expiry `release` writes: a fixed past instant, so a released lease is never live under any
# clock (M6.4: a backward host clock step made `min(expires_at, now)` look live again).
RELEASED_EXPIRY = datetime(1970, 1, 1, tzinfo=UTC)

SessionFactory = async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class Lease:
    """What a run holds: the ticket, the message it runs for, who holds it and the fence."""

    ticket_id: UUID
    message_id: UUID
    holder: str
    fence: int
    expires_at: datetime
    duration: timedelta = LEASE_DURATION  # used by `renew`


class LeaseLost(Exception):
    """This run no longer holds its ticket's lease (expired, or taken over): it writes nothing."""


def holds(row: TicketRunLease | None, lease: Lease, *, now: datetime) -> bool:
    """True when `row` is still this run's live lease (holder, fence, not expired)."""
    return (
        row is not None
        and row.holder == lease.holder
        and row.fence == lease.fence
        and row.expires_at > now
    )


async def locked_row(session: AsyncSession, ticket_id: UUID) -> TicketRunLease | None:
    """The ticket's lease row, locked (`SELECT ... FOR UPDATE`) until the transaction ends."""
    stmt = select(TicketRunLease).where(TicketRunLease.ticket_id == ticket_id).with_for_update()
    return (await session.execute(stmt)).scalar_one_or_none()


async def acquire(
    session_factory: SessionFactory,
    *,
    ticket_id: UUID,
    message_id: UUID,
    holder: str,
    now: datetime,
    duration: timedelta = LEASE_DURATION,
) -> Lease | None:
    """Take the ticket's lease, or None while a live lease exists (whoever holds it).

    A new row starts at fence 1; an expired (or released) row is taken with fence + 1. A live
    lease blocks also a run with the same holder name: two jobs of one process never share it.
    """
    expires_at = now + duration
    async with session_factory() as session:
        try:
            created = (
                await session.execute(
                    insert(TicketRunLease)
                    .values(
                        ticket_id=ticket_id,
                        message_id=message_id,
                        holder=holder,
                        fence=1,
                        expires_at=expires_at,
                        acquired_at=now,
                    )
                    .on_conflict_do_nothing(index_elements=[TicketRunLease.ticket_id])
                    .returning(TicketRunLease.fence)
                )
            ).scalar_one_or_none()
            if created is not None:
                await session.commit()
                return Lease(ticket_id, message_id, holder, created, expires_at, duration)
            row = await locked_row(session, ticket_id)
            if row is None or row.expires_at > now:
                await session.rollback()
                return None
            row.holder = holder
            row.message_id = message_id
            row.fence = row.fence + 1
            row.expires_at = expires_at
            row.acquired_at = now
            fence = row.fence
            await session.commit()
        except BaseException:
            await session.rollback()
            raise
    return Lease(ticket_id, message_id, holder, fence, expires_at, duration)


async def live_until(session_factory: SessionFactory, ticket_id: UUID) -> datetime | None:
    """Expiry of the ticket's lease row (None without a row); read without a lock."""
    async with session_factory() as session:
        stmt = select(TicketRunLease.expires_at).where(TicketRunLease.ticket_id == ticket_id)
        value = (await session.execute(stmt)).scalar_one_or_none()
        await session.rollback()
    return value


async def renew(session_factory: SessionFactory, lease: Lease, *, now: datetime) -> Lease:
    """Extend this run's lease to `now + lease.duration`; the fence stays.

    Raises `LeaseLost` when the row has another holder or fence, or has expired (even when
    nobody took it: the run may have missed a takeover window and must not assume it is alone).
    """
    async with session_factory() as session:
        try:
            row = await locked_row(session, lease.ticket_id)
            if row is None or not holds(row, lease, now=now):
                raise LeaseLost(f"lease of ticket {lease.ticket_id} lost (fence {lease.fence})")
            row.expires_at = now + lease.duration
            expires_at = row.expires_at
            await session.commit()
        except BaseException:
            await session.rollback()
            raise
    return replace(lease, expires_at=expires_at)


async def release(session_factory: SessionFactory, lease: Lease, *, now: datetime) -> None:
    """Expire this run's lease (fenced: a lease taken over meanwhile is left alone, no error).

    The row is kept, so the next run takes it with a higher fence. Its expiry becomes
    `RELEASED_EXPIRY`, not `now`: a backward clock step must not make a released lease live.
    `now` is kept in the signature for the callers.
    """
    async with session_factory() as session:
        try:
            row = await locked_row(session, lease.ticket_id)
            if row is None or row.holder != lease.holder or row.fence != lease.fence:
                await session.rollback()
                return
            row.expires_at = RELEASED_EXPIRY
            await session.commit()
        except BaseException:
            await session.rollback()
            raise


__all__ = [
    "LEASE_DURATION",
    "MODEL_CALL_TIMEOUT_S",
    "RELEASED_EXPIRY",
    "TOOL_CALL_TIMEOUT_S",
    "Lease",
    "LeaseLost",
    "acquire",
    "holds",
    "live_until",
    "locked_row",
    "release",
    "renew",
]
