"""Unit tests for the arq worker stub (M0.4). No network."""

from __future__ import annotations

import pytest
from arq.connections import RedisSettings

from common.config import get_settings
from worker.main import WorkerSettings, build_redis_settings, ping


async def test_ping_returns_pong() -> None:
    assert await ping({}) == "pong"


def test_worker_settings_registers_ping() -> None:
    assert ping in WorkerSettings.functions


def test_build_redis_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VALKEY_URL", "redis://:secret@example.test:6390/2")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@h/db")
    get_settings.cache_clear()
    try:
        rs = build_redis_settings()
        assert isinstance(rs, RedisSettings)
        assert rs.host == "example.test"
        assert rs.port == 6390
        assert rs.database == 2
        assert rs.password == "secret"
    finally:
        get_settings.cache_clear()


async def test_on_startup_puts_a_callable_pipeline_into_ctx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from worker.main import on_shutdown, on_startup

    monkeypatch.setenv("VALKEY_URL", "redis://:secret@example.test:6390/2")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@h/db")
    get_settings.cache_clear()
    ctx: dict[str, object] = {}
    try:
        await on_startup(ctx)
        assert callable(ctx["pipeline"])
        assert "session_factory" in ctx
    finally:
        await on_shutdown(ctx)
        get_settings.cache_clear()
