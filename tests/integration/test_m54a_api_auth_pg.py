# ruff: noqa: E501, PT018
"""M5.4a T-PAT-2, T-PAT-3, T-SEC-5 (auth part): the API's PAT authentication against the dev
Postgres, connected as `app_api` (the role compose `api` runs as; owner ruling R6).

Mandate (2026-12-19): "Approver auth points 1-7 + hlpat_; never unauthenticated".
Ruling 5 (2026-12-18): "tokens prefixed `hlpat_`, never logged".
Plan §3.1: every cause of a 401 gives the same body, `WWW-Authenticate: Bearer`, before any
body validation; roles come from `users.roles` on EVERY request.

Interface fixed for the implementer: `api.app.create_app(settings, checks={}, session_factory=...)`
authenticates `/v1/approvals*` and `/v1/tickets/*` with that factory; a request that passed
authentication must not be 401 (the routes themselves arrive in M5.4b: until then a 404/405 is
fine here). `api.auth.AuthenticatedUser` and `api.auth.authenticate(session, authorization, *,
now)` are exercised by the second half (roles per request, `expired_on_use` audit row).
"""

from __future__ import annotations

import importlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker
from structlog.testing import capture_logs

from common.time import utcnow
from fakes import m54a_pg as pg
from fakes.intake_env import build_app, make_settings

pytestmark = pytest.mark.integration
PATH = "/v1/approvals"
DECISION = f"/v1/approvals/{uuid.uuid4()}/decision"


class Env:
    def __init__(self) -> None:
        self.engine = pg.api_engine()
        self.owner = pg.owner_engine()
        self.users: list[uuid.UUID] = []
        self.app = build_app(
            make_settings(),
            session_factory=async_sessionmaker(self.engine, expire_on_commit=False),
            clock=utcnow,
        )

    async def user(self, roles: list[str] | None = None, *, active: bool = True) -> uuid.UUID:
        async with self.owner.begin() as c:
            uid = await pg.add_user(c, roles, active=active)
        self.users.append(uid)
        return uid

    async def pat(self, uid: uuid.UUID, **kw: Any) -> str:
        async with self.owner.begin() as c:
            _, token = await pg.add_pat(c, uid, **kw)
        return token

    async def get(self, token: str | None, path: str = PATH, **kw: Any) -> httpx.Response:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://t"
        ) as c:
            return await c.get(path, headers=headers, **kw)

    async def close(self) -> None:
        async with self.owner.begin() as c:  # rows without audit rows can go; audited ones stay
            for uid in self.users:
                try:
                    async with c.begin_nested():
                        await c.execute(
                            text("DELETE FROM app.personal_access_tokens WHERE user_id = :u"),
                            {"u": uid},
                        )
                        await c.execute(text("DELETE FROM app.users WHERE id = :u"), {"u": uid})
                except Exception:  # noqa: S110 - append-only audit rows keep the user
                    pass
        await self.engine.dispose()
        await self.owner.dispose()


@pytest.fixture
async def env():  # type: ignore[no-untyped-def]
    e = Env()
    try:
        yield e
    finally:
        await e.close()


def assert_plain_401(resp: httpx.Response) -> None:
    assert resp.status_code == 401, resp.text
    assert resp.json() == {"error": "unauthenticated"}
    assert resp.headers["www-authenticate"] == "Bearer"


async def test_t_pat_2_a_valid_token_passes_authentication(env: Env) -> None:
    token = await env.pat(await env.user())
    assert (await env.get(token)).status_code != 401


async def test_t_pat_2_every_cause_of_a_401_gives_the_same_body(env: Env) -> None:
    now = datetime.now(UTC)
    ok_user = await env.user()
    revoked = await env.pat(ok_user, revoked_at=now - timedelta(minutes=1))
    expired = await env.pat(
        ok_user, created_at=now - timedelta(days=31), expires_at=now - timedelta(days=1)
    )
    inactive = await env.pat(await env.user(active=False))
    unknown = pg.new_token()
    good = await env.pat(ok_user)
    cases: dict[str, dict[str, str]] = {
        "missing": {},
        "other scheme": {"Authorization": f"Basic {good}"},
        "no scheme": {"Authorization": good},
        "malformed": {"Authorization": "Bearer hlpat_short"},
        "wrong prefix": {"Authorization": "Bearer hlpxx_" + good[6:]},
        "unknown": {"Authorization": f"Bearer {unknown}"},
        "revoked": {"Authorization": f"Bearer {revoked}"},
        "expired": {"Authorization": f"Bearer {expired}"},
        "inactive user": {"Authorization": f"Bearer {inactive}"},
        "empty": {"Authorization": "Bearer "},
    }
    bodies = set()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=env.app), base_url="http://t"
    ) as c:
        for headers in cases.values():
            for method, path, content in (("GET", PATH, b""), ("POST", DECISION, b"{not json")):
                resp = await c.request(method, path, headers=headers, content=content)
                assert_plain_401(resp)
                bodies.add(resp.text)
    assert len(bodies) == 1, "all causes give the same body (no hint)"


