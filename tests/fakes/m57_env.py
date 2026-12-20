# ruff: noqa: S608
"""Environment of the M5.7 tests: the sweeper (m5b-plan §8, §11.3 T-SWP-1..4) on COMMITTED rows
of the dev Postgres. The sweep runs as the worker role `app_worker`; rows are arranged and read
as the schema owner. Nothing sleeps: time is `SweepWorld.now`, handed over as `ctx["clock"]`.
`ctx["redis"]` is a recording fake with arq's `enqueue_job` semantics (a repeated `_job_id`
returns None, as arq does while the job or its result key exists).

The dev database is shared: rows of other tests may also be old and unprocessed, so every
assertion looks only at the message and request ids of the test's own world.

Owner decisions these tests rest on (quoted):
- ruling B: "Lease with fencing ... nothing applied twice" (the sweeper never enqueues for a
  ticket whose lease is live; the jobs themselves still fence);
- ruling C: "no token in checkpoints or logs; the resume value carries only the approval id"
  (the sweeper enqueues `resume_approval` with the approval id as its only argument);
- D-NOMODEL: no model call (the context has no pipeline and no model);
- constitution / FR-ESC-02: "the agent never acts on an escalated case";
- C-3: "after a takeover the agent executes nothing";
- owner autonomy rule: "a below-gate result is recorded, never a stop".

Interfaces these tests FIX for the implementer (m5b-plan §8 leaves them open):
- module `worker.sweeper` with `async def sweep(ctx) -> Any` (re-exported as `worker.main.sweep`),
  constants `SWEEP_AFTER: timedelta` (10 minutes, > `agent.runs.lease.LEASE_DURATION`),
  `SWEEP_ROUNDS: int` (3), `RESUME_AFTER: timedelta` (2 minutes), and pure helpers
  `sweep_job_id(message_id, k) -> "sweep:<message id>:<k>"` and
  `resume_job_id(approval_id, now) -> "resume:<approval id>:sweep:<floor(epoch seconds / 300)>"`;
- ctx keys: `session_factory` (worker role), `redis` (`enqueue_job`), `clock` (callable ->
  aware datetime; default utcnow), `sweeper_enabled` (bool; the gate fails closed: False OR
  MISSING means
  the sweep returns before touching any table, M5b gate fix 5; the test contexts set it True);
  the job raises nothing for one row that fails but lets a `BaseException` through;
- messages: `direction='inbound' AND processed_at IS NULL AND received_at < now - SWEEP_AFTER
  AND sweep_count < 3`, no request of the message in effective status `awaiting_approval`, and the
  ticket's lease not live (no `ticket_run_leases` row with `expires_at > now`); each is
  `enqueue_job("process_inbound_message", str(id), _job_id=sweep_job_id(id, k))` after
  `sweep_count` was incremented to k in a short committed transaction; overlapping sweeps at one
  instant enqueue a message once (row locks with SKIP LOCKED held until the enqueue returned, or
  an equivalent); a message found still unprocessed with `sweep_count = 3` gets the ticket flag
  `processing_stuck` (once), the event `ticket.processing_stuck` `{"message_id": str(id)}` (actor
  `system`) and no further enqueue;
- approvals: effective status `approved` / `rejected` / `taken_over` (`approval_status`),
  `decided_at < now - RESUME_AFTER`, the request's message unprocessed, no closure, the ticket's
  lease not live -> `enqueue_job("resume_approval", str(approval_id),
  _job_id=resume_job_id(approval_id, now))`;
- `WorkerSettings.cron_jobs` has `cron(sweep, name="sweeper", minute={0,5,...,55},
  run_at_startup=True, unique=True, max_tries=1)`;
- setting `Settings.sweeper_enabled` (env SWEEPER_ENABLED, default false): compose passes
  `${SWEEPER_ENABLED:-false}` to the worker only, `.env.example` has it commented out,
  `on_startup` copies it into `ctx["sweeper_enabled"]`, and `sweep` returns before touching any
  table when it is False.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from fakes.m56_env import REQUESTED_AT, Req, SlaWorld

SWEEP_AFTER = timedelta(minutes=10)  # plan §8; the module's own constant is asserted equal
NOW = REQUESTED_AT + timedelta(days=1)


class SweepRedis:
    """arq's `ctx["redis"].enqueue_job`: a job id enqueued twice returns None the second time
    (the job or its result key exists); `delay` makes overlapping sweeps really overlap."""

    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.ids: set[str] = set()
        self.enqueued: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    async def enqueue_job(self, function: str, *args: Any, **kwargs: Any) -> Any:
        if self.delay:
            await asyncio.sleep(self.delay)
        job_id = kwargs.get("_job_id")
        if job_id is not None and job_id in self.ids:
            return None
        if job_id is not None:
            self.ids.add(job_id)
        self.enqueued.append((function, args, kwargs))
        return object()

    async def delete(self, *keys: str) -> int:
        return len(keys)

    def jobs(self, function: str, *ids: uuid.UUID) -> list[tuple[tuple[Any, ...], dict[str, Any]]]:
        """The jobs of `function` for these ids (as str first argument), in order."""
        wanted = {str(i) for i in ids}
        return [(a, k) for f, a, k in self.enqueued if f == function and a and a[0] in wanted]


@dataclass
class SweepWorld:
    sla: SlaWorld
    redis: SweepRedis = field(default_factory=SweepRedis)
    now: datetime = NOW

    @classmethod
    def open(cls) -> SweepWorld:
        return cls(SlaWorld.open())

    async def close(self) -> None:
        await self.sla.close()

    def at(self, moment: datetime) -> None:
        self.now = moment

    def advance(self, delta: timedelta) -> None:
        self.now += delta

    def ctx(self, **extra: Any) -> dict[str, Any]:
        """The worker's context for the job: no pipeline, no model, no outbound port."""
        return {
            "session_factory": async_sessionmaker(self.sla.worker, expire_on_commit=False),
            "redis": self.redis,
            "clock": lambda: self.now,
            "sweeper_enabled": True,  # the gate fails closed: tests switch it on explicitly
            **extra,
        }

    async def sweep(self, *, ctx: dict[str, Any] | None = None) -> Any:
        import importlib

        module = importlib.import_module("worker.sweeper")
        return await module.sweep(ctx if ctx is not None else self.ctx())

    async def sweeps_together(self, n: int) -> None:
        await asyncio.gather(*(self.sweep(ctx=self.ctx()) for _ in range(n)))

    async def exec(self, sql: str, **params: Any) -> None:
        async with self.sla.owner.begin() as c:
            await c.execute(text(sql), params)

    # --- arranging (owner) ----------------------------------------------------------------------
    async def stale_message(
        self,
        *,
        age: timedelta = SWEEP_AFTER + timedelta(minutes=1),
        ticket_id: uuid.UUID | None = None,
        processed: bool = False,
        sweep_count: int = 0,
        **ticket_kw: Any,
    ) -> tuple[uuid.UUID, uuid.UUID]:
        """An inbound message `age` old at `self.now`; returns (ticket id, message id)."""
        tid = ticket_id or await self.sla.ticket(status="new", **ticket_kw)
        mid, _ = await self.sla.message(tid)
        await self.exec(
            "UPDATE app.messages SET received_at = :at, sweep_count = :k,"
            " processed_at = :p WHERE id = :m",
            at=self.now - age,
            k=sweep_count,
            p=self.now - age if processed else None,
            m=mid,
        )
        return tid, mid

    async def request_on_stale_message(self, *, age: timedelta, **kw: Any) -> Req:
        """An approval request (awaiting) of an unprocessed message `age` old."""
        req = await self.sla.request(**kw)
        await self.exec(
            "UPDATE app.messages SET received_at = :at WHERE id = :m",
            at=self.now - age,
            m=req.message_id,
        )
        return req

    async def decide(self, req: Req, status: str, *, ago: timedelta) -> None:
        """The API-owned status and `decided_at` set `ago` before `self.now`."""
        approved = ", approved_actions = '[]'::jsonb" if status == "approved" else ""
        await self.exec(
            f"UPDATE app.approval_requests SET status = :s, decided_at = :d{approved}"
            " WHERE id = :i",
            s=status,
            d=self.now - ago,
            i=req.id,
        )

    async def hold_lease(
        self, ticket_id: uuid.UUID, message_id: uuid.UUID, *, until: timedelta
    ) -> None:
        """Another worker's run holds the ticket: lease row expiring `until` after `self.now`."""
        await self.exec(
            "INSERT INTO app.ticket_run_leases (ticket_id, message_id, holder, fence, expires_at,"
            " acquired_at) VALUES (:t, :m, 'other-worker', 1, :e, :a)"
            " ON CONFLICT (ticket_id) DO UPDATE SET holder = 'other-worker', message_id = :m,"
            " expires_at = :e, fence = app.ticket_run_leases.fence + 1",
            t=ticket_id,
            m=message_id,
            e=self.now + until,
            a=self.now - timedelta(minutes=1),
        )

    async def process(self, message_id: uuid.UUID) -> None:
        await self.exec(
            "UPDATE app.messages SET processed_at = :n WHERE id = :m", n=self.now, m=message_id
        )

    # --- reading --------------------------------------------------------------------------------
    async def sweep_count(self, message_id: uuid.UUID) -> int:
        (row,) = await self.sla.rows(
            "SELECT sweep_count FROM app.messages WHERE id = :m", m=message_id
        )
        return int(row["sweep_count"])

    async def flags(self, ticket_id: uuid.UUID) -> list[str]:
        return list((await self.sla.ticket_row(ticket_id))["flags"])

    def inbound_jobs(self, *message_ids: uuid.UUID) -> list[str]:
        return [k["_job_id"] for _, k in self.redis.jobs("process_inbound_message", *message_ids)]

    def resume_jobs(self, *approval_ids: uuid.UUID) -> list[str]:
        return [k["_job_id"] for _, k in self.redis.jobs("resume_approval", *approval_ids)]


def dumps(value: Any) -> str:
    return json.dumps(value)


@pytest.fixture
async def sweep_world() -> AsyncIterator[SweepWorld]:
    world = SweepWorld.open()
    try:
        yield world
    finally:
        await world.close()
