"""Unit tests for the Odoo API-key readiness check and degraded /readyz (M1.3)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from structlog.testing import capture_logs

from api.app import create_app
from api.readiness import ReadinessCheck, odoo_key_check
from common.config import Settings

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def _now() -> datetime:
    return NOW


def _file(tmp_path: Path, content: str) -> Path:
    p = tmp_path / "odoo_api_key.expires"
    p.write_text(content + "\n")
    return p


# --- odoo_key_check -------------------------------------------------------------------------
async def test_missing_file_fails(tmp_path: Path) -> None:
    check = odoo_key_check(tmp_path / "nope.expires", now=_now)
    with pytest.raises(Exception):  # noqa: B017, PT011
        await check()


@pytest.mark.parametrize("content", ["garbage", "", "2026-13-99", "tomorrow"])
async def test_unparseable_fails(tmp_path: Path, content: str) -> None:
    check = odoo_key_check(_file(tmp_path, content), now=_now)
    with pytest.raises(Exception):  # noqa: B017, PT011
        await check()


@pytest.mark.parametrize("delta", [timedelta(0), timedelta(seconds=-1), timedelta(days=-30)])
async def test_expired_fails(tmp_path: Path, delta: timedelta) -> None:
    check = odoo_key_check(_file(tmp_path, (NOW + delta).isoformat()), now=_now)
    with pytest.raises(Exception):  # noqa: B017, PT011
        await check()


@pytest.mark.parametrize(
    "delta", [timedelta(seconds=1), timedelta(days=1), timedelta(days=13, hours=23)]
)
async def test_expiring_soon(tmp_path: Path, delta: timedelta) -> None:
    check = odoo_key_check(_file(tmp_path, (NOW + delta).isoformat()), now=_now)
    assert await check() == "expiring"


@pytest.mark.parametrize(
    "delta", [timedelta(days=14), timedelta(days=14, seconds=1), timedelta(days=90)]
)
async def test_far_future_ok(tmp_path: Path, delta: timedelta) -> None:
    check = odoo_key_check(_file(tmp_path, (NOW + delta).isoformat()), now=_now)
    assert await check() is None


async def test_warn_days_configurable(tmp_path: Path) -> None:
    f = _file(tmp_path, (NOW + timedelta(days=20)).isoformat())
    assert await odoo_key_check(f, now=_now, warn_days=30)() == "expiring"
    assert await odoo_key_check(f, now=_now, warn_days=7)() is None


async def test_z_suffix_and_trailing_whitespace(tmp_path: Path) -> None:
    f = _file(tmp_path, "2030-01-01T00:00:00Z  ")
    assert await odoo_key_check(f, now=_now)() is None


def test_default_now_is_common_time_utcnow() -> None:
    import inspect

    from common.time import utcnow

    param = inspect.signature(odoo_key_check).parameters["now"]
    assert param.default is utcnow
    assert inspect.signature(odoo_key_check).parameters["warn_days"].default == 14


# --- /readyz status mapping -----------------------------------------------------------------
async def _ok() -> None:
    return None


async def _degraded() -> str:
    return "expiring"


async def _boom() -> None:
    raise RuntimeError("nope")


_SETTINGS = Settings(
    _env_file=None,  # pyright: ignore[reportCallIssue]
    database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db",
    valkey_url="redis://h:6379/1",
    email_webhook_secret="unit-test-webhook-secret-0123456789",  # the API refuses to start without
)


async def _readyz(checks: dict[str, ReadinessCheck]) -> httpx.Response:
    app = create_app(_SETTINGS, checks=checks)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        return await c.get("/readyz")


async def test_readyz_degraded_is_200() -> None:
    r = await _readyz({"database": _ok, "odoo_api_key": _degraded})
    assert r.status_code == 200
    assert r.json() == {
        "status": "degraded",
        "checks": {"database": "ok", "odoo_api_key": "expiring"},
    }


async def test_readyz_fail_beats_degraded() -> None:
    r = await _readyz({"a": _degraded, "b": _boom, "c": _ok})
    assert r.status_code == 503
    assert r.json() == {
        "status": "not_ready",
        "checks": {"a": "expiring", "b": "fail", "c": "ok"},
    }


async def test_readyz_all_ok_still_ready() -> None:
    r = await _readyz({"a": _ok})
    assert r.status_code == 200
    assert r.json()["status"] == "ready"


async def test_degraded_logged() -> None:
    with capture_logs() as logs:
        await _readyz({"odoo_api_key": _degraded, "database": _ok})
    ev = [e for e in logs if e["event"] == "readiness.check_degraded"]
    assert len(ev) == 1
    assert ev[0]["log_level"] == "warning"
    assert ev[0]["check"] == "odoo_api_key"
    assert ev[0]["status"] == "expiring"
    assert not [e for e in logs if e["event"] == "readiness.check_failed"]


# --- create_app default checks --------------------------------------------------------------
def _settings(tmp_path: Path, adapter: str) -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db",
        valkey_url="redis://h:6379/1",
        email_webhook_secret="unit-test-webhook-secret-0123456789",
        erp_adapter=adapter,  # pyright: ignore[reportArgumentType]
        odoo_api_key_file=tmp_path / "odoo_api_key",
    )


async def _check_names(app: object) -> set[str]:
    # Observe the default checks through /readyz output (all will fail/ok; names are what matter).
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # pyright: ignore[reportArgumentType]
        base_url="http://test",
    ) as c:
        return set((await c.get("/readyz")).json()["checks"])


async def test_create_app_odoo_adds_key_check(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path, "odoo"))
    names = await _check_names(app)
    assert "odoo_api_key" in names
    assert {"database", "valkey"} <= names


async def test_create_app_odoo_key_check_fails_without_file(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path, "odoo"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"]["odoo_api_key"] == "fail"


async def test_create_app_odoo_key_check_uses_expires_file(tmp_path: Path) -> None:
    s = _settings(tmp_path, "odoo")
    s.odoo_api_key_expires_file.write_text("2999-01-01T00:00:00+00:00\n")
    app = create_app(s)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.get("/readyz")
    assert r.json()["checks"]["odoo_api_key"] == "ok"


async def test_create_app_fake_has_no_key_check(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path, "fake"))
    assert "odoo_api_key" not in await _check_names(app)


async def test_explicit_checks_replace_defaults(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path, "odoo"), checks={"x": _ok})
    assert await _check_names(app) == {"x"}
