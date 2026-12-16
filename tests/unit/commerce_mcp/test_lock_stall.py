# ruff: noqa: PT012, SIM117, PT018
"""Round 3 finding 1: the lock wait bound holds when Postgres stalls.

The whole lock attempt (connect + pg_try_advisory_lock + commit) and nested lock attempts are
under the `lock_wait` deadline; on expiry the write fails with a retryable Conflict "busy", the
lock connection is terminated and the semaphore slot is released.

Private names patched: `PgMcpStore._lock_engine` (replaced by a fake whose `connect()` is an
awaitable), read: `PgMcpStore._lock_slots` (the semaphore), `commerce_mcp.store.LOCK_CONNECTIONS`.
No database is needed: the main engine is never connected."""

from __future__ import annotations

import asyncio
import functools
import importlib
import time
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from common.errors import Conflict

LOCK_WAIT = 0.5
MARGIN = 2.0


def bounded(fn: Any) -> Any:
    """Fail (not hang) when the code under test never gives up on a stalled connection."""

    @functools.wraps(fn)
    async def wrapper() -> None:
        try:
            async with asyncio.timeout(8):
                await fn()
        except TimeoutError:
            pytest.fail("the lock attempt did not give up within its lock_wait deadline")

    return wrapper


def _store_mod() -> Any:
    return importlib.import_module("commerce_mcp.store")


class _Result:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar_one(self) -> Any:
        return self._value


class FakeLockConn:
    """A lock connection. `stall_on_try` = the n-th pg_try_advisory_lock never returns;
    `stall_on_commit` = the n-th commit never returns."""

    def __init__(
        self, *, stall_on_try: int | None = None, stall_on_commit: int | None = None
    ) -> None:
        self.stall_on_try = stall_on_try
        self.stall_on_commit = stall_on_commit
        self.tries = 0
        self.commits = 0
        self.unlocks = 0
        self.closed = 0
        self.invalidated = 0
        self.cancelled = 0
        self.terminated = 0
        self.driver_connection = SimpleNamespace(terminate=self._terminate)
        self._never = asyncio.Event()

    def _terminate(self) -> None:
        self.terminated += 1

    async def get_raw_connection(self) -> Any:
        return SimpleNamespace(driver_connection=self.driver_connection)

    async def _stall(self) -> None:
        try:
            await self._never.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise

    async def execute(self, statement: Any, params: Any = None) -> _Result:
        sql = str(statement)
        if "pg_try_advisory_lock" in sql:
            self.tries += 1
            if self.stall_on_try == self.tries:
                await self._stall()
            return _Result(True)
        self.unlocks += 1
        return _Result(True)

    async def commit(self) -> None:
        self.commits += 1
        if self.stall_on_commit == self.commits:
            await self._stall()

    async def close(self) -> None:
        self.closed += 1

    async def invalidate(self) -> None:
        self.invalidated += 1


class FakeLockEngine:
    def __init__(
        self,
        conns: list[FakeLockConn] | None = None,
        *,
        stall_connect: bool = False,
    ) -> None:
        self.conns = conns if conns is not None else []
        self.stall_connect = stall_connect
        self.connects = 0
        self.connect_cancelled = 0
        self._never = asyncio.Event()

    async def connect(self) -> FakeLockConn:
        self.connects += 1
        if self.stall_connect:
            try:
                await self._never.wait()
            except asyncio.CancelledError:
                self.connect_cancelled += 1
                raise
        conn = FakeLockConn()
        self.conns.append(conn)
        return conn

    async def dispose(self) -> None:  # pragma: no cover
        return None


def _make_store(engine: Any) -> Any:
    main = create_async_engine("postgresql+asyncpg://nobody:nopw@127.0.0.1:1/none")
    store = _store_mod().PgMcpStore(main, lock_wait=LOCK_WAIT)
    store._lock_engine = engine  # pyright: ignore[reportPrivateUsage]
    return store


def _slots_free(store: Any) -> bool:
    return store._lock_slots._value == _store_mod().LOCK_CONNECTIONS  # pyright: ignore


async def _expect_busy(store: Any, *names: tuple[str, str]) -> float:
    started = time.monotonic()
    with pytest.raises(Conflict) as exc:
        async with store.entity_lock(*names[0]):
            pytest.fail("the lock must not be acquired")
    elapsed = time.monotonic() - started
    assert exc.value.retryable is True
    assert "busy" in str(exc.value)
    return elapsed


