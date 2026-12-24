"""Environment of the M7.B4 tests: console sign-in, sessions and the origin rule.

The real app in-process on the test database as `app_api` (as `fakes.m54b_env`, which arranges
users, tickets and approval requests), plus what a browser does: explicit headers, the session
cookie sent by hand (httpx would not send a `Secure` cookie to http://), and two clocks.

Interfaces these tests FIX for the implementer:
- `api.app.create_app(..., clock=, session_clock=)`: `clock` is the service clock (PAT expiry),
  `session_clock: Callable[[], datetime] | None` the clock of session lifetime and idle time.
  Without it sessions run on the real clock, also when `clock` is given. `created_at`,
  `last_seen_at`, `expires_at` and `ended_at` of a session come from it, not from the database.
- the cookie value is 43 base64url characters (32 random bytes, `secrets.token_urlsafe(32)`);
  `app.user_sessions.session_sha256` is the lower-case hex SHA-256 of that cookie value.
- `common.config.Settings.console_origin: str` (env `CONSOLE_ORIGIN`).
"""

from __future__ import annotations

import hashlib
import importlib
import secrets
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from fakes import m54a_pg as pg
from fakes.console_contract import check_response
from fakes.m54b_env import Env, SigningKeys, User

ORIGIN = "http://localhost:3000"
EVIL_ORIGIN = "http://evil.example"
COOKIE = "__Host-hl_session"
CONSOLE = "X-Harborline-Console"
ACTIVE = "X-Harborline-Active"
LOGIN = "/v1/auth/login"
LOGOUT = "/v1/auth/logout"
ME = "/v1/auth/me"
APPROVALS = "/v1/approvals"

Headers = Sequence[tuple[str, str]] | Mapping[str, str]


def console_headers(**override: str | None) -> dict[str, str]:
    """What the console sends on a POST; a keyword (`origin`, `site`, `console`) replaces one
    header, None leaves it out."""
    names = {"console": CONSOLE, "origin": "Origin", "site": "Sec-Fetch-Site"}
    values: dict[str, str | None] = {"console": "1", "origin": ORIGIN, "site": "same-origin"}
    values.update(override)
    return {names[k]: v for k, v in values.items() if v is not None}


def cookie_header(sid: str) -> tuple[str, str]:
    return ("Cookie", f"{COOKIE}={sid}")


def sid_digest(sid: str) -> str:
    return hashlib.sha256(sid.encode("ascii")).hexdigest()


def new_sid() -> str:
    return secrets.token_urlsafe(32)


def cookie_of(response: httpx.Response) -> tuple[str, dict[str, str]]:
    """(value, attributes) of the ONE session cookie the response sets; attribute names are
    lower-case, a flag has the value ''."""
    set_cookies = response.headers.get_list("set-cookie")
    assert len(set_cookies) == 1, f"expected one Set-Cookie, got {len(set_cookies)}"
    first, *rest = [part.strip() for part in set_cookies[0].split(";")]
    name, _, value = first.partition("=")
    assert name == COOKIE
    attributes: dict[str, str] = {}
    for part in rest:
        key, _, attribute = part.partition("=")
        attributes[key.lower()] = attribute
    return value.strip('"'), attributes


class Clock:
    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime.now(UTC).replace(microsecond=0)
        self.start = self.now

    def __call__(self) -> datetime:
        return self.now

    def at(self, **delta: float) -> None:
        """Set the clock to `start` + delta."""
        self.now = self.start + timedelta(**delta)


