"""Console sign-in with a personal access token, and server-side sessions (M7.B4).

The login takes the access token once (the check of `api.auth`, unchanged) and gives an opaque
session id of 32 random bytes in the cookie `__Host-hl_session`; only its SHA-256 is stored.
`SessionAuthMiddleware` runs before routing and body validation, outside `PatAuthMiddleware`:

1. a login (also that of the public demo), and every cookie request that is not GET or HEAD,
   needs the console's header and origin (`origin_allowed`), else 403 `origin_not_allowed`,
   before the database is read;
2. a request with the cookie: no Authorization header, one cookie of the right shape, a session
   that still holds (`check_session`), else the 401 of `api.auth`;
3. a request without the cookie goes on to `PatAuthMiddleware`.

Session times run on the session clock (the real one), the expiry of the access token on the
service clock. Session ids and digests are never logged, echoed or put into an exception message.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api.auth import (
    AuthenticatedUser,
    Unauthenticated,
    authenticate,
    authenticated_user,
    is_protected,
    token_digest,
    unauthenticated_response,
)
from api.console.models import LoginBody, SessionUser
from api.console.operations import docs
from common.approvals.models import PersonalAccessToken, User, UserSession

SESSION_COOKIE = "__Host-hl_session"
SESSION_LIFETIME = timedelta(hours=8)
IDLE_LIMIT = timedelta(minutes=30)
TOUCH_INTERVAL = timedelta(seconds=60)  # last_seen_at moves at most this often
LOGIN_PATH = "/v1/auth/login"
DEMO_LOGIN_PATH = "/v1/auth/demo"  # the public demo (api.public_demo)
SIGN_IN_PATHS = (LOGIN_PATH, DEMO_LOGIN_PATH)
CONSOLE_PATHS = ("/v1/auth", "/v1/tickets", "/v1/approvals", "/v1/live")
PRIVATE_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{43}")

SessionFactory = Callable[[], AsyncSession]
Clock = Callable[[], datetime]


@dataclass(frozen=True, slots=True)
class ConsoleSession:
    row_id: UUID  # the key of the row, not the secret session id
    user: AuthenticatedUser


# --- the request, before any database read --------------------------------------------------------
def is_console_path(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in CONSOLE_PATHS)


def origin_allowed(headers: Headers, console_origin: str) -> bool:
    """The console's own header, and at least one of Origin and Sec-Fetch-Site; each that is sent
    is sent once and has the one right value."""
    origin = headers.getlist("origin")
    site = headers.getlist("sec-fetch-site")
    return (
        headers.getlist("x-harborline-console") == ["1"]
        and bool(origin or site)
        and origin in ([], [console_origin])
        and site in ([], ["same-origin"])
    )


def session_cookies(headers: Headers) -> list[str]:
    """Every value sent for the session cookie, repeated ones included (a cookie parser that
    gives a dict would hide them)."""
    pairs = (part.partition("=") for line in headers.getlist("cookie") for part in line.split(";"))
    return [value.strip() for name, _, value in pairs if name.strip() == SESSION_COOKIE]


def session_id(cookies: list[str]) -> str | None:
    """The session id when the cookie came once and has the right shape."""
    if len(cookies) == 1 and _SESSION_ID.fullmatch(cookies[0]):
        return cookies[0]
    return None


# --- the row --------------------------------------------------------------------------------------
async def _end(db: AsyncSession, *where: Any, reason: str, now: datetime) -> None:
    """End the open session `where` describes. One conditional UPDATE: of two requests at once the
    second waits for the row, finds it ended and changes nothing."""
    await db.execute(
        update(UserSession)
        .where(*where, UserSession.ended_at.is_(None))
        .values(ended_at=now, end_reason=reason)
        .execution_options(synchronize_session=False)
    )


def _end_reason(row: Any, *, now: datetime, service_now: datetime) -> str | None:
    """Why the session does not hold any more; the first reason counts."""
    if now >= row.expires_at:
        return "expired"
    if now - row.last_seen_at >= IDLE_LIMIT:
        return "idle_timeout"
    if row.pat_revoked_at is not None or row.pat_user_id != row.user_id:
        return "token_revoked"
    if row.pat_expires_at <= service_now:
        return "token_expired"
    if not row.active:
        return "user_inactive"
    return None


async def check_session(
    db: AsyncSession, sid: str, *, now: datetime, service_now: datetime, active: bool
) -> ConsoleSession:
    """The session of this id with the person's present roles, or `Unauthenticated`. A session
    that does not hold any more is ended here; `active` moves `last_seen_at`."""
    row = (
        await db.execute(
            select(
                UserSession.id,
                UserSession.user_id,
                UserSession.pat_id,
                UserSession.last_seen_at,
                UserSession.expires_at,
                UserSession.ended_at,
                PersonalAccessToken.user_id.label("pat_user_id"),
                PersonalAccessToken.revoked_at.label("pat_revoked_at"),
                PersonalAccessToken.expires_at.label("pat_expires_at"),
                User.roles,
                User.active,
            )
            .join(PersonalAccessToken, PersonalAccessToken.id == UserSession.pat_id)
            .join(User, User.id == UserSession.user_id)
            .where(UserSession.session_sha256 == token_digest(sid))
        )
    ).one_or_none()
    if row is None or row.ended_at is not None:
        raise Unauthenticated
    reason = _end_reason(row, now=now, service_now=service_now)
    if reason is not None:
        await _end(db, UserSession.id == row.id, reason=reason, now=now)
        await db.commit()  # the end stays although the request is refused
        raise Unauthenticated
    if active and now - row.last_seen_at >= TOUCH_INTERVAL:
        await db.execute(
            update(UserSession)
            .where(
                UserSession.id == row.id,
                UserSession.ended_at.is_(None),
                UserSession.last_seen_at <= now - TOUCH_INTERVAL,
            )
            .values(last_seen_at=now)
            .execution_options(synchronize_session=False)
        )
        await db.commit()
    user = AuthenticatedUser(user_id=row.user_id, pat_id=row.pat_id, roles=frozenset(row.roles))
    return ConsoleSession(row_id=row.id, user=user)


# --- every request --------------------------------------------------------------------------------
class SessionAuthMiddleware:
    """ASGI middleware: the origin rule, the session cookie, and the headers of every answer on
    the console's paths (see the module's text)."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        session_factory: SessionFactory,
        clock: Clock,
        session_clock: Clock,
        console_origin: str,
    ) -> None:
        self.app = app
        self.session_factory = session_factory
        self.clock = clock
        self.session_clock = session_clock
        self.console_origin = console_origin

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = str(scope.get("path", ""))
        if scope["type"] != "http" or not is_console_path(path):
            await self.app(scope, receive, send)
            return

        async def send_private(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(PRIVATE_HEADERS)
            await send(message)

        headers = Headers(scope=scope)
        cookies = session_cookies(headers)
        by_cookie = bool(cookies) and is_protected(path)
        if (
            (by_cookie or path in SIGN_IN_PATHS)
            and scope["method"] not in ("GET", "HEAD")
            and not origin_allowed(headers, self.console_origin)
        ):
            refused = JSONResponse({"error": "origin_not_allowed"}, status_code=403)
            await refused(scope, receive, send_private)
            return
        if by_cookie:
            try:
                session = await self._session(scope, headers, cookies)
            except Unauthenticated:
                await unauthenticated_response()(scope, receive, send_private)
                return
            state = scope.setdefault("state", {})
            state["user"] = session.user
            state["console_session"] = session
        await self.app(scope, receive, send_private)

    async def _session(self, scope: Scope, headers: Headers, cookies: list[str]) -> ConsoleSession:
        sid = session_id(cookies)
        if sid is None or headers.getlist("authorization"):  # shape first: no database read
            raise Unauthenticated
        active = scope["method"] == "POST" or headers.getlist("x-harborline-active") == ["1"]
        async with self.session_factory() as db:
            return await check_session(
                db, sid, now=self.session_clock(), service_now=self.clock(), active=active
            )


# --- the three operations -------------------------------------------------------------------------
class StrictBodyRoute(APIRoute):
    """A body FastAPI cannot decode (not UTF-8, nested too deeply) is the ordinary 422, not its
    400."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except HTTPException as err:
                if err.status_code == 400:
                    raise RequestValidationError([]) from None
                raise

        return handle


class NotThereRoute(StrictBodyRoute):
    """404 whatever was sent: nothing of the request is read and the handler never runs."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        async def handle(request: Request) -> Response:
            return JSONResponse({"error": "not_found"}, status_code=404)

        return handle


async def open_session(
    db: AsyncSession,
    request: Request,
    user: AuthenticatedUser,
    *,
    now: datetime,
    lifetime: timedelta = SESSION_LIFETIME,
) -> str:
    """A new session of this person, not yet committed; returns its secret id. A session whose
    cookie came with the request ends."""
    old = session_id(session_cookies(request.headers))
    if old is not None:
        digest = token_digest(old)
        await _end(db, UserSession.session_sha256 == digest, reason="signed_out", now=now)
    sid = secrets.token_urlsafe(32)
    await db.execute(
        insert(UserSession).values(
            session_sha256=token_digest(sid),
            user_id=user.user_id,
            pat_id=user.pat_id,
            created_at=now,
            last_seen_at=now,
            expires_at=now + lifetime,
        )
    )
    return sid


def set_session_cookie(response: Response, sid: str) -> None:
    response.set_cookie(
        SESSION_COOKIE, sid, path="/", secure=True, httponly=True, samesite="strict"
    )


async def person_of(db: AsyncSession, user: AuthenticatedUser) -> SessionUser:
    name = (await db.execute(select(User.name).where(User.id == user.user_id))).scalar_one()
    return SessionUser.model_validate(
        {"user_id": user.user_id, "name": name, "roles": sorted(user.roles)}
    )


def build_router(
    *,
    session_factory: SessionFactory,
    clock: Clock,
    session_clock: Clock,
    token_login: bool = True,
) -> APIRouter:
    """`token_login`: False in the public demo, which has its own sign-in (api.public_demo)."""
    router = APIRouter(prefix="/v1", route_class=StrictBodyRoute)

    async def login(body: LoginBody, request: Request, response: Response) -> Any:
        media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media_type != "application/json":  # FastAPI also takes application/<x>+json
            raise RequestValidationError([])
        async with session_factory() as db:
            user = await authenticate(
                db, f"Bearer {body.access_token.get_secret_value()}", now=clock()
            )
            person = await person_of(db, user)
            sid = await open_session(db, request, user, now=session_clock())
            await db.commit()
        set_session_cookie(response, sid)
        return person

    router.add_api_route(
        "/auth/login",
        login,
        methods=["POST"],
        route_class_override=StrictBodyRoute if token_login else NotThereRoute,
        **docs("auth_login"),
    )

    @router.post("/auth/logout", **docs("auth_logout"))
    async def logout(request: Request) -> Response:  # pyright: ignore[reportUnusedFunction]
        session = getattr(request.state, "console_session", None)
        if not isinstance(session, ConsoleSession):  # an access token has no session to end
            raise Unauthenticated
        async with session_factory() as db:
            where = UserSession.id == session.row_id
            await _end(db, where, reason="signed_out", now=session_clock())
            await db.commit()
        response = Response(status_code=204)
        response.delete_cookie(
            SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="strict"
        )
        return response

    @router.get("/auth/me", **docs("auth_me"))
    async def me(request: Request) -> SessionUser:  # pyright: ignore[reportUnusedFunction]
        async with session_factory() as db:
            return await person_of(db, authenticated_user(request))

    return router


__all__ = [
    "PRIVATE_HEADERS",
    "SESSION_COOKIE",
    "ConsoleSession",
    "NotThereRoute",
    "SessionAuthMiddleware",
    "StrictBodyRoute",
    "build_router",
    "check_session",
    "is_console_path",
    "open_session",
    "origin_allowed",
    "person_of",
    "session_cookies",
    "session_id",
    "set_session_cookie",
]
