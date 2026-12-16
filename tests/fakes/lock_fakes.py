"""A configurable fake of the lock engine / lock connection of `PgMcpStore`.

Each await point of a lock connection can be made to never return: connect, the n-th
pg_try_advisory_lock, the n-th pg_advisory_unlock, the n-th commit, close. A connection with any
hang configured is "poisoned": SQLAlchemy-level `invalidate()` and `close()` never return either,
so production code that awaits them on a give-up path hangs and is caught by the test bound.
The only way out is the driver-level terminate (no server round trip):
`(await conn.get_raw_connection()).driver_connection.terminate()`, a sync spy that never blocks.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any


class _Result:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar_one(self) -> Any:
        return self._value


TryResult = Callable[[dict[str, str]], bool]


class HangConn:
    """`hang` maps a point ("try", "unlock", "commit", "close") to the occurrence that never
    returns (1-based), or None for every occurrence."""

    def __init__(
        self,
        hang: dict[str, int | None] | None = None,
        *,
        try_result: TryResult | None = None,
        try_delay: Callable[[dict[str, str]], float] | None = None,
    ) -> None:
        self.hang = dict(hang or {})
        self.try_result = try_result or (lambda _p: True)
        self.try_delay = try_delay
        self.counts = {"try": 0, "unlock": 0, "commit": 0, "close": 0}
        self.executes = 0
        self.invalidate_calls = 0
        self.terminated = 0
        self.body_params: list[dict[str, str]] = []
        self._never = asyncio.Event()
        self.driver_connection = SimpleNamespace(terminate=self._terminate)

    def _terminate(self) -> None:
        self.terminated += 1

    def _hits(self, kind: str) -> bool:
        self.counts[kind] += 1
        if kind not in self.hang:
            return False
        want = self.hang[kind]
        return want is None or want == self.counts[kind]

    async def _stall(self) -> None:
        await self._never.wait()

    async def get_raw_connection(self) -> Any:
        return SimpleNamespace(driver_connection=self.driver_connection)

    async def execute(self, statement: Any, params: Any = None) -> _Result:
        self.executes += 1
        params = dict(params or {})
        if "pg_try_advisory_lock" in str(statement):
            if self._hits("try"):
                await self._stall()
            if self.try_delay is not None:
                await asyncio.sleep(self.try_delay(params))
            return _Result(self.try_result(params))
        if self._hits("unlock"):
            await self._stall()
        return _Result(True)

    async def commit(self) -> None:
        if self._hits("commit"):
            await self._stall()

    async def close(self) -> None:
        if self._hits("close") or self.hang:
            await self._stall()

    async def invalidate(self) -> None:
        self.invalidate_calls += 1
        if self.hang:
            await self._stall()


class HangEngine:
    def __init__(
        self,
        make_conn: Callable[[int], HangConn] | None = None,
        *,
        stall_connect: bool = False,
    ) -> None:
        self.make_conn = make_conn or (lambda _n: HangConn())
        self.stall_connect = stall_connect
        self.conns: list[HangConn] = []
        self.connects = 0
        self._never = asyncio.Event()

    async def connect(self) -> HangConn:
        self.connects += 1
        if self.stall_connect:
            await self._never.wait()
        conn = self.make_conn(len(self.conns))
        self.conns.append(conn)
        return conn

    async def dispose(self) -> None:  # pragma: no cover
        return None
