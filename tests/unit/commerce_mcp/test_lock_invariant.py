# ruff: noqa: SIM117, PT018
"""Lock invariant (owner decision after the delta gate): NO await on a lock connection is
unbounded, and giving up never does a server round trip.

Assumed production API (the implementation must match):
- `commerce_mcp.store.LOCK_GIVE_UP_MARGIN` (seconds): "busy" arrives within `lock_wait` plus this.
- `commerce_mcp.store.LOCK_RELEASE_TIMEOUT` (seconds): own bound of unlock + commit + close after
  a successful write; read at call time (the tests patch the module attribute).
- Giving up terminates the raw driver connection:
  `(await conn.get_raw_connection()).driver_connection.terminate()` (sync, no round trip) and
  releases the semaphore slot. SQLAlchemy `invalidate()` and `close()` are NOT awaited on the
  give-up path (the fake hangs them on any connection with a hang configured). The fake
  connection (`fakes.lock_fakes`) is poisoned that way, so awaiting them trips the test bound.
- ONE budget: a write waits at most `lock_wait` in total for all its locks (the deadline lives on
  the lock session); a nested attempt on a session marked broken is busy at once.
Private names patched/read: `PgMcpStore._lock_engine`, `._lock_slots`, `._held`, `._lock_wait`,
`_LockSession.broken`."""

from __future__ import annotations

import asyncio
import importlib
import time
from dataclasses import dataclass, field
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from common.errors import Conflict
from fakes.lock_fakes import HangConn, HangEngine

LOCK_WAIT = 0.5
RELEASE = 0.3
SLACK = 0.2


def _mod() -> Any:
    return importlib.import_module("commerce_mcp.store")


def _const(name: str) -> float:
    mod = _mod()
    if not hasattr(mod, name):
        pytest.fail(f"commerce_mcp.store.{name} is missing (lock invariant not implemented)")
    return float(getattr(mod, name))


def _store(engine: Any) -> Any:
    main = create_async_engine("postgresql+asyncpg://nobody:nopw@127.0.0.1:1/none")
    store = _mod().PgMcpStore(main, lock_wait=LOCK_WAIT)
    store._lock_engine = engine  # pyright: ignore[reportPrivateUsage]
    return store


async def _bounded(coro: Any, limit: float, what: str) -> object:
    """Run `coro` as a task and fail (not hang) when it is still running after `limit`. Code that
    awaits a hung connection in its cleanup swallows a single cancel, so cancel repeatedly."""
    task = asyncio.ensure_future(coro)
    done, _ = await asyncio.wait({task}, timeout=limit)
    if not done:
        for _ in range(10):
            task.cancel()
            await asyncio.wait({task}, timeout=0.05)
            if task.done():
                break
        pytest.fail(f"{what}: an await on the lock connection was not bounded")
    return task.result()


def _slots(store: Any) -> int:
    return store._lock_slots._value  # pyright: ignore[reportPrivateUsage]


@dataclass
class Point:
    name: str
    hang: dict[str, int | None] = field(default_factory=dict)
    try_false: bool = False  # every pg_try_advisory_lock answers False (lock held elsewhere)
    nested: bool = False  # buyer lock, then an order lock on the same session
    stall_connect: bool = False
    hold_slots: bool = False
    busy: bool = True  # False: the body's result is returned (release points)
    terminates: bool = True


POINTS = [
    Point("slot_acquire", hold_slots=True, terminates=False),
    Point("connect", stall_connect=True, terminates=False),
    Point("try_lock", hang={"try": 1}),
    Point("commit", hang={"commit": 1}),
    Point("close_between_retries", hang={"close": None}, try_false=True),
    Point("nested_attempt", hang={"try": 2}, nested=True),
    Point("unlock_execute", hang={"unlock": 1}, busy=False),
    Point("commit_after_unlock", hang={"commit": 2}, busy=False),
    Point("final_close", hang={"close": None}, busy=False),
    Point("nested_unlock", hang={"unlock": 1}, nested=True, busy=False),
]


def _engine(point: Point) -> HangEngine:
    def make(_n: int) -> HangConn:
        return HangConn(point.hang, try_result=lambda _p: not point.try_false)

    return HangEngine(make, stall_connect=point.stall_connect)


