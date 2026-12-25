"""Approver authentication with personal access tokens (M5.4a; m5b-plan §2.2, §3.1).

`Authorization: Bearer hlpat_<43 base64url chars>`. Every failure — no header, another scheme,
a malformed value, an unknown digest, a revoked or expired token, an inactive user — is the same
401 `{"error": "unauthenticated"}` with `WWW-Authenticate: Bearer`, given before routing, before
any read of the resource and before body validation (`PatAuthMiddleware`, an ASGI middleware on
the protected prefixes: a FastAPI dependency alone runs after body validation). The header's
shape is checked first, so a malformed value never reaches the database. Roles are read from
`app.users` on every request, never from the token. The token, the header and the digest are
never logged, echoed or put into an exception message (owner ruling 5).

A request with the console's session cookie is authenticated before this by
`api.sessions.SessionAuthMiddleware` (M7.B4), which leaves the same `AuthenticatedUser`.

Routes read the result from `request.state.user` (`authenticated_user`).
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import Request
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from common.approvals.models import PersonalAccessToken, User

PROTECTED_PREFIXES = (
    "/v1/approvals",
    "/v1/tickets",
    "/v1/live",
    "/v1/auth/me",
    "/v1/auth/logout",
)
_BEARER = re.compile(r"Bearer (hlpat_[A-Za-z0-9_-]{43})")
_AUDIT_EXPIRED = text(
    "INSERT INTO app.pat_audit (pat_id, user_id, action, actor, at)"
    " VALUES (:pat_id, :user_id, 'expired_on_use', 'api', :at)"
    " ON CONFLICT (pat_id) WHERE action = 'expired_on_use' DO NOTHING"
)


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    user_id: UUID
    pat_id: UUID
    roles: frozenset[str]


class Unauthenticated(Exception):
    """Any authentication failure; deliberately carries no detail."""

    def __init__(self) -> None:
        super().__init__("unauthenticated")


def bearer_token(authorization: str | None) -> str | None:
    """The `hlpat_` token of a well-formed `Bearer` header value, else None (no DB access)."""
    if authorization is None:
        return None
    match = _BEARER.fullmatch(authorization)
    return match.group(1) if match else None


def token_digest(token: str) -> str:
    """Lower-case hex SHA-256 of the full token string (`hlpat_` included)."""
    return hashlib.sha256(token.encode("ascii")).hexdigest()


async def authenticate(
    session: AsyncSession, authorization: str | None, *, now: datetime
) -> AuthenticatedUser:
    """Resolve the header to the user and PAT, or raise `Unauthenticated`.

    An expired token records one `expired_on_use` audit row per PAT (committed here, so the
    record survives the refused request)."""
    token = bearer_token(authorization)
    if token is None:
        raise Unauthenticated
    digest = token_digest(token)
    del token
    row = (
        await session.execute(
            select(
                PersonalAccessToken.id,
                PersonalAccessToken.user_id,
                PersonalAccessToken.token_sha256,
                PersonalAccessToken.expires_at,
                PersonalAccessToken.revoked_at,
                User.roles,
                User.active,
            )
            .join(User, User.id == PersonalAccessToken.user_id)
            .where(PersonalAccessToken.token_sha256 == digest)
        )
    ).one_or_none()
    # ASCII bytes only: compare_digest raises TypeError on non-ASCII str.
    if row is None or not hmac.compare_digest(
        str(row.token_sha256).encode("ascii"), digest.encode("ascii")
    ):
        raise Unauthenticated
    if row.revoked_at is not None:
        raise Unauthenticated
    if row.expires_at <= now:
        await session.execute(_AUDIT_EXPIRED, {"pat_id": row.id, "user_id": row.user_id, "at": now})
        await session.commit()
        raise Unauthenticated
    if not row.active:
        raise Unauthenticated
    return AuthenticatedUser(user_id=row.user_id, pat_id=row.id, roles=frozenset(row.roles))


def unauthenticated_response() -> JSONResponse:
    return JSONResponse(
        {"error": "unauthenticated"}, status_code=401, headers={"WWW-Authenticate": "Bearer"}
    )


def is_protected(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in PROTECTED_PREFIXES)


class PatAuthMiddleware:
    """ASGI middleware: authenticates every request under the protected prefixes before routing
    and body validation; stores the `AuthenticatedUser` in `scope["state"]["user"]`. A request
    that a console session already authenticated passes."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        session_factory: Callable[[], Any],
        clock: Callable[[], datetime],
        accept_tokens: bool = True,
    ) -> None:
        """`accept_tokens`: False in the public demo, where only a console session counts."""
        self.app = app
        self.session_factory = session_factory
        self.clock = clock
        self.accept_tokens = accept_tokens

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not is_protected(str(scope.get("path", ""))):
            await self.app(scope, receive, send)
            return
        if isinstance(scope.get("state", {}).get("user"), AuthenticatedUser):
            await self.app(scope, receive, send)
            return
        values = Headers(scope=scope).getlist("authorization")
        header = values[0] if len(values) == 1 else None
        # shape first: no database read
        if bearer_token(header) is None or not self.accept_tokens:
            await unauthenticated_response()(scope, receive, send)
            return
        try:
            async with self.session_factory() as session:
                user = await authenticate(session, header, now=self.clock())
        except Unauthenticated:
            await unauthenticated_response()(scope, receive, send)
            return
        scope.setdefault("state", {})["user"] = user
        await self.app(scope, receive, send)


def authenticated_user(request: Request) -> AuthenticatedUser:
    """FastAPI dependency for the protected routes (the middleware has already run)."""
    user = getattr(request.state, "user", None)
    if not isinstance(user, AuthenticatedUser):
        raise Unauthenticated
    return user


__all__ = [
    "PROTECTED_PREFIXES",
    "AuthenticatedUser",
    "PatAuthMiddleware",
    "Unauthenticated",
    "authenticate",
    "authenticated_user",
    "bearer_token",
    "is_protected",
    "token_digest",
    "unauthenticated_response",
]