async def test_t_pat_2_no_auth_with_an_invalid_body_is_401_not_422(env: Env) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=env.app), base_url="http://t"
    ) as c:
        resp = await c.post(
            DECISION,
            content=b'{"decision": 7, "unknown": 1}',
            headers={"Content-Type": "application/json"},
        )
    assert_plain_401(resp)


async def test_t_pat_2_a_valid_token_with_an_invalid_body_is_422_not_401(env: Env) -> None:
    token = await env.pat(await env.user(["supervisor"]))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=env.app), base_url="http://t"
    ) as c:
        resp = await c.post(
            DECISION, content=b'{"decision": 7}',
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        )  # fmt: skip
    assert resp.status_code != 401


async def test_t_pat_3_roles_changed_in_the_database_apply_to_the_next_request(env: Env) -> None:
    """Roles are read per request, never from the token."""
    auth = importlib.import_module("api.auth")  # the module the implementation creates

    uid = await env.user(["specialist"])
    token = await env.pat(uid)
    factory = async_sessionmaker(env.engine, expire_on_commit=False)
    header = f"Bearer {token}"

    async def roles() -> frozenset[str]:
        async with factory() as s:
            return frozenset((await auth.authenticate(s, header, now=utcnow())).roles)

    assert await roles() == {"specialist"}
    async with env.owner.begin() as c:
        await c.execute(
            text("UPDATE app.users SET roles = ARRAY['finance', 'supervisor'] WHERE id = :u"),
            {"u": uid},
        )
    assert await roles() == {"finance", "supervisor"}
    async with env.owner.begin() as c:
        await c.execute(text("UPDATE app.users SET active = false WHERE id = :u"), {"u": uid})
    with pytest.raises(auth.Unauthenticated):
        await roles()
    assert_plain_401(await env.get(token))


async def test_authenticate_returns_the_user_and_the_pat_id(env: Env) -> None:
    auth = importlib.import_module("api.auth")

    uid = await env.user(["supervisor"])
    async with env.owner.begin() as c:
        pat_id, token = await pg.add_pat(c, uid)
    async with async_sessionmaker(env.engine, expire_on_commit=False)() as s:
        who = await auth.authenticate(s, f"Bearer {token}", now=utcnow())
    assert (who.user_id, who.pat_id) == (uid, pat_id)
    assert isinstance(who.roles, frozenset) and who.roles == {"supervisor"}


async def test_an_expired_token_writes_one_expired_on_use_audit_row(env: Env) -> None:
    now = datetime.now(UTC)
    uid = await env.user()
    token = await env.pat(
        uid, created_at=now - timedelta(days=31), expires_at=now - timedelta(days=1)
    )
    for _ in range(3):
        assert_plain_401(await env.get(token))
    async with env.owner.connect() as c:
        rows = (
            await c.execute(
                text(
                    "SELECT a.action FROM app.pat_audit a JOIN app.personal_access_tokens p ON p.id = a.pat_id"
                    " WHERE p.token_sha256 = :d"
                ),
                {"d": pg.digest(token)},
            )
        ).all()
    assert [r.action for r in rows] == ["expired_on_use"], "one row per PAT, never the token"


async def test_t_sec_5_no_auth_outcome_logs_the_token(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    now = datetime.now(UTC)
    uid = await env.user()
    secrets_ = {
        "ok": await env.pat(uid),
        "revoked": await env.pat(uid, revoked_at=now),
        "expired": await env.pat(
            uid, created_at=now - timedelta(days=31), expires_at=now - timedelta(days=1)
        ),
        "unknown": pg.new_token(),
        "inactive": await env.pat(await env.user(active=False)),
    }
    caplog.set_level("DEBUG")
    bodies: list[str] = []
    with capture_logs() as events:
        for token in secrets_.values():
            resp = await env.get(token)
            bodies.append(resp.text + str(dict(resp.headers)))
    blob = repr(events) + caplog.text + "".join(bodies)
    for name, token in secrets_.items():
        assert token not in blob, f"{name} token leaked into logs or responses"
        assert pg.digest(token) not in blob
    assert "hlpat_" not in repr(events) + caplog.text
