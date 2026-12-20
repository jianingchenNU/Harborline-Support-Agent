"""The sweeper (m5b-plan §8; M5.7): re-enqueues work that a lost job left behind.

One run (`sweep`, registered in `worker.main.WorkerSettings.cron_jobs` as "sweeper", every five
minutes and at start-up, never retried: the next run is the retry):
1. **stuck messages**: an inbound message still unprocessed after `SWEEP_ROUNDS` sweep rounds
   gets the ticket flag `processing_stuck` and the event `ticket.processing_stuck`
   `{message_id}` (actor `system`), once per ticket (the flag guards it). This pass runs before
   the next one, so a message whose third round is enqueued by this run is not flagged by it.
2. **unprocessed messages**: `direction = 'inbound' AND processed_at IS NULL AND received_at <
   now - SWEEP_AFTER AND sweep_count < SWEEP_ROUNDS`, no unclosed approval request of the message
   (awaiting a decision: a run waiting for a human is never resumed; decided: only pass 3 resumes
   it, through `resume_approval`), and the ticket's lease not live. One statement claims the rows
   (`FOR UPDATE SKIP LOCKED`) and raises `sweep_count` to k; the job
   `process_inbound_message(<id>)` is enqueued as `sweep:<id>:<k>` while the row locks are still
   held, and the transaction commits only after every enqueue returned (a failed enqueue gives
   its round back). Overlapping sweeps therefore count a round and enqueue a message once.
3. **decided approvals not resumed**: request status `approved` / `rejected` / `taken_over`, no
   closure, `decided_at < now - RESUME_AFTER`, the message unprocessed and the ticket's lease not
   live -> `resume_approval(<approval id>)` (the id only, ruling C) as
   `resume:<id>:sweep:<5-minute bucket>`, under the message's row lock as in pass 2.
The holding-reply outbox (plan §8 step 3) is drained every minute by the approval SLA cron
(`worker.sla`), which owns the outbound port; the sweeper has none.

Nothing here runs a graph or calls a model (D-NOMODEL): the jobs it enqueues take the fenced
ticket lease and re-check `processed_at` and the request status (ruling B). It reads no key and
no token. Escalated or taken-over tickets are not skipped here: the jobs decide (FR-ESC-02, C-3).
The job does nothing unless `ctx["sweeper_enabled"]` is True (`on_startup` copies the setting
SWEEPER_ENABLED, default off); a ctx without the key counts as disabled (fails
closed). A pass that fails is logged and the next pass runs; a
`BaseException` (a dying process) goes through.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from common.logging import get_logger
from common.tickets.events import append_event
from common.time import utcnow

SessionFactory = async_sessionmaker[AsyncSession]

SWEEP_AFTER = timedelta(minutes=10)  # > the 5-minute lease plus a margin (T-SWP-4)
SWEEP_ROUNDS = 3
RESUME_AFTER = timedelta(minutes=2)
RESUME_BUCKET_SECONDS = 300
INBOUND_JOB = "process_inbound_message"
RESUME_JOB = "resume_approval"
STUCK_FLAG = "processing_stuck"
STUCK_EVENT = "ticket.processing_stuck"
ACTOR = "system"
ENQUEUE_CONCURRENCY = 32

_log = get_logger(__name__)

# A message is left to its jobs while any request of it is unclosed (awaiting or decided).
_ELIGIBLE = (
    "m.direction = 'inbound' AND m.processed_at IS NULL AND m.received_at < :cutoff"
    " AND NOT EXISTS (SELECT 1 FROM app.approval_requests r"
    "   WHERE r.message_id = m.id AND NOT EXISTS (SELECT 1 FROM app.approval_request_closures c"
    "   WHERE c.approval_id = r.id))"
    " AND NOT EXISTS (SELECT 1 FROM app.ticket_run_leases l"
    "   WHERE l.ticket_id = m.ticket_id AND l.expires_at > :now)"
)
_STUCK = text(
    "SELECT DISTINCT ON (m.ticket_id) m.ticket_id, m.id FROM app.messages m"  # noqa: S608
    " JOIN app.tickets t ON t.id = m.ticket_id"
    f" WHERE {_ELIGIBLE} AND m.sweep_count >= :rounds"
    " AND NOT (t.flags @> CAST(:flag AS jsonb))"
    " ORDER BY m.ticket_id, m.received_at, m.id"
)
_FLAG_STUCK = text(
    "UPDATE app.tickets SET flags = flags || CAST(:flag AS jsonb), updated_at = :now"
    " WHERE id = :t AND NOT (flags @> CAST(:flag AS jsonb)) RETURNING id"
)
_STILL_STUCK = text(
    "SELECT 1 FROM app.messages WHERE id = :m AND processed_at IS NULL AND sweep_count >= :rounds"
)
_CLAIM_MESSAGES = text(
    "WITH c AS (SELECT m.id FROM app.messages m"  # noqa: S608 (constant fragment)
    f" WHERE {_ELIGIBLE} AND m.sweep_count < :rounds"
    " ORDER BY m.received_at, m.id FOR UPDATE OF m SKIP LOCKED)"
    " UPDATE app.messages m SET sweep_count = m.sweep_count + 1 FROM c WHERE m.id = c.id"
    " RETURNING m.id, m.sweep_count"
)
_GIVE_BACK = text(
    "UPDATE app.messages SET sweep_count = sweep_count - 1 WHERE id = ANY(:ids) AND sweep_count > 0"
)
_CLAIM_DECIDED = text(
    "SELECT r.id FROM app.approval_requests r JOIN app.messages m ON m.id = r.message_id"
    " WHERE r.status IN ('approved', 'rejected', 'taken_over') AND r.decided_at < :cutoff"
    " AND NOT EXISTS (SELECT 1 FROM app.approval_request_closures c WHERE c.approval_id = r.id)"
    " AND m.processed_at IS NULL"
    " AND NOT EXISTS (SELECT 1 FROM app.ticket_run_leases l"
    "   WHERE l.ticket_id = m.ticket_id AND l.expires_at > :now)"
    " ORDER BY r.decided_at, r.id FOR UPDATE OF m SKIP LOCKED"
)


def sweep_job_id(message_id: UUID, k: int) -> str:
    """The inbound job id of sweep round k (ARQ2: a fresh id per round)."""
    return f"sweep:{message_id}:{k}"


def resume_job_id(approval_id: UUID, now: datetime) -> str:
    """The resume job id of the sweep: one per approval and 5-minute bucket (ARQ2)."""
    return f"resume:{approval_id}:sweep:{int(now.timestamp()) // RESUME_BUCKET_SECONDS}"


async def sweep(ctx: dict[str, Any]) -> dict[str, int]:
    """One run of the sweeper (m5b-plan §8). Returns counts (for the arq log)."""
    if ctx.get("sweeper_enabled", False) is not True:
        return {}  # off (default) or the key is missing: fail closed, no table is touched
    factory: SessionFactory = ctx["session_factory"]
    clock: Callable[[], datetime] = ctx.get("clock") or utcnow
    redis: Any = ctx["redis"]
    counts = {"stuck": 0, "enqueued": 0, "resumed": 0, "errors": 0}
    passes: tuple[tuple[str, Callable[[], Awaitable[tuple[int, int]]]], ...] = (
        ("stuck", lambda: _flag_stuck(factory, clock())),
        ("enqueued", lambda: _sweep_messages(factory, redis, clock())),
        ("resumed", lambda: _resume_decided(factory, redis, clock())),
    )
    for name, run in passes:
        try:
            done, failed = await run()
        except Exception as err:
            counts["errors"] += 1
            _log.warning("sweeper_pass_failed", sweep_pass=name, error=type(err).__name__)
            continue
        counts[name] += done
        counts["errors"] += failed
    if any(counts.values()):
        _log.info("sweeper_run", **counts)
    return counts


async def _flag_stuck(factory: SessionFactory, now: datetime) -> tuple[int, int]:
    params = {"cutoff": now - SWEEP_AFTER, "now": now, "rounds": SWEEP_ROUNDS, "flag": _flag()}
    async with factory() as session:
        rows = [(r[0], r[1]) for r in await session.execute(_STUCK, params)]
        await session.rollback()
    flagged = failed = 0
    for ticket_id, message_id in rows:
        try:
            if await _flag_one(factory, ticket_id, message_id, now):
                flagged += 1
        except Exception as err:
            failed += 1
            _log.warning("sweeper_flag_failed", ticket_id=str(ticket_id), error=type(err).__name__)
    return flagged, failed


async def _flag_one(
    factory: SessionFactory, ticket_id: UUID, message_id: UUID, now: datetime
) -> bool:
    async with factory() as session, session.begin():
        still = await session.execute(_STILL_STUCK, {"m": message_id, "rounds": SWEEP_ROUNDS})
        if still.first() is None:
            return False
        done = await session.execute(_FLAG_STUCK, {"flag": _flag(), "now": now, "t": ticket_id})
        if done.first() is None:
            return False  # another sweep flagged it
        await append_event(
            session,
            ticket_id=ticket_id,
            type=STUCK_EVENT,
            actor=ACTOR,
            payload={"message_id": str(message_id)},
        )
    _log.warning("message_processing_stuck", ticket_id=str(ticket_id), message_id=str(message_id))
    return True


async def _sweep_messages(factory: SessionFactory, redis: Any, now: datetime) -> tuple[int, int]:
    """Pass 2: claim, count the round and enqueue under the row locks; commit after."""
    params = {"cutoff": now - SWEEP_AFTER, "now": now, "rounds": SWEEP_ROUNDS}
    async with factory() as session, session.begin():
        claimed = [(r[0], int(r[1])) for r in await session.execute(_CLAIM_MESSAGES, params)]
        if not claimed:
            return 0, 0
        calls = [(mid, (INBOUND_JOB, str(mid)), sweep_job_id(mid, k)) for mid, k in claimed]
        failed = await _enqueue_all(redis, calls)
        if failed:
            await session.execute(_GIVE_BACK, {"ids": failed})
    return len(claimed) - len(failed), len(failed)


async def _resume_decided(factory: SessionFactory, redis: Any, now: datetime) -> tuple[int, int]:
    """Pass 3: enqueue the resume job of decided, unclosed requests under the message locks."""
    params = {"cutoff": now - RESUME_AFTER, "now": now}
    async with factory() as session, session.begin():
        ids = [r[0] for r in await session.execute(_CLAIM_DECIDED, params)]
        if not ids:
            return 0, 0
        calls = [(aid, (RESUME_JOB, str(aid)), resume_job_id(aid, now)) for aid in ids]
        failed = await _enqueue_all(redis, calls)
    return len(ids) - len(failed), len(failed)


async def _enqueue_all(
    redis: Any, calls: Sequence[tuple[UUID, tuple[str, str], str]]
) -> list[UUID]:
    """Enqueue every job (bounded concurrency); the ids whose enqueue raised an `Exception`.
    A `BaseException` of any enqueue is raised after all of them returned."""
    gate = asyncio.Semaphore(ENQUEUE_CONCURRENCY)

    async def one(args: tuple[str, str], job_id: str) -> None:
        async with gate:
            await redis.enqueue_job(*args, _job_id=job_id)

    results = await asyncio.gather(
        *(one(args, job_id) for _, args, job_id in calls), return_exceptions=True
    )
    failed: list[UUID] = []
    for (key, _, job_id), result in zip(calls, results, strict=True):
        if isinstance(result, Exception):
            failed.append(key)
            _log.warning("sweeper_enqueue_failed", job_id=job_id, error=type(result).__name__)
        elif isinstance(result, BaseException):
            raise result
    return failed


def _flag() -> str:
    return f'["{STUCK_FLAG}"]'
