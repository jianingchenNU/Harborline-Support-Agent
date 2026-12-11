"""Readiness checks for /readyz (contracts/rest-api.md, Ops)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping

import structlog
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

ReadinessCheck = Callable[[], Awaitable[None]]

CHECK_TIMEOUT_S: float = 2.0


def database_check(engine: AsyncEngine) -> ReadinessCheck:
    async def check() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    return check


def valkey_check(url: str) -> ReadinessCheck:
    async def check() -> None:
        client = Redis.from_url(url)
        try:
            await client.ping()
        finally:
            await client.aclose()

    return check


async def _run_one(name: str, check: ReadinessCheck) -> str:
    try:
        # Read at call time so tests (and ops) can tune it.
        await asyncio.wait_for(check(), timeout=CHECK_TIMEOUT_S)
    except Exception as exc:
        # Any failure means "not ready". Log the exception type only: messages can carry
        # DSNs/credentials, and the HTTP response must not leak them either.
        structlog.get_logger("api.readiness").warning(
            "readiness.check_failed", check=name, error_type=type(exc).__name__
        )
        return "fail"
    return "ok"


async def run_checks(checks: Mapping[str, ReadinessCheck]) -> dict[str, str]:
    names = list(checks)
    results = await asyncio.gather(*(_run_one(n, checks[n]) for n in names))
    return dict(zip(names, results, strict=True))
