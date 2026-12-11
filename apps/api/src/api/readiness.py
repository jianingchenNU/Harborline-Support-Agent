"""Readiness checks for /readyz (contracts/rest-api.md, Ops)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timedelta
from pathlib import Path

import structlog
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from common.time import ensure_utc, utcnow

# A check returns None when ok, a degraded status string (e.g. "expiring"), or raises (fail).
ReadinessCheck = Callable[[], Awaitable[str | None]]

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


def odoo_key_check(
    expires_file: Path,
    *,
    now: Callable[[], datetime] = utcnow,
    warn_days: int = 14,
) -> ReadinessCheck:
    """Odoo integration-user API key expiry (owner decision, M1.3).

    Missing/unreadable/expired → fail; expires within `warn_days` → "expiring" (degraded).
    Rotate with `make odoo-bootstrap`.
    """

    async def check() -> str | None:
        raw = (await asyncio.to_thread(expires_file.read_text, encoding="utf-8")).strip()
        expires = ensure_utc(datetime.fromisoformat(raw.replace("Z", "+00:00")))
        current = now()
        if expires <= current:
            raise RuntimeError("Odoo API key expired")
        if expires - current < timedelta(days=warn_days):
            return "expiring"
        return None

    return check


async def _run_one(name: str, check: ReadinessCheck) -> str:
    try:
        # Read at call time so tests (and ops) can tune it.
        status = await asyncio.wait_for(check(), timeout=CHECK_TIMEOUT_S)
    except Exception as exc:
        # Any failure means "not ready". Log the exception type only: messages can carry
        # DSNs/credentials, and the HTTP response must not leak them either.
        structlog.get_logger("api.readiness").warning(
            "readiness.check_failed", check=name, error_type=type(exc).__name__
        )
        return "fail"
    if status is not None and status != "ok":
        structlog.get_logger("api.readiness").warning(
            "readiness.check_degraded", check=name, status=status
        )
        return status
    return "ok"


async def run_checks(checks: Mapping[str, ReadinessCheck]) -> dict[str, str]:
    names = list(checks)
    results = await asyncio.gather(*(_run_one(n, checks[n]) for n in names))
    return dict(zip(names, results, strict=True))
