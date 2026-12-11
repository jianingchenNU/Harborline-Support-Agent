"""FastAPI application factory with ops endpoints (/healthz, /readyz, /metrics)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, generate_latest
from starlette.routing import Route

from api.readiness import (
    ReadinessCheck,
    database_check,
    odoo_key_check,
    run_checks,
    valkey_check,
)
from common.config import Settings, get_settings
from common.db import create_engine


def create_app(
    settings: Settings | None = None,
    *,
    checks: Mapping[str, ReadinessCheck] | None = None,
) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        engine = getattr(app.state, "engine", None)
        if engine is not None:
            await engine.dispose()

    app = FastAPI(title="Harborline Support Agent API", version="0.0.0", lifespan=lifespan)
    if checks is not None:
        ready_checks = dict(checks)
    else:
        engine = create_engine(settings.database_url.get_secret_value())
        app.state.engine = engine  # disposed on shutdown (lifespan)
        ready_checks = {
            "database": database_check(engine),
            "valkey": valkey_check(settings.valkey_url.get_secret_value()),
        }
        if settings.erp_adapter == "odoo":
            ready_checks["odoo_api_key"] = odoo_key_check(settings.odoo_api_key_expires_file)
    registry = CollectorRegistry()
    requests_total = Counter(
        "http_requests_total",
        "HTTP requests by method, route template and status.",
        ["method", "path", "status"],
        registry=registry,
    )

    @app.middleware("http")
    async def _count_requests(  # pyright: ignore[reportUnusedFunction]
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        route = request.scope.get("route")
        path = route.path if isinstance(route, Route) else "unmatched"
        requests_total.labels(request.method, path, str(response.status_code)).inc()
        return response

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        results = await run_checks(ready_checks)
        if any(v == "fail" for v in results.values()):
            status, code = "not_ready", 503
        elif any(v != "ok" for v in results.values()):
            status, code = "degraded", 200  # e.g. Odoo API key expiring soon
        else:
            status, code = "ready", 200
        return JSONResponse({"status": status, "checks": results}, status_code=code)

    @app.get("/metrics")
    async def metrics() -> Response:  # pyright: ignore[reportUnusedFunction]
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    return app
