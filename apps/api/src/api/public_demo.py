"""The public demo (M9.1; rest-api.md "Public demo"): a one-click sign-in as one of two accounts,
and a limit of requests per address. Both exist only while `Settings.public_demo` is on.

The sign-in takes no token and gives none. It can reach the two accounts of `PEOPLE` and nothing
else: the request names one of two fixed words, the account must have exactly the one role that
belongs to it, and the session hangs on a token row that was made for this purpose (label
`public-demo`) and whose token nobody knows.
"""

from __future__ import annotations

import ipaddress
import math
from collections import OrderedDict
from collections.abc import Callable, Coroutine
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from fastapi.exceptions import RequestValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from api.approvals.errors import ApiError
from api.auth import AuthenticatedUser
from api.console import models as m
from api.console.operations import docs
from api.sessions import (
    PRIVATE_HEADERS,
    StrictBodyRoute,
    is_console_path,
    open_session,
    person_of,
    set_session_cookie,
)
from common.approvals.models import PersonalAccessToken, User
from common.public_demo import read_state

SIGN_INS_PER_MINUTE = 10
REQUESTS_PER_MINUTE = 300
CLIENT_HEADER = "X-Harborline-Client"
MAX_ADDRESSES = 10_000
WINDOW = timedelta(minutes=1)
SESSION_LIFETIME = timedelta(minutes=30)
TOKEN_LABEL = "public-demo"  # noqa: S105  # a label, not a token
SHARED = "shared"  # requests whose address cannot be read count together

Person = Literal["sam", "fei"]
Clock = Callable[[], datetime]
SessionFactory = Callable[[], AsyncSession]

# person -> (account, name on the page, its one role)
PEOPLE: dict[Person, tuple[str, str, m.KeyRole]] = {
    "sam": ("demo-sam@harborline.example", "Sam", "supervisor"),
    "fei": ("demo-fei@harborline.example", "Fei", "finance"),
}


def not_in_public_demo() -> JSONResponse:
    return ApiError(403, "not_in_public_demo").response()


# --- the limit ------------------------------------------------------------------------------------
def client_address(headers: Headers) -> str:
    """The address the proxy in front has set; an IPv6 network of 64 bits is one address."""
    values = headers.getlist(CLIENT_HEADER)
    if len(values) != 1:
        return SHARED
    try:
        address = ipaddress.ip_address(values[0].strip())
    except ValueError:
        return SHARED
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ipaddress.ip_network((int(address), 64), strict=False))
    return str(address)


class Limiter:
    """At most `limit` a minute for each address, in this process only. When too many addresses are
    known, the one whose minute began first is forgotten."""

    def __init__(self, limit: int, clock: Clock) -> None:
        self._limit = limit
        self._clock = clock
        self._seen: OrderedDict[str, tuple[datetime, int]] = OrderedDict()

    def refused_for(self, address: str) -> int | None:
        """Counts one request: None when it may pass, else the seconds until the next minute."""
        now = self._clock()
        start, count = self._seen.get(address, (now, 0))
        if now - start >= WINDOW or now < start:
            self._seen.pop(address, None)
            start, count = now, 0
        if count >= self._limit:
            return max(1, math.ceil((start + WINDOW - now).total_seconds()))
        self._seen[address] = (start, count + 1)
        while len(self._seen) > MAX_ADDRESSES:
            self._seen.popitem(last=False)
        return None


def too_many(seconds: int) -> JSONResponse:
    headers = {**PRIVATE_HEADERS, "Retry-After": str(seconds)}
    return JSONResponse({"error": "too_many_requests"}, status_code=429, headers=headers)


class RequestLimitMiddleware:
    """The outermost middleware of the public demo: before the origin rule and the database."""

    def __init__(self, app: ASGIApp, *, clock: Clock) -> None:
        self.app = app
        self.limiter = Limiter(REQUESTS_PER_MINUTE, clock)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and is_console_path(str(scope.get("path", ""))):
            wait = self.limiter.refused_for(client_address(Headers(scope=scope)))
            if wait is not None:
                await too_many(wait)(scope, receive, send)
                return
        await self.app(scope, receive, send)


# --- the sign-in ----------------------------------------------------------------------------------
async def _account(
    db: AsyncSession, person: Person, *, service_now: datetime
) -> AuthenticatedUser | None:
    email, _, role = PEOPLE[person]
    row = (
        await db.execute(
            select(User.id, User.roles, PersonalAccessToken.id.label("pat_id"))
            .join(PersonalAccessToken, PersonalAccessToken.user_id == User.id)
            .where(
                User.email == email,
                User.active.is_(True),
                PersonalAccessToken.label == TOKEN_LABEL,
                PersonalAccessToken.revoked_at.is_(None),
                PersonalAccessToken.expires_at > service_now,
            )
            .order_by(PersonalAccessToken.created_at.desc(), PersonalAccessToken.id)
            .limit(1)
        )
    ).one_or_none()
    if row is None or list(row.roles) != [role]:
        return None
    return AuthenticatedUser(user_id=row.id, pat_id=row.pat_id, roles=frozenset(row.roles))


class _NotThere(StrictBodyRoute):
    """404 whatever was sent: nothing of the request is read and the handler never runs."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        async def handle(request: Request) -> Response:
            return ApiError(404, "not_found").response()

        return handle


def build_router(
    *,
    session_factory: SessionFactory,
    clock: Clock,
    session_clock: Clock,
    state_file: Path | None,
) -> APIRouter:
    """`state_file`: None without the public demo."""
    route_class = _NotThere if state_file is None else StrictBodyRoute
    router = APIRouter(prefix="/v1")
    sign_ins = Limiter(SIGN_INS_PER_MINUTE, session_clock)

    @router.get("/auth/demo", **docs("auth_demo"))
    async def status() -> m.PublicDemo:  # pyright: ignore[reportUnusedFunction]
        if state_file is None:
            return m.PublicDemo(on=False, people=[], next_reset_at=None)
        state = read_state(state_file)
        return m.PublicDemo(
            on=True,
            people=[
                m.DemoPerson(person=person, name=name, role=role)
                for person, (_, name, role) in PEOPLE.items()
            ],
            next_reset_at=None if state is None else state.next_reset_at,
        )

    async def sign_in(body: m.DemoSignInBody, request: Request, response: Response) -> Any:
        media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media_type != "application/json":  # as the login: FastAPI also takes <x>+json
            raise RequestValidationError([])
        wait = sign_ins.refused_for(client_address(request.headers))
        if wait is not None:
            return too_many(wait)
        async with session_factory() as db:
            user = await _account(db, body.person, service_now=clock())
            if user is None:
                return ApiError(503, "demo_not_ready").response()
            person = await person_of(db, user)
            sid = await open_session(
                db, request, user, now=session_clock(), lifetime=SESSION_LIFETIME
            )
            await db.commit()
        set_session_cookie(response, sid)
        return person

    router.add_api_route(
        "/auth/demo",
        sign_in,
        methods=["POST"],
        route_class_override=route_class,
        **docs("auth_demo_sign_in"),
    )
    return router


__all__ = [
    "CLIENT_HEADER",
    "PEOPLE",
    "REQUESTS_PER_MINUTE",
    "SESSION_LIFETIME",
    "SIGN_INS_PER_MINUTE",
    "TOKEN_LABEL",
    "RequestLimitMiddleware",
    "build_router",
    "not_in_public_demo",
]
