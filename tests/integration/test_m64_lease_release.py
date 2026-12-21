# ruff: noqa: PT018, F811, E501
"""M6.4-lease: a released lease never looks live after a backward clock step.

The WSL2 host clock steps backwards by 0.2 to 1 s about every 30 s. `release` used to set
`expires_at = min(expires_at, now)`, so after a backward step the released row still read as live
to the next `acquire` (`expires_at > now`), and resume tests failed intermittently with arq Retry.
Lead ruling: a released lease gets `expires_at` set to a FIXED PAST INSTANT (the epoch,
timezone-aware UTC); the row and its fence stay.

Pinned: (1) acquire with a clock 5 s EARLIER than the release clock succeeds and the fence keeps
growing; (2) `holds()` is false after release; (3) `live_until` / the foreign-lease defer of a
released lease is the minimum defer; (4) the sweeper never treats a released lease as live;
(5) a release by a non-holder (other holder or stale fence) changes nothing; (6) a Hypothesis
property over clock offsets in [-5 s, +5 s] between release and acquire: acquire after release
always succeeds.

Older tests whose assertions on `expires_at` after release change: none read the expiry of a
released row (test_run_lease_and_effects_pg only acquires after release at a later clock).
"""

from __future__ import annotations

import asyncio
import importlib
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy.ext.asyncio import async_sessionmaker

from fakes.durable_env import Lazy
from fakes.eml import build_eml
from fakes.intake_env import FIXED_NOW, IntakeEnv
from fakes.m57_env import SWEEP_AFTER, SweepWorld, sweep_world  # noqa: F401

pytestmark = pytest.mark.integration

LEASE: Any = Lazy("agent.runs.lease")
SHORT = timedelta(minutes=5)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
LONG_AGO = datetime(1971, 1, 1, tzinfo=UTC)


async def a_message(env: IntakeEnv, tag: str = "1") -> tuple[UUID, UUID]:
    raw = build_eml(message_id=f"<lease-rel-{tag}@nordhavn.example>", subject="Order question")
    r = await env.deliver(raw)
    assert r.status_code == 200, r.text
    body = r.json()
    return UUID(body["ticket_id"]), UUID(body["message_id"])


async def acquire(
    env: IntakeEnv, ids: tuple[UUID, UUID], holder: str, at: datetime = FIXED_NOW
) -> Any:
    return await LEASE.acquire(
        env.factory, ticket_id=ids[0], message_id=ids[1], holder=holder, now=at, duration=SHORT
    )