class ConsoleEnv(Env):
    def __init__(
        self,
        keys: SigningKeys,
        *,
        clock: Callable[[], datetime] | None = None,
        session_clock: Callable[[], datetime] | None = None,
        **settings_values: Any,
    ) -> None:
        super().__init__(keys, clock=clock)
        if settings_values:
            self.settings = self.settings.model_copy(update=settings_values)
        self.check_model: Any = None  # the model check of a person's text (M8.0)
        self._clocks = (clock, session_clock)
        self.start_app()

    def start_app(self, **settings_values: Any) -> None:
        """The API as a new process, with these settings changed."""
        clock, session_clock = self._clocks
        self.settings = self.settings.model_copy(update=settings_values)
        guard_model: Any = importlib.import_module("agent.drafting.guard_model")
        create_app: Any = importlib.import_module("api.app").create_app
        extra: dict[str, Any] = (
            {} if session_clock is None else {"session_clock": session_clock}
        )  # only then: every other test fails on behaviour, not on the missing keyword
        self.app = create_app(
            self.settings,
            checks={},
            session_factory=async_sessionmaker(self.api, expire_on_commit=False),
            object_store=self.store,
            enqueuer=self.enqueuer,
            clock=clock or (lambda: datetime.now(UTC)),
            reply_guard=guard_model.reply_text_guard(self._check_model),
            **extra,
        )

    def _check_model(self) -> Any:
        if self.check_model is None:
            raise LookupError("this test has no model for the check")
        return self.check_model

    # --- HTTP ----------------------------------------------------------------------------------
    async def send(
        self,
        method: str,
        path: str,
        *,
        headers: Headers | None = None,
        sid: str | None = None,
        json: Any = None,
        content: bytes | None = None,
    ) -> httpx.Response:
        items = headers.items() if isinstance(headers, Mapping) else (headers or [])
        sent = list(items)
        if sid is not None:
            sent.append(cookie_header(sid))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app, raise_app_exceptions=False),
            base_url="http://t",
        ) as client:
            response = await client.request(method, path, headers=sent, json=json, content=content)
        if response.status_code not in (404, 405, 500):
            check_response(method, path, response)
        return response

    async def login(
        self,
        access_token: str,
        *,
        headers: Headers | None = None,
        sid: str | None = None,
    ) -> httpx.Response:
        return await self.send(
            "POST",
            LOGIN,
            headers=console_headers() if headers is None else headers,
            sid=sid,
            json={"access_token": access_token},
        )

    async def sign_in(self, who: User, *, sid: str | None = None) -> str:
        """Sign in and give the session id of the cookie."""
        response = await self.login(who.token, sid=sid)
        assert response.status_code == 200, f"sign-in answered {response.status_code}"
        value, _ = cookie_of(response)
        return value

    async def get(self, sid: str, path: str = APPROVALS, *, active: bool = False) -> httpx.Response:
        headers = {ACTIVE: "1"} if active else {}
        return await self.send("GET", path, headers=headers, sid=sid)

    async def post(
        self, sid: str, path: str, *, json: Any = None, headers: Headers | None = None
    ) -> httpx.Response:
        return await self.send(
            "POST",
            path,
            headers=console_headers() if headers is None else headers,
            sid=sid,
            json=json,
        )

    # --- rows (owner) --------------------------------------------------------------------------
    async def sessions(self, who: User) -> list[dict[str, Any]]:
        async with self.owner.connect() as c:
            rows = await c.execute(
                text("SELECT * FROM app.user_sessions WHERE user_id = :u ORDER BY created_at"),
                {"u": who.id},
            )
            return [dict(r) for r in rows.mappings().all()]

    async def session(self, sid: str) -> dict[str, Any]:
        async with self.owner.connect() as c:
            rows = await c.execute(
                text("SELECT * FROM app.user_sessions WHERE session_sha256 = :d"),
                {"d": sid_digest(sid)},
            )
            return dict(rows.mappings().one())

    async def session_count(self) -> int:
        async with self.owner.connect() as c:
            return int(
                (await c.execute(text("SELECT count(*) FROM app.user_sessions"))).scalar_one()
            )

    async def add_session(
        self,
        who: User,
        *,
        pat_id: uuid.UUID | None = None,
        ended_reason: str | None = None,
    ) -> str:
        """A session row written without the API; gives the session id."""
        sid = new_sid()
        now = datetime.now(UTC)
        await self.owner_sql(
            "INSERT INTO app.user_sessions (session_sha256, user_id, pat_id, created_at,"
            " last_seen_at, expires_at, ended_at, end_reason)"
            " VALUES (:d, :u, :p, :c, :c, :x, :e, :r)",
            d=sid_digest(sid),
            u=who.id,
            p=pat_id or who.pat_id,
            c=now,
            x=now + timedelta(hours=8),
            e=now if ended_reason else None,
            r=ended_reason,
        )
        return sid

    async def another_pat(self, who: User, **kw: Any) -> tuple[uuid.UUID, str]:
        async with self.owner.begin() as c:
            return await pg.add_pat(c, who.id, **kw)


__all__ = [
    "ACTIVE",
    "APPROVALS",
    "CONSOLE",
    "COOKIE",
    "EVIL_ORIGIN",
    "LOGIN",
    "LOGOUT",
    "ME",
    "ORIGIN",
    "Clock",
    "ConsoleEnv",
    "console_headers",
    "cookie_header",
    "cookie_of",
    "new_sid",
    "sid_digest",
]
