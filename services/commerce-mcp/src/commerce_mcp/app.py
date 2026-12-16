"""commerce-mcp ASGI app: `/healthz` (open) and the MCP endpoint `/mcp` behind a bearer token.

Transport: mcp 2.3.0 Streamable HTTP, protocol revision 2026-07-28, stateless (no sessions,
no `initialize`), JSON responses. Order of checks on `/mcp`: the service bearer token (constant
time, 401 without detail) first, then the SDK's Host allow-list (DNS-rebinding guard, 421),
then the MCP request itself.
"""

from __future__ import annotations

import asyncio
import hmac
import json
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager

from mcp.server.transport_security import TransportSecuritySettings
from pydantic import SecretStr
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from commerce_mcp.deps import Deps
from commerce_mcp.server import build_server

MCP_PATH = "/mcp"


class BearerTokenMiddleware:
    """Rejects HTTP requests without `Authorization: Bearer <service token>` (401)."""

    def __init__(self, app: ASGIApp, token: SecretStr) -> None:
        secret = token.get_secret_value()
        if not secret:
            raise ValueError("the MCP service token must not be empty")
        self._app = app
        self._expected = secret.encode()

    def _authorized(self, scope: Scope) -> bool:
        header = next(
            (value for key, value in scope.get("headers", []) if key == b"authorization"), None
        )
        if header is None:
            return False
        scheme, _, presented = header.partition(b" ")
        if scheme.lower() != b"bearer" or not presented:
            return False
        return hmac.compare_digest(presented, self._expected)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self._authorized(scope):
            await self._app(scope, receive, send)
            return
        body = json.dumps({"error": "unauthorized"}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"www-authenticate", b'Bearer realm="commerce-mcp"'),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


@asynccontextmanager
async def _run_in_own_task(mcp_app: Starlette) -> AsyncGenerator[None]:
    """Run the SDK app's lifespan (its session manager, an anyio task group) in a dedicated
    task, so the task group is entered and exited by the same task even when the host enters
    and exits our lifespan from different tasks (e.g. async test fixtures)."""
    started = asyncio.Event()
    stop = asyncio.Event()

    async def run() -> None:
        async with mcp_app.router.lifespan_context(mcp_app):
            started.set()
            await stop.wait()

    task = asyncio.create_task(run(), name="commerce-mcp-session-manager")
    waiter = asyncio.create_task(started.wait())
    await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
    if not started.is_set():
        waiter.cancel()
        await task  # re-raises the startup failure
        raise RuntimeError("MCP session manager exited during startup")
    try:
        yield
    finally:
        stop.set()
        await task


async def _healthz(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


def create_app(
    deps: Deps,
    *,
    service_token: SecretStr,
    allowed_hosts: list[str],
    on_shutdown: Sequence[Callable[[], Awaitable[None]]] = (),
    on_startup: Sequence[Callable[[], Awaitable[None]]] = (),
) -> Starlette:
    server = build_server(deps)
    mcp_app = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=list(allowed_hosts)
        ),
    )

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncGenerator[None]:
        try:
            for start in on_startup:  # e.g. the runtime-role check; a failure aborts startup
                await start()
            async with _run_in_own_task(mcp_app):
                yield
        finally:
            for close in on_shutdown:
                await close()

    return Starlette(
        routes=[
            Route("/healthz", _healthz, methods=["GET"]),
            Mount("/", app=BearerTokenMiddleware(mcp_app, service_token)),
        ],
        lifespan=lifespan,
    )


__all__ = ["MCP_PATH", "BearerTokenMiddleware", "create_app"]
