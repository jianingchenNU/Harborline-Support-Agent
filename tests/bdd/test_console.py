# ruff: noqa: F811, F401, PT018
"""features/14_console.feature: sign-in and sessions (M7.B4), the first five scenarios.

The real app in-process on the test database as `app_api` (`fakes.m7b4_env`). The step "the access
token is not stored in the browser" is checked here as far as the API goes (no answer and no
cookie holds the token); what the browser stores is checked by Playwright in M7.B8. The scenarios
about held replies and the specialist queue belong to M7.B6 and the screens.
"""

from __future__ import annotations

import argparse
import importlib
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from pytest_bdd import given, parsers, scenario, then, when

from fakes import m54a_pg as pg
from fakes.m7b4_env import (
    APPROVALS,
    EVIL_ORIGIN,
    LOGOUT,
    ConsoleEnv,
    console_headers,
    cookie_of,
)
from fakes.m54b_env import Req, SigningKeys, User
from fakes.m54b_fixtures import signing_keys  # pytest fixture

FEATURE = "14_console.feature"


@scenario(FEATURE, "An approver signs in and the session is not readable by page scripts")
def test_sign_in_sets_a_cookie_scripts_cannot_read() -> None: ...


@scenario(FEATURE, "An unknown, expired or revoked token gets the same answer")
def test_every_bad_token_gets_the_same_answer() -> None: ...


@scenario(FEATURE, "A signed-out session cannot be used again")
def test_a_signed_out_session_is_dead() -> None: ...


@scenario(FEATURE, "Revoking the access token ends its sessions")
def test_revoking_the_token_ends_its_sessions() -> None: ...


@scenario(FEATURE, "A request from another origin cannot decide an approval")
def test_another_origin_cannot_decide() -> None: ...


class Console:
    """What a scenario remembers: the people by first name, their sessions, the last answer."""

    def __init__(self, env: ConsoleEnv) -> None:
        self.env = env
        self.users: dict[str, User] = {}
        self.sids: dict[str, str] = {}
        self.last: str = ""  # who "his" and "he" refer to
        self.response: httpx.Response | None = None
        self.attempts: list[httpx.Response] = []
        self.sessions_before = 0
        self.request: Req | None = None


@pytest.fixture
def console(run: Callable[[Any], Any], signing_keys: SigningKeys) -> Iterator[Console]:
    async def build() -> ConsoleEnv:
        return ConsoleEnv(signing_keys)

    env = run(build())
    try:
        yield Console(env)
    finally:
        run(env.close())


@given(parsers.parse('the user "{name}" has the role "{role}" and an active access token'))
def _user_with_token(run: Any, console: Console, name: str, role: str) -> None:
    console.users[name] = run(console.env.user([role]))


@when(parsers.parse('"{name}" signs in to the console with his access token'))
def _signs_in(run: Any, console: Console, name: str) -> None:
    console.last = name
    console.response = run(console.env.login(console.users[name].token))


@given(parsers.parse('"{name}" is signed in to the console'))
def _is_signed_in(run: Any, console: Console, name: str) -> None:
    console.last = name
    console.sids[name] = run(console.env.sign_in(console.users[name]))
    assert run(console.env.get(console.sids[name])).status_code != 401


@then("the response sets a session cookie that is HttpOnly, Secure and SameSite=Strict")
def _cookie_flags(console: Console) -> None:
    assert console.response is not None
    assert console.response.status_code == 200, console.response.text
    value, attributes = cookie_of(console.response)
    assert value
    assert "httponly" in attributes and "secure" in attributes
    assert attributes["samesite"].lower() == "strict"


@then("the response body has his name and roles but no token and no session id")
def _body(console: Console) -> None:
    assert console.response is not None
    who = console.users[console.last]
    body = console.response.json()
    assert body == {"user_id": str(who.id), "name": "T 54a", "roles": who.roles}
    value, _ = cookie_of(console.response)
    assert value not in console.response.text
    assert who.token not in console.response.text


@then("the access token is not stored in the browser")
def _token_not_given_back(console: Console) -> None:
    assert console.response is not None
    token = console.users[console.last].token
    assert token not in console.response.text
    assert token not in str(console.response.headers.multi_items())
    assert token not in str(console.response.url)


@when(parsers.re(r"someone signs in with an? (?P<kind>unknown|expired|revoked) token"))
def _bad_token(run: Any, console: Console, kind: str) -> None:
    now = datetime.now(UTC)
    who = next(iter(console.users.values()))
    past: dict[str, Any] = {}
    if kind == "expired":
        past = {"created_at": now - timedelta(days=31), "expires_at": now - timedelta(days=1)}
    elif kind == "revoked":
        past = {"revoked_at": now - timedelta(minutes=1)}
    token = pg.new_token() if kind == "unknown" else run(console.env.another_pat(who, **past))[1]
    if not console.attempts:
        console.sessions_before = run(console.env.session_count())
    console.attempts.append(run(console.env.login(token)))


@then("each attempt gets status 401 with the same body")
def _same_401(console: Console) -> None:
    assert [r.status_code for r in console.attempts] == [401, 401, 401]
    assert len({r.content for r in console.attempts}) == 1
    assert console.attempts[0].json() == {"error": "unauthenticated"}


@then("no session is created")
def _no_session(run: Any, console: Console) -> None:
    assert all("set-cookie" not in r.headers for r in console.attempts)
    assert run(console.env.session_count()) == console.sessions_before


@when(parsers.parse('"{name}" signs out'))
def _signs_out(run: Any, console: Console, name: str) -> None:
    response = run(console.env.post(console.sids[name], LOGOUT))
    assert response.status_code == 204, f"{response.status_code} {response.text}"


@when("the old session cookie is sent again")
def _old_cookie(run: Any, console: Console) -> None:
    console.response = run(console.env.get(console.sids[console.last]))


@then(parsers.parse("the request gets status {status:d}"))
def _status(console: Console, status: int) -> None:
    assert console.response is not None
    assert console.response.status_code == status, console.response.text


@when("his access token is revoked")
def _revoked(run: Any, console: Console) -> None:
    """By the operator script, as in real use."""
    users: Any = importlib.import_module("scripts.users")

    async def revoke() -> None:
        async with console.env.owner.begin() as conn:
            args = argparse.Namespace(id=str(console.users[console.last].pat_id))
            await users.revoke_token(conn, args)

    run(revoke())


@then(parsers.parse("his next console request gets status {status:d}"))
def _next_request(run: Any, console: Console, status: int) -> None:
    response = run(console.env.get(console.sids[console.last]))
    assert response.status_code == status, response.text


@given(parsers.parse('an approval request is pending for the role "{role}"'))
def _pending(run: Any, console: Console, role: str) -> None:
    console.request = run(console.env.request())
    assert console.request is not None
    assert console.request.spec.approvers == [role]


@when("a page on another origin posts an approval decision with his session cookie")
def _cross_origin_decision(run: Any, console: Console) -> None:
    """What a browser sends for a cross-site form or fetch: its own Origin, no custom header."""
    assert console.request is not None
    console.response = run(
        console.env.post(
            console.sids[console.last],
            f"{APPROVALS}/{console.request.id}/decision",
            json={"decision": "approve", "revision": 1},
            headers=console_headers(origin=EVIL_ORIGIN, site="cross-site", console=None),
        )
    )


@then("no decision is recorded")
def _no_decision(run: Any, console: Console) -> None:
    assert console.request is not None
    assert run(console.env.decisions(console.request.id)) == []
    assert run(console.env.row(console.request.id))["status"] == "awaiting_approval"
    assert console.env.enqueuer.resume_attempts == []
