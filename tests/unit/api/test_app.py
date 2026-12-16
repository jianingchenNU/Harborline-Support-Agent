"""Unit tests for the ops endpoints (M0.4). No network."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import httpx
import pytest
from structlog.testing import capture_logs

from api import readiness
from api.app import create_app
from api.readiness import ReadinessCheck, database_check, valkey_check
from common.config import Settings

SETTINGS = Settings(
    _env_file=None,  # pyright: ignore[reportCallIssue]
    database_url="postgresql+asyncpg://u:p@h/db",
    valkey_url="redis://h:6379/1",
    email_webhook_secret="unit-test-webhook-secret-0123456789",  # the API refuses to start without
)


async def _ok() -> None:
    return None


async def _boom() -> None:
    raise RuntimeError("password=hunter2 leaked")


async def _slow() -> None:
    await asyncio.sleep(5)


def _client(checks: dict[str, ReadinessCheck]) -> httpx.AsyncClient:
    app = create_app(SETTINGS, checks=checks)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.fixture
async def ok_client() -> AsyncIterator[httpx.AsyncClient]:
    async with _client({"database": _ok, "valkey": _ok}) as c:
        yield c


async def test_healthz(ok_client: httpx.AsyncClient) -> None:
    r = await ok_client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


async def test_healthz_never_runs_checks() -> None:
    calls: list[str] = []

    async def spy() -> None:
        calls.append("x")

    async with _client({"database": spy}) as c:
        assert (await c.get("/healthz")).status_code == 200
    assert calls == []


async def test_readyz_all_ok(ok_client: httpx.AsyncClient) -> None:
    r = await ok_client.get("/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ready", "checks": {"database": "ok", "valkey": "ok"}}


async def test_readyz_empty_checks() -> None:
    async with _client({}) as c:
        r = await c.get("/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ready", "checks": {}}


async def test_readyz_failing_check_hides_exception() -> None:
    async with _client({"database": _boom, "valkey": _ok}) as c:
        r = await c.get("/readyz")
    assert r.status_code == 503
    assert r.json() == {"status": "not_ready", "checks": {"database": "fail", "valkey": "ok"}}
    assert "hunter2" not in r.text


async def test_readyz_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readiness, "CHECK_TIMEOUT_S", 0.05)
    async with _client({"database": _ok, "valkey": _slow}) as c:
        r = await c.get("/readyz")
    assert r.status_code == 503
    assert r.json() == {"status": "not_ready", "checks": {"database": "ok", "valkey": "fail"}}


async def test_readyz_checks_run_concurrently(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readiness, "CHECK_TIMEOUT_S", 1.0)
    started = asyncio.Event()
    both = asyncio.Event()
    count = 0

    async def rendezvous() -> None:
        nonlocal count
        count += 1
        if count == 2:
            both.set()
        started.set()
        # Only completes if the other check has started while this one is waiting.
        await asyncio.wait_for(both.wait(), timeout=0.5)

    async with _client({"database": rendezvous, "valkey": rendezvous}) as c:
        r = await c.get("/readyz")
    assert r.status_code == 200


def test_default_timeout_value() -> None:
    assert readiness.CHECK_TIMEOUT_S == 2.0


async def test_metrics_after_request(ok_client: httpx.AsyncClient) -> None:
    await ok_client.get("/healthz")
    await ok_client.get("/does-not-exist")
    r = await ok_client.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    body = r.text
    assert "http_requests_total" in body
    lines = [ln for ln in body.splitlines() if ln.startswith("http_requests_total{")]
    assert any(
        'method="GET"' in ln and 'path="/healthz"' in ln and 'status="200"' in ln for ln in lines
    )
    assert any('path="unmatched"' in ln and 'status="404"' in ln for ln in lines)


async def test_metrics_registries_are_per_app() -> None:
    async with _client({}) as a, _client({}) as b:
        await a.get("/healthz")
        body_b = (await b.get("/metrics")).text
    assert 'path="/healthz"' not in body_b


def test_ops_routes_not_under_v1() -> None:
    app = create_app(SETTINGS, checks={})
    paths = {getattr(r, "path", "") for r in app.routes}
    assert {"/healthz", "/readyz", "/metrics"} <= paths
    assert not any(p.startswith("/v1") for p in {"/healthz", "/readyz", "/metrics"})


def test_check_factories_return_callables() -> None:
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine("postgresql+asyncpg://u:p@h/db")
    assert callable(database_check(engine))
    assert callable(valkey_check("redis://h:6379/1"))


# --- M0.7: readiness logging and engine disposal -------------------------------------------
async def test_failed_check_logs_type_not_message() -> None:
    with capture_logs() as logs:
        async with _client({"database": _boom, "valkey": _ok}) as c:
            await c.get("/readyz")
    failed = [e for e in logs if e["event"] == "readiness.check_failed"]
    assert len(failed) == 1
    assert failed[0]["log_level"] == "warning"
    assert failed[0]["check"] == "database"
    assert failed[0]["error_type"] == "RuntimeError"
    assert "hunter2" not in repr(logs)


async def test_timed_out_check_logs_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readiness, "CHECK_TIMEOUT_S", 0.05)
    with capture_logs() as logs:
        async with _client({"valkey": _slow}) as c:
            await c.get("/readyz")
    failed = [e for e in logs if e["event"] == "readiness.check_failed"]
    assert [(e["check"], e["error_type"]) for e in failed] == [("valkey", "TimeoutError")]


async def test_ok_checks_log_nothing() -> None:
    with capture_logs() as logs:
        async with _client({"database": _ok}) as c:
            await c.get("/readyz")
    assert not [e for e in logs if e["event"] == "readiness.check_failed"]


class _StubEngine:
    def __init__(self) -> None:
        self.disposed = 0

    async def dispose(self) -> None:
        self.disposed += 1


async def test_default_checks_engine_disposed_on_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    from api import app as app_module

    stub = _StubEngine()
    monkeypatch.setattr(app_module, "create_engine", lambda *_a, **_k: stub)
    app = create_app(SETTINGS)
    assert app.state.engine is stub
    async with app.router.lifespan_context(app):
        assert stub.disposed == 0
    assert stub.disposed == 1


def test_explicit_checks_create_no_engine() -> None:
    app = create_app(SETTINGS, checks={})
    assert not hasattr(app.state, "engine")
