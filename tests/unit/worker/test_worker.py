"""Unit tests for the arq worker stub (M0.4). No network."""

from __future__ import annotations

from pathlib import Path

import pytest
from arq.connections import RedisSettings

from common.config import get_settings
from worker.main import WorkerSettings, build_redis_settings, ping

ENV_EXAMPLE = (Path(__file__).resolve().parents[3] / ".env.example").read_text("utf-8")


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
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Isolated from the repo .env (M5.4d, m5b-plan §9): the dev .env names
    APPROVAL_SIGNING_KEY_FILE for host-side tools and the worker refuses to start with it."""
    from worker.main import on_shutdown, on_startup

    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.delenv("APPROVAL_SIGNING_KEY_FILE", raising=False)
    # the pool opens lazily; the repo .env used to supply this address
    monkeypatch.setenv("CHECKPOINT_DATABASE_URL", "postgresql://u:p@127.0.0.1:1/db")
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


async def test_a_worker_given_the_dev_env_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard working as designed (m5b-plan §9, T-SEC-2): the repo .env (from .env.example)
    names the signing key for host-side tools; a worker that loads it must not start."""
    from worker.main import on_startup

    assert "\nAPPROVAL_SIGNING_KEY_FILE=" in ENV_EXAMPLE
    monkeypatch.setenv("APPROVAL_SIGNING_KEY_FILE", ".secrets/approval_signing_key.pem")
    monkeypatch.setenv("VALKEY_URL", "redis://:secret@example.test:6390/2")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@h/db")
    get_settings.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="APPROVAL_SIGNING_KEY_FILE"):
            await on_startup({})
    finally:
        get_settings.cache_clear()