@pytest.mark.parametrize("point", POINTS, ids=lambda p: p.name)
async def test_no_await_on_a_lock_connection_is_unbounded(
    point: Point, monkeypatch: pytest.MonkeyPatch
) -> None:
    margin = _const("LOCK_GIVE_UP_MARGIN")
    _const("LOCK_RELEASE_TIMEOUT")
    monkeypatch.setattr(_mod(), "LOCK_RELEASE_TIMEOUT", RELEASE)
    engine = _engine(point)
    store = _store(engine)
    held: list[None] = []
    if point.hold_slots:
        for _ in range(_mod().LOCK_CONNECTIONS):
            await store._lock_slots.acquire()  # pyright: ignore[reportPrivateUsage]
            held.append(None)
    start_slots = _slots(store)
    state: dict[str, Any] = {"entered": False, "outcome": None, "ended": 0.0}

    async def run() -> None:
        try:
            async with store.entity_lock("buyer", "B-1"):
                if point.nested:
                    async with store.entity_lock("sale.order", "SO-1"):
                        state["entered"] = True
                else:
                    state["entered"] = True
                state["ended"] = time.monotonic()
        except Conflict as exc:
            state["outcome"] = exc

    started = time.monotonic()
    await _bounded(run(), LOCK_WAIT + margin + 2 * RELEASE + 1, point.name)
    entered, outcome, ended_body = state["entered"], state["outcome"], state["ended"]
    elapsed = time.monotonic() - started
    if point.busy:
        assert isinstance(outcome, Conflict), "expected a retryable busy"
        assert outcome.retryable is True and "busy" in str(outcome)
        assert not entered, "the body must not run"
        assert elapsed < LOCK_WAIT + margin + SLACK
    else:
        assert outcome is None and entered, "the write's result is still returned"
        factor = 2 if point.nested else 1
        assert time.monotonic() - ended_body < factor * RELEASE + SLACK
    assert _slots(store) == start_slots
    for conn in engine.conns:
        if point.terminates:
            assert conn.terminated >= 1, "the hung raw connection must be terminated"
        assert conn.invalidate_calls == 0, "invalidate() is not awaited on the give-up path"
    if not point.terminates:
        assert all(c.terminated == 0 for c in engine.conns)
    if point.hold_slots:
        assert engine.connects == 0
    for _ in held:
        store._lock_slots.release()  # pyright: ignore[reportPrivateUsage]
    # nothing was written: the main engine was never used (begin_write / jti / idempotency row)
    assert store._engine.pool.checkedout() == 0  # pyright: ignore[reportPrivateUsage]


async def test_one_budget_buyer_obtained_late_leaves_the_order_lock_what_is_left() -> None:
    """Buyer lock answers after 70% of lock_wait; the order lock is held elsewhere: busy at
    ~lock_wait in total, not at 1.7x (a fresh wait for the order lock). A longer lock_wait than
    the other tests gives the timing slack room on shared CI runners while 1.0x and 1.7x stay
    apart (slack 0.3x lock_wait; owner: finding 5, timing tolerance only)."""
    margin = _const("LOCK_GIVE_UP_MARGIN")
    wait = 1.5

    def make(_n: int) -> HangConn:
        return HangConn(
            try_result=lambda p: p["t"] == "mcp:buyer",
            try_delay=lambda p: 0.7 * wait if p["t"] == "mcp:buyer" else 0.0,
        )

    engine = HangEngine(make)
    store = _store(engine)
    store._lock_wait = wait  # pyright: ignore[reportPrivateUsage]

    async def run() -> None:
        async with store.entity_lock("buyer", "B-1"):
            async with store.entity_lock("sale.order", "SO-1"):
                pytest.fail("the order lock is held elsewhere")

    started = time.monotonic()
    with pytest.raises(Conflict) as exc:
        await _bounded(run(), wait + margin + 2, "one budget")
    elapsed = time.monotonic() - started
    assert exc.value.retryable is True and "busy" in str(exc.value)
    assert 0.9 * wait <= elapsed < 1.3 * wait, f"busy after {elapsed:.2f}s"
    assert _slots(store) == _mod().LOCK_CONNECTIONS


async def test_a_nested_attempt_on_a_session_that_is_broken_is_busy_at_once() -> None:
    """The first nested attempt hangs (session marked broken); another nested attempt is busy
    immediately, without a statement on the connection."""
    margin = _const("LOCK_GIVE_UP_MARGIN")
    engine = HangEngine(lambda _n: HangConn({"try": 2}))
    store = _store(engine)

    async def run() -> None:
        async with store.entity_lock("buyer", "B-1"):
            with pytest.raises(Conflict):
                async with store.entity_lock("sale.order", "SO-1"):
                    pytest.fail("must not be acquired")
            conn = engine.conns[0]
            executes = conn.executes
            started = time.monotonic()
            with pytest.raises(Conflict) as exc:
                async with store.entity_lock("sale.order", "SO-2"):
                    pytest.fail("must not be acquired")
            assert time.monotonic() - started < 0.05
            assert exc.value.retryable is True and "busy" in str(exc.value)
            assert conn.executes == executes

    await _bounded(run(), LOCK_WAIT + margin + 2, "broken session")
    assert engine.conns[0].terminated >= 1
    assert _slots(store) == _mod().LOCK_CONNECTIONS


async def test_a_session_marked_broken_refuses_nested_locks_immediately_with_budget_left() -> None:
    """Isolates the flag from the deadline: the budget is untouched, the session is broken."""
    margin = _const("LOCK_GIVE_UP_MARGIN")
    engine = HangEngine()
    store = _store(engine)
    store._lock_wait = 5.0  # pyright: ignore[reportPrivateUsage]

    async def run() -> None:
        async with store.entity_lock("buyer", "B-1"):
            session = store._held.get()  # pyright: ignore[reportPrivateUsage]
            assert session is not None
            session.broken = True
            conn = engine.conns[0]
            executes = conn.executes
            started = time.monotonic()
            with pytest.raises(Conflict) as exc:
                async with store.entity_lock("sale.order", "SO-1"):
                    pytest.fail("must not be acquired")
            assert time.monotonic() - started < 0.05
            assert exc.value.retryable is True and "busy" in str(exc.value)
            assert conn.executes == executes

    await _bounded(run(), margin + 3, "broken session (flag)")