# --- (1) the failing scenario -------------------------------------------------------------------------
async def test_acquire_five_seconds_before_the_release_clock_succeeds(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    first = await acquire(intake, ids, "A")
    released_at = FIXED_NOW + timedelta(seconds=30)
    await LEASE.release(intake.factory, first, now=released_at)
    second = await acquire(intake, ids, "B", released_at - timedelta(seconds=5))
    assert second is not None, "a released lease looked live after a backward clock step"
    assert second.fence == first.fence + 1


async def test_the_fence_keeps_growing_over_repeated_release_and_backward_acquires(
    intake: IntakeEnv,
) -> None:
    ids = await a_message(intake)
    fences: list[int] = []
    now = FIXED_NOW
    for i in range(5):
        lease = await acquire(intake, ids, f"H{i}", now)
        assert lease is not None, i
        fences.append(lease.fence)
        now += timedelta(seconds=10)
        await LEASE.release(intake.factory, lease, now=now)
        now -= timedelta(seconds=4)  # the clock steps back after the release
    assert fences == [1, 2, 3, 4, 5]


async def test_a_released_row_is_kept_with_a_past_expiry(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    first = await acquire(intake, ids, "A")
    await LEASE.release(intake.factory, first, now=FIXED_NOW + timedelta(seconds=30))
    expires = await LEASE.live_until(intake.factory, ids[0])
    assert expires is not None, "the row is kept (the fence counter survives)"
    assert expires.tzinfo is not None and expires.utcoffset() == timedelta(0)
    assert expires <= LONG_AGO, f"{expires}: not a fixed past instant"


# --- (2) holds ------------------------------------------------------------------------------------------
async def test_holds_is_false_after_release_whatever_the_clock(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    first = await acquire(intake, ids, "A")
    released_at = FIXED_NOW + timedelta(seconds=30)
    await LEASE.release(intake.factory, first, now=released_at)
    offsets = (-5, -1, 0, 1, 5, 60)
    async with intake.factory() as session:
        row = await LEASE.locked_row(session, ids[0])
        held = {o: LEASE.holds(row, first, now=released_at + timedelta(seconds=o)) for o in offsets}
        await session.rollback()
    assert held == dict.fromkeys(offsets, False), held


async def test_renew_after_release_is_lost_even_after_a_backward_step(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    first = await acquire(intake, ids, "A")
    released_at = FIXED_NOW + timedelta(seconds=30)
    await LEASE.release(intake.factory, first, now=released_at)
    with pytest.raises(LEASE.LeaseLost):
        await LEASE.renew(intake.factory, first, now=released_at - timedelta(seconds=5))


# --- (3) the defer -------------------------------------------------------------------------------------
async def test_the_foreign_lease_defer_of_a_released_lease_is_the_minimum(
    intake: IntakeEnv,
) -> None:
    worker = importlib.import_module("worker.main")
    ids = await a_message(intake)
    first = await acquire(intake, ids, "A")
    released_at = FIXED_NOW + timedelta(seconds=30)
    await LEASE.release(intake.factory, first, now=released_at)
    for now in (
        released_at - timedelta(seconds=5),
        released_at,
        released_at + timedelta(seconds=5),
    ):
        defer = await worker._foreign_lease_defer(intake.factory, ids[0], now=now, duration=SHORT)  # pyright: ignore[reportPrivateUsage]
        assert defer == worker.MIN_DEFER, (now, defer)


async def test_a_live_foreign_lease_still_defers_past_its_expiry(intake: IntakeEnv) -> None:
    """The hardening changes only a released row: a live lease keeps its expiry and defer."""
    worker = importlib.import_module("worker.main")
    ids = await a_message(intake)
    assert await acquire(intake, ids, "A") is not None
    now = FIXED_NOW + timedelta(minutes=1)
    defer = await worker._foreign_lease_defer(intake.factory, ids[0], now=now, duration=SHORT)  # pyright: ignore[reportPrivateUsage]
    assert defer > worker.MIN_DEFER
    assert await LEASE.live_until(intake.factory, ids[0]) == FIXED_NOW + SHORT


# --- (5) the fence of the release -------------------------------------------------------------------------
async def test_a_release_by_another_holder_changes_nothing(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    first = await acquire(intake, ids, "A")
    impostor = LEASE.Lease(first.ticket_id, first.message_id, "B", first.fence, first.expires_at)
    before = await LEASE.live_until(intake.factory, ids[0])
    await LEASE.release(intake.factory, impostor, now=FIXED_NOW + timedelta(seconds=30))
    assert await LEASE.live_until(intake.factory, ids[0]) == before == FIXED_NOW + SHORT
    assert await acquire(intake, ids, "C", FIXED_NOW + timedelta(seconds=40)) is None


async def test_a_release_with_a_stale_fence_changes_nothing(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    first = await acquire(intake, ids, "A")
    await LEASE.release(intake.factory, first, now=FIXED_NOW + timedelta(seconds=30))
    second = await acquire(intake, ids, "A", FIXED_NOW + timedelta(seconds=31))
    assert second is not None
    await LEASE.release(intake.factory, first, now=FIXED_NOW + timedelta(seconds=32))  # stale fence
    assert await LEASE.live_until(intake.factory, ids[0]) == second.expires_at
    assert await acquire(intake, ids, "C", FIXED_NOW + timedelta(seconds=33)) is None


async def test_a_release_without_a_row_is_a_no_op(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    ghost = LEASE.Lease(ids[0], ids[1], "A", 1, FIXED_NOW + SHORT)
    await LEASE.release(intake.factory, ghost, now=FIXED_NOW)
    assert await LEASE.live_until(intake.factory, ids[0]) is None


# --- (4) the sweeper ----------------------------------------------------------------------------------------
async def test_the_sweeper_never_treats_a_released_lease_as_live(sweep_world: SweepWorld) -> None:
    w = sweep_world
    stale = SWEEP_AFTER + timedelta(minutes=1)
    tid, mid = await w.stale_message(age=stale)
    factory = async_sessionmaker(w.sla.worker, expire_on_commit=False)
    lease = await LEASE.acquire(
        factory, ticket_id=tid, message_id=mid, holder="gone", now=w.now - timedelta(seconds=20)
    )
    assert lease is not None
    # released at a clock that is AHEAD of the sweeper's (the clock then stepped back)
    await LEASE.release(factory, lease, now=w.now + timedelta(seconds=3))
    await w.sweep()
    assert len(w.inbound_jobs(mid)) == 1, "the released lease still blocked the sweep"
    assert await w.sweep_count(mid) == 1


async def test_the_sweeper_still_leaves_a_live_lease_alone(sweep_world: SweepWorld) -> None:
    w = sweep_world
    tid, mid = await w.stale_message(age=SWEEP_AFTER + timedelta(minutes=1))
    factory = async_sessionmaker(w.sla.worker, expire_on_commit=False)
    assert (
        await LEASE.acquire(factory, ticket_id=tid, message_id=mid, holder="alive", now=w.now)
        is not None
    )
    await w.sweep()
    assert w.inbound_jobs(mid) == []


# --- (6) the property ------------------------------------------------------------------------------------------
async def _cycle(offset_ms: int, gap_ms: int) -> tuple[bool, int, int]:
    env = await IntakeEnv.open()
    try:
        ids = await a_message(env, tag=f"p{offset_ms}x{gap_ms}")
        first = await acquire(env, ids, "A")
        released_at = FIXED_NOW + timedelta(milliseconds=gap_ms)
        await LEASE.release(env.factory, first, now=released_at)
        second = await acquire(env, ids, "B", released_at + timedelta(milliseconds=offset_ms))
        return second is not None, first.fence, (second.fence if second else 0)
    finally:
        await env.close()


@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(offset_ms=st.integers(-5000, 5000), gap_ms=st.integers(0, 60_000))
def test_property_acquire_after_release_always_succeeds(offset_ms: int, gap_ms: int) -> None:
    ok, f1, f2 = asyncio.run(_cycle(offset_ms, gap_ms))
    assert ok, f"offset {offset_ms} ms after a release {gap_ms} ms in"
    assert f2 == f1 + 1
