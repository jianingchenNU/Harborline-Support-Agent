"""FastAPI application factory: ops endpoints (/healthz, /readyz, /metrics), the inbound
email webhook (api.inbound) and approver authentication on the approval routes (api.auth)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import datetime

from arq.connections import RedisSettings
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, generate_latest
from starlette.routing import Route

from api.auth import PatAuthMiddleware, Unauthenticated, unauthenticated_response
from api.inbound import (
    ArqEnqueuer,
    GenericAdapter,
    InboundEmailAdapter,
    JobEnqueuer,
    SessionFactory,
    build_router,
)
from api.readiness import (
    ReadinessCheck,
    database_check,
    odoo_key_check,
    run_checks,
    valkey_check,
)
from common.config import Settings, get_settings
from common.db import create_engine, make_session_factory
from common.storage import ObjectStore, S3ObjectStore
from common.time import utcnow

MIN_WEBHOOK_SECRET_BYTES = 32


class StartupError(RuntimeError):
    """The configuration does not allow the API to start."""


def _webhook_secret(settings: Settings) -> str:
    """The webhook secret, or StartupError (the value itself is never part of the message)."""
    secret = settings.email_webhook_secret
    value = secret.get_secret_value() if secret is not None else ""
    if len(value.encode("utf-8")) < MIN_WEBHOOK_SECRET_BYTES:
        raise StartupError(
            f"EMAIL_WEBHOOK_SECRET must be set to at least {MIN_WEBHOOK_SECRET_BYTES} bytes; "
            "the API refuses to start without it"
        )
    return value


def create_app(
    settings: Settings | None = None,
    *,
    checks: Mapping[str, ReadinessCheck] | None = None,
    session_factory: SessionFactory | None = None,
    object_store: ObjectStore | None = None,
    enqueuer: JobEnqueuer | None = None,
    clock: Callable[[], datetime] | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    webhook_secret = _webhook_secret(settings)
    clock = clock or utcnow

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        own_enqueuer: ArqEnqueuer | None = getattr(app.state, "own_enqueuer", None)
        if own_enqueuer is not None:
            await own_enqueuer.aclose()
        for name in ("engine", "intake_engine"):
            engine = getattr(app.state, name, None)
            if engine is not None:
                await engine.dispose()

    app = FastAPI(title="Harborline Support Agent API", version="0.0.0", lifespan=lifespan)
    if checks is not None:
        engine = None
        ready_checks = dict(checks)
    else:
        engine = create_engine(settings.database_url.get_secret_value(), hide_parameters=True)
        app.state.engine = engine  # disposed on shutdown (lifespan)
        ready_checks = {
            "database": database_check(engine),
            "valkey": valkey_check(settings.valkey_url.get_secret_value()),
        }
        if settings.erp_adapter == "odoo":
            ready_checks["odoo_api_key"] = odoo_key_check(settings.odoo_api_key_expires_file)
    if session_factory is None:
        if engine is None:  # readiness checks were injected: the intake gets its own engine
            engine = create_engine(settings.database_url.get_secret_value(), hide_parameters=True)
            app.state.intake_engine = engine
        session_factory = make_session_factory(engine)
    if enqueuer is None:
        # The arq pool is opened on the first enqueue and closed on shutdown (lifespan).
        own = ArqEnqueuer(
            redis_settings=RedisSettings.from_dsn(settings.valkey_url.get_secret_value())
        )
        app.state.own_enqueuer = own
        enqueuer = own
    adapters: dict[str, InboundEmailAdapter] = {"generic": GenericAdapter(webhook_secret, clock)}
    app.include_router(
        build_router(
            adapters=adapters,
            session_factory=session_factory,
            object_store=object_store or S3ObjectStore.from_settings(settings),
            enqueuer=enqueuer,
            clock=clock,
            max_body_bytes=settings.email_max_body_bytes,
        )
    )
    # Approver authentication (M5.4a, m5b-plan §3.1): /v1/approvals and /v1/tickets need a
    # personal access token, checked before routing and body validation (401 for every cause).
    # The inbound webhook keeps its HMAC.
    app.add_middleware(PatAuthMiddleware, session_factory=session_factory, clock=clock)

    @app.exception_handler(Unauthenticated)
    async def _unauthenticated(  # pyright: ignore[reportUnusedFunction]
        _request: Request, _exc: Unauthenticated
    ) -> Response:
        return unauthenticated_response()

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
