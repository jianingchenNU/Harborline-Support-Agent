"""FastAPI application factory: ops endpoints (/healthz, /readyz, /metrics), the inbound
email webhook (api.inbound), approver authentication (api.auth), the console sign-in and its
sessions (api.sessions), the release and discard of held replies (api.replies) and the approval
API (api.approvals: queue, detail, decision, takeover, token minting)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import datetime

from arq.connections import RedisSettings
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from langchain_core.language_models import BaseChatModel
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, generate_latest
from starlette.routing import Route

from agent.drafting.guard_model import ROLE as GUARD_ROLE
from agent.drafting.guard_model import reply_text_guard
from agent.drafting.text_check import job_guard
from agent.llm.router import ModelRouter, build_runtime_router
from api import draft_requests, live_demo, public_demo, replies, sender_checks, sessions
from api.approvals import minting
from api.approvals import routes as approval_routes
from api.approvals.service import REPLY_GUARD_TIMEOUT_S, ReplyGuard
from api.auth import PatAuthMiddleware, Unauthenticated, unauthenticated_response
from api.console import routes as console_routes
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
from common.clock import resolve_clock
from common.config import Settings, get_settings
from common.db import create_engine, make_session_factory
from common.logging import get_logger
from common.storage import ObjectStore, S3ObjectStore
from common.time import utcnow

MIN_WEBHOOK_SECRET_BYTES = 32
TOKEN_PURGE_SECONDS = 60.0
_log = get_logger(__name__)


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


def _signing_key(settings: Settings, *, required: bool) -> minting.SigningKey | None:
    """The approval signing key (m5b-plan §3.5). With `required` (the process entry point,
    `api.asgi`) an unset, unreadable or non-Ed25519 key is a `StartupError` that names the
    variable only: no key material, no path content, no chained cause, nothing logged. Without
    it (tests that build an app with no key) minting fails closed instead (500 `mint_failed`)."""
    path = settings.approval_signing_key_file
    if path is None:
        if required:
            raise StartupError(
                "APPROVAL_SIGNING_KEY_FILE must name a readable Ed25519 PEM key; "
                "the API refuses to start without it"
            )
        return None
    key: minting.SigningKey | None = None
    try:
        key = minting.load_signing_key(path)
    except ValueError as err:
        if not required:
            _log.warning("api.approval_signing_key_unavailable", error_type=type(err).__name__)
    if key is None and required:
        raise StartupError(
            "APPROVAL_SIGNING_KEY_FILE does not name a readable Ed25519 PEM key; "
            "the API refuses to start"
        )
    return key


TEXT_CHECK_WAIT_S = 25.0  # less than REPLY_GUARD_TIMEOUT_S


def default_reply_guard(settings: Settings) -> ReplyGuard:
    """M6.2b change F: the advisory Haiku check of an approver's text, on the model router's
    "fast" role as the worker builds it (`MODEL_MODE`: `unavailable`, or `replay` without the
    cassette directory or the recorded answer, gives no answer). The router is built on the
    first call and kept; any failure (no router, no model, no cassette, an outage, a timeout)
    raises, which the decision API records as one advisory `guard_unavailable` finding: never
    a block."""
    routers: list[ModelRouter] = []

    def fast_model() -> BaseChatModel:
        if not routers:
            routers.append(build_runtime_router(settings, cassette_root=settings.cassette_dir))
        return routers[0].get(GUARD_ROLE)

    return reply_text_guard(fast_model, timeout_s=REPLY_GUARD_TIMEOUT_S)


async def _purge_loop(session_factory: SessionFactory) -> None:
    while True:
        await asyncio.sleep(TOKEN_PURGE_SECONDS)
        await approval_routes.purge_tokens(session_factory)


def create_app(
    settings: Settings | None = None,
    *,
    checks: Mapping[str, ReadinessCheck] | None = None,
    session_factory: SessionFactory | None = None,
    object_store: ObjectStore | None = None,
    enqueuer: JobEnqueuer | None = None,
    clock: Callable[[], datetime] | None = None,
    require_signing_key: bool = False,
    reply_guard: ReplyGuard | None = None,
    session_clock: Callable[[], datetime] | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    # M6.4: the service clock; a fixed demo clock (common.clock) only with replay models and the
    # fake ERP, refused otherwise (common.clock); a clock given by a test takes precedence
    service_clock = resolve_clock(
        settings.fixed_now,
        model_mode=settings.model_mode,
        erp_adapter=settings.erp_adapter,
        offset_seconds=settings.clock_offset_seconds,
        database=settings.database,
    )
    clock = clock or service_clock
    # M7.B4: console sessions live on the real clock, also when the service clock stands (demo)
    session_clock = session_clock or utcnow
    webhook_secret = _webhook_secret(settings)

    signing_key = _signing_key(settings, required=require_signing_key)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        purge = asyncio.create_task(_purge_loop(app.state.session_factory))
        try:
            yield
        finally:
            purge.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await purge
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
        session_factory = make_session_factory(engine, clock=clock)
    app.state.session_factory = session_factory  # the token purge of the lifespan (§2.6)
    if enqueuer is None:
        # The arq pool is opened on the first enqueue and closed on shutdown (lifespan).
        own = ArqEnqueuer(
            redis_settings=RedisSettings.from_dsn(settings.valkey_url.get_secret_value())
        )
        app.state.own_enqueuer = own
        enqueuer = own
    object_store = object_store or S3ObjectStore.from_settings(settings)
    adapters: dict[str, InboundEmailAdapter] = {"generic": GenericAdapter(webhook_secret, clock)}
    app.include_router(
        build_router(
            adapters=adapters,
            session_factory=session_factory,
            object_store=object_store,
            enqueuer=enqueuer,
            clock=clock,
            max_body_bytes=settings.email_max_body_bytes,
        )
    )
    # M8.1: in live mode the worker makes the model check of "Check the text". An approver's text
    # keeps the guard of this process, which has no model there: a decision never waits for it.
    text_guard = reply_guard
    if text_guard is None and settings.live_demo and isinstance(enqueuer, ArqEnqueuer):
        text_guard = job_guard(enqueuer.store, wait_s=TEXT_CHECK_WAIT_S)
    reply_guard = reply_guard if reply_guard is not None else default_reply_guard(settings)
    text_guard = text_guard if text_guard is not None else reply_guard
    app.include_router(
        approval_routes.build_router(
            session_factory=session_factory,
            enqueuer=enqueuer,
            signing_key=lambda: signing_key,
            clock=clock,
            reply_guard=reply_guard,
            own_domains=settings.own_mail_domains,
            # M6.4: under the fixed demo clock the token rows expire on the real clock
            wall_clock=utcnow if settings.demo_clock else None,
            public_demo=settings.public_demo,
        )
    )
    app.include_router(
        sessions.build_router(
            session_factory=session_factory,
            clock=clock,
            session_clock=session_clock,
            token_login=not settings.public_demo,
        )
    )
    app.include_router(
        public_demo.build_router(
            session_factory=session_factory,
            clock=clock,
            session_clock=session_clock,
            state_file=settings.public_demo_state,
        )
    )
    app.include_router(
        console_routes.build_router(
            session_factory=session_factory,
            object_store=object_store,
            clock=clock,
            wall_clock=utcnow if settings.demo_clock else clock,
            trace_url=settings.langfuse_trace_url,
            # no tool gives the company with the contact: the names of the seeded demo buyers
            buyer_names={b.buyer_id: b.name for b in live_demo.BUYERS}
            if settings.erp_adapter == "fake"
            else {},
        )
    )
    app.include_router(
        draft_requests.build_router(
            session_factory=session_factory, enqueuer=enqueuer, public_demo=settings.public_demo
        )
    )
    app.include_router(
        sender_checks.build_router(session_factory=session_factory, checker=enqueuer)
    )
    app.include_router(
        replies.build_router(
            session_factory=session_factory,
            enqueuer=enqueuer,
            wall_clock=utcnow if settings.demo_clock else clock,
            reply_guard=text_guard,
            own_domains=settings.own_mail_domains,
        )
    )
    app.include_router(
        live_demo.build_router(
            session_factory=session_factory,
            object_store=object_store,
            enqueuer=enqueuer,
            clock=clock,
            ledger=settings.runtime_ledger_path if settings.live_demo else None,
        )
    )
    # Approver authentication (M5.4a, m5b-plan §3.1): /v1/approvals and /v1/tickets need a
    # personal access token, checked before routing and body validation (401 for every cause).
    # The inbound webhook keeps its HMAC.
    app.add_middleware(
        PatAuthMiddleware,
        session_factory=session_factory,
        clock=clock,
        accept_tokens=not settings.public_demo,
    )
    # M7.B4: added later, so it runs first: origin rule, session cookie, private answers
    app.add_middleware(
        sessions.SessionAuthMiddleware,
        session_factory=session_factory,
        clock=clock,
        session_clock=session_clock,
        console_origin=settings.console_origin,
    )
    if settings.public_demo:  # M9.1: the outermost of the three
        app.add_middleware(public_demo.RequestLimitMiddleware, clock=session_clock)

    @app.exception_handler(Unauthenticated)
    async def _unauthenticated(  # pyright: ignore[reportUnusedFunction]
        _request: Request, _exc: Unauthenticated
    ) -> Response:
        return unauthenticated_response()

    @app.exception_handler(RequestValidationError)
    async def _invalid_request(  # pyright: ignore[reportUnusedFunction]
        _request: Request, _exc: RequestValidationError
    ) -> Response:
        # No detail: the input (which may hold anything a client sent) is never echoed.
        return JSONResponse({"error": "validation_error"}, status_code=422)

    @app.exception_handler(Exception)
    async def _internal_error(  # pyright: ignore[reportUnusedFunction]
        request: Request, _exc: Exception
    ) -> Response:
        # Starlette's own answer, made outside every middleware: the headers are set here
        headers = sessions.PRIVATE_HEADERS if sessions.is_console_path(request.url.path) else None
        return PlainTextResponse("Internal Server Error", status_code=500, headers=headers)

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