@bounded
async def test_a_connect_that_never_answers_is_a_retryable_busy_within_the_wait() -> None:
    engine = FakeLockEngine(stall_connect=True)
    store = _make_store(engine)
    elapsed = await _expect_busy(store, ("sale.order", "SO-1"))
    assert LOCK_WAIT * 0.8 <= elapsed < MARGIN
    assert engine.connect_cancelled == 1  # the stalled connect attempt was abandoned
    assert _slots_free(store)


@bounded
async def test_a_try_lock_that_never_returns_closes_the_connection_and_frees_the_slot() -> None:
    engine = FakeLockEngine()
    store = _make_store(engine)
    real_connect = engine.connect

    async def connect() -> FakeLockConn:
        conn = await real_connect()
        conn.stall_on_try = 1
        return conn

    engine.connect = connect  # type: ignore[method-assign]
    elapsed = await _expect_busy(store, ("sale.order", "SO-1"))
    assert elapsed < MARGIN
    (conn,) = engine.conns
    assert conn.cancelled == 1
    # lock invariant: the raw connection is terminated (ends the session and any lock on it),
    # without SQLAlchemy's graceful invalidate/close round trip
    assert conn.terminated >= 1 and conn.invalidated == 0
    assert _slots_free(store)


@bounded
async def test_a_commit_that_never_returns_is_busy_and_closes_the_connection() -> None:
    engine = FakeLockEngine()
    store = _make_store(engine)
    real_connect = engine.connect

    async def connect() -> FakeLockConn:
        conn = await real_connect()
        conn.stall_on_commit = 1
        return conn

    engine.connect = connect  # type: ignore[method-assign]
    elapsed = await _expect_busy(store, ("sale.order", "SO-1"))
    assert elapsed < MARGIN
    assert engine.conns[0].terminated >= 1 and engine.conns[0].invalidated == 0
    assert _slots_free(store)


@bounded
async def test_repeated_stalls_do_not_exhaust_the_semaphore() -> None:
    mod = _store_mod()
    engine = FakeLockEngine(stall_connect=True)
    store = _make_store(engine)
    store._lock_wait = 0.05  # pyright: ignore[reportPrivateUsage]
    for _ in range(mod.LOCK_CONNECTIONS + 4):
        await _expect_busy(store, ("sale.order", "SO-1"))
    assert _slots_free(store)
    # a healthy path works afterwards
    engine.stall_connect = False
    store._lock_wait = 5.0  # pyright: ignore[reportPrivateUsage]
    async with store.entity_lock("sale.order", "SO-1"):
        pass
    assert _slots_free(store)
    assert engine.conns[-1].closed == 1
    assert engine.conns[-1].unlocks == 1


@bounded
async def test_a_nested_order_lock_that_stalls_is_busy_and_releases_the_buyer_lock() -> None:
    engine = FakeLockEngine()
    store = _make_store(engine)
    real_connect = engine.connect

    async def connect() -> FakeLockConn:
        conn = await real_connect()
        conn.stall_on_try = 2  # the buyer lock (1st try) works, the order lock (2nd) stalls
        return conn

    engine.connect = connect  # type: ignore[method-assign]
    started = time.monotonic()
    with pytest.raises(Conflict) as exc:
        async with store.entity_lock("buyer", "B-1"):
            async with store.entity_lock("sale.order", "SO-1"):
                pytest.fail("the order lock must not be acquired")
    assert time.monotonic() - started < MARGIN
    assert exc.value.retryable is True and "busy" in str(exc.value)
    (conn,) = engine.conns
    assert conn.cancelled == 1
    assert conn.terminated >= 1 and conn.invalidated == 0  # buyer lock released with the session
    assert _slots_free(store)
    # the store is usable again
    engine.connect = real_connect  # type: ignore[method-assign]
    async with store.entity_lock("buyer", "B-1"):
        pass
    assert _slots_free(store)


async def test_the_lock_engine_gets_a_connect_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default lock engine is created with a connect timeout (asyncpg `timeout`, seconds).
    Patched: `commerce_mcp.store.create_async_engine` (spy, forwards to the real one)."""
    mod = _store_mod()
    seen: list[dict[str, Any]] = []
    real = mod.create_async_engine

    def spy(url: Any, **kwargs: Any) -> Any:
        seen.append(kwargs)
        return real(url, **kwargs)

    monkeypatch.setattr(mod, "create_async_engine", spy)
    main = create_async_engine("postgresql+asyncpg://nobody:nopw@127.0.0.1:1/none")
    store = mod.PgMcpStore(main, lock_wait=LOCK_WAIT)
    (kwargs,) = seen
    timeout = kwargs["connect_args"].get("timeout")
    assert timeout is not None and 0 < float(timeout) <= 10.0
    await store.aclose()
    await main.dispose()
