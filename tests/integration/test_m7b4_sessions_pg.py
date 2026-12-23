# ruff: noqa: F811, F401, PT018
"""M7.B4: console sign-in with a personal access token, server-side sessions, origin defence.

The API runs in-process on the test database as `app_api` (`fakes.m7b4_env`). Numbers in the
section titles are the behaviour points of the task brief; rest-api.md "Session (M7.B4)" and
contracts/openapi-console.json are the contract (every answer is checked against it).
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from structlog.testing import capture_logs

from fakes import m54a_pg as pg
from fakes.m7b4_env import (
    ACTIVE,
    APPROVALS,
    EVIL_ORIGIN,
    LOGIN,
    LOGOUT,
    ME,
    Clock,
    ConsoleEnv,
    console_headers,
    cookie_of,
    new_sid,
    sid_digest,
)
from fakes.m54b_env import SigningKeys, Spec, User
from fakes.m54b_fixtures import signing_keys  # pytest fixture

pytestmark = pytest.mark.integration

Make = Callable[..., ConsoleEnv]


@pytest.fixture
async def make(signing_keys: SigningKeys) -> AsyncIterator[Make]:
    envs: list[ConsoleEnv] = []

    def build(**kw: Any) -> ConsoleEnv:
        envs.append(ConsoleEnv(signing_keys, **kw))
        return envs[-1]

    yield build
    for e in envs:
        await e.close()


@pytest.fixture
async def env(make: Make) -> ConsoleEnv:
    return make()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
async def timed(make: Make, clock: Clock) -> ConsoleEnv:
    """An app whose session clock is `clock`."""
    return make(session_clock=clock)


def assert_401(response: httpx.Response) -> None:
    assert response.status_code == 401, f"{response.status_code} {response.text}"
    assert response.json() == {"error": "unauthenticated"}


async def assert_ended(env: ConsoleEnv, sid: str, reason: str) -> dict[str, Any]:
    row = await env.session(sid)
    assert row["end_reason"] == reason
    assert row["ended_at"] is not None
    return row


async def assert_open(env: ConsoleEnv, sid: str) -> dict[str, Any]:
    row = await env.session(sid)
    assert (row["ended_at"], row["end_reason"]) == (None, None)
    return row


# --- 1: signing in ----------------------------------------------------------------------------
async def test_sign_in_answers_the_person_and_sets_the_cookie(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor", "finance"])
    response = await env.login(sam.token)
    assert response.status_code == 200, f"{response.status_code} {response.text}"
    assert response.json() == {
        "user_id": str(sam.id),
        "name": "T 54a",
        "roles": response.json()["roles"],
    }
    assert sorted(response.json()["roles"]) == ["finance", "supervisor"]
    sid, attributes = cookie_of(response)
    assert set(attributes) == {"httponly", "secure", "samesite", "path"}  # no Domain, no lifetime
    assert attributes["samesite"].lower() == "strict"
    assert attributes["path"] == "/"
    assert len(sid) == 43
    visible = response.text + str(
        [(k, v) for k, v in response.headers.multi_items() if k.lower() != "set-cookie"]
    )
    for secret in (sid, sid_digest(sid), sam.token, pg.digest(sam.token), str(sam.pat_id)):
        assert secret not in visible


async def test_only_the_digest_of_the_session_id_is_stored(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    sid = await env.sign_in(sam)
    [row] = await env.sessions(sam)
    assert row["session_sha256"] == sid_digest(sid)
    assert (row["user_id"], row["pat_id"]) == (sam.id, sam.pat_id)
    assert sid not in str(row)
    assert sam.token not in str(row)


async def test_every_sign_in_gives_a_new_session_id(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    sids = [await env.sign_in(sam) for _ in range(3)]
    assert len(set(sids)) == 3
    assert len(await env.sessions(sam)) == 3
    for sid in sids:  # no cookie came with the later logins: nothing was ended
        assert (await env.get(sid)).status_code == 200


async def test_signing_in_with_a_session_cookie_ends_that_session(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    old = await env.sign_in(sam)
    new = await env.sign_in(sam, sid=old)
    assert new != old
    await assert_ended(env, old, "signed_out")
    assert_401(await env.get(old))
    assert (await env.get(new)).status_code == 200


async def test_the_session_of_another_person_in_the_cookie_is_ended_too(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    of_sam = await env.sign_in(sam)
    of_fei = await env.sign_in(fei, sid=of_sam)
    await assert_ended(env, of_sam, "signed_out")
    assert (await env.send("GET", ME, sid=of_fei)).json()["user_id"] == str(fei.id)


async def test_an_ended_or_unknown_cookie_does_not_stop_a_sign_in(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    ended = await env.add_session(sam, ended_reason="signed_out")
    before = await env.session(ended)
    for stale in (ended, new_sid()):
        sid = await env.sign_in(sam, sid=stale)
        assert (await env.get(sid)).status_code == 200
    assert await env.session(ended) == before


async def test_a_failed_sign_in_leaves_the_open_session(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    sid = await env.sign_in(sam)
    assert_401(await env.login(pg.new_token(), sid=sid))
    await assert_open(env, sid)


async def test_every_failed_sign_in_gives_the_same_answer_and_no_session(env: ConsoleEnv) -> None:
    now = datetime.now(UTC)
    sam = await env.user(["supervisor"])
    inactive = await env.user(["supervisor"], active=False)
    _, revoked = await env.another_pat(sam, revoked_at=now - timedelta(minutes=1))
    _, expired = await env.another_pat(
        sam, created_at=now - timedelta(days=31), expires_at=now - timedelta(days=1)
    )
    causes = {
        "malformed": "hlpat_short",
        "empty": "",
        "wrong prefix": "hlpxx_" + sam.token[6:],
        "not ascii": "hlpat_" + "é" * 43,
        "unknown": pg.new_token(),
        "expired": expired,
        "revoked": revoked,
        "inactive user": inactive.token,
    }
    before = await env.session_count()
    answers = []
    for cause, token in causes.items():
        response = await env.login(token)
        assert response.status_code == 401, (cause, response.status_code)
        assert response.json() == {"error": "unauthenticated"}, cause
        assert "set-cookie" not in response.headers, cause
        answers.append((response.content, sorted(response.headers.multi_items())))
    assert all(a == answers[0] for a in answers), "same body and headers for every cause"
    assert await env.session_count() == before


async def test_signing_in_with_an_expired_token_writes_one_audit_row(env: ConsoleEnv) -> None:
    now = datetime.now(UTC)
    sam = await env.user(["supervisor"])
    pat_id, expired = await env.another_pat(
        sam, created_at=now - timedelta(days=31), expires_at=now - timedelta(days=1)
    )
    for _ in range(3):
        assert_401(await env.login(expired))
    async with env.owner.connect() as c:
        rows = await c.execute(
            text("SELECT action FROM app.pat_audit WHERE pat_id = :p"), {"p": pat_id}
        )
        assert [r.action for r in rows] == ["expired_on_use"]


# --- 2: cookie or token -----------------------------------------------------------------------
async def test_me_answers_for_the_cookie_and_for_the_access_token(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    sid = await env.sign_in(sam)
    by_cookie = await env.send("GET", ME, sid=sid)
    by_token = await env.send("GET", ME, headers={"Authorization": f"Bearer {sam.token}"})
    assert by_cookie.status_code == by_token.status_code == 200
    expected = {"user_id": str(sam.id), "name": "T 54a", "roles": ["supervisor"]}
    assert by_cookie.json() == by_token.json() == expected


async def test_the_cookie_opens_the_protected_paths(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    sid = await env.sign_in(sam)
    assert (await env.get(sid)).status_code == 200
    ticket = await env.ticket()
    taken = await env.post(sid, f"/v1/tickets/{ticket}/takeover")
    assert taken.status_code == 200, taken.text
    assert await env.takeovers(ticket) == [sam.id]


async def test_other_cookies_beside_the_session_cookie_do_no_harm(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    sid = await env.sign_in(sam)
    response = await env.send(
        "GET",
        APPROVALS,
        headers={"Cookie": f"theme=dark; __Host-hl_session={sid}; other={'x' * 43}"},
    )
    assert response.status_code == 200, response.text


async def test_token_and_cookie_together_are_401_and_change_nothing(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    sid = await env.sign_in(sam)
    both = {"Authorization": f"Bearer {sam.token}"}
    assert_401(await env.send("GET", APPROVALS, headers=both, sid=sid))
    assert_401(await env.send("POST", LOGOUT, headers={**console_headers(), **both}, sid=sid))
    await assert_open(env, sid)


async def test_an_unknown_session_id_is_401(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    sid = await env.sign_in(sam)
    assert_401(await env.get(new_sid()))
    await assert_open(env, sid)


# --- 3: the session check on every request ----------------------------------------------------
async def revoke(env: ConsoleEnv, who: User) -> None:
    await env.owner_sql(
        "UPDATE app.personal_access_tokens SET revoked_at = now() WHERE id = :p", p=who.pat_id
    )


async def deactivate(env: ConsoleEnv, who: User) -> None:
    await env.owner_sql("UPDATE app.users SET active = false WHERE id = :u", u=who.id)


@pytest.mark.parametrize(
    ("change", "reason"), [(revoke, "token_revoked"), (deactivate, "user_inactive")]
)
async def test_a_change_between_two_requests_ends_the_session(
    env: ConsoleEnv,
    change: Callable[[ConsoleEnv, User], Awaitable[None]],
    reason: str,
) -> None:
    sam = await env.user(["supervisor"])
    sid = await env.sign_in(sam)
    assert (await env.get(sid)).status_code == 200
    await change(env, sam)
    assert_401(await env.get(sid))
    first = await assert_ended(env, sid, reason)
    for path in (APPROVALS, ME):  # ended once: the database refuses to touch an ended row
        assert_401(await env.send("GET", path, sid=sid))
    assert_401(await env.post(sid, LOGOUT))
    assert await env.session(sid) == first


async def test_expiry_of_the_access_token_ends_its_sessions(make: Make) -> None:
    service = Clock()
    env = make(clock=service)
    sam = await env.user(["supervisor"])
    sid = await env.sign_in(sam)
    service.at(days=29)
    assert (await env.get(sid)).status_code == 200
    service.at(days=31)
    assert_401(await env.get(sid))
    await assert_ended(env, sid, "token_expired")


async def test_a_session_whose_token_belongs_to_somebody_else_is_refused(
    env: ConsoleEnv,
) -> None:
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    own = await env.add_session(sam)
    assert (await env.get(own)).status_code == 200  # a row written by hand is a real session
    assert_401(await env.get(await env.add_session(sam, pat_id=fei.pat_id)))


async def test_roles_come_from_the_database_on_every_request(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    sid = await env.sign_in(sam)
    assert (await env.get(sid)).status_code == 200
    await env.owner_sql("UPDATE app.users SET roles = ARRAY['specialist'] WHERE id = :u", u=sam.id)
    assert (await env.send("GET", ME, sid=sid)).json()["roles"] == ["specialist"]
    refused = await env.get(sid)
    assert (refused.status_code, refused.json()) == (403, {"error": "role_not_permitted"})
    await assert_open(env, sid)


async def test_the_session_is_checked_before_routing_and_body_validation(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    sid = await env.sign_in(sam)
    decision = f"{APPROVALS}/{uuid.uuid4()}/decision"
    unrouted = "/v1/tickets/x/y/z"
    assert (await env.post(sid, decision, json={"decision": 7})).status_code == 422
    assert (await env.get(sid, unrouted)).status_code == 404
    await revoke(env, sam)
    assert_401(await env.post(sid, decision, json={"decision": 7}))
    assert_401(await env.get(sid, unrouted))


async def test_two_requests_at_once_on_a_dead_session_give_no_500(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    for _ in range(3):
        _, token = await env.another_pat(sam)
        response = await env.login(token)
        assert response.status_code == 200, response.text
        sid, _attributes = cookie_of(response)
        await env.owner_sql(
            "UPDATE app.personal_access_tokens SET revoked_at = now() WHERE token_sha256 = :d",
            d=pg.digest(token),
        )
        responses = await asyncio.gather(*(env.get(sid) for _ in range(8)))
        assert [r.status_code for r in responses] == [401] * 8
        await assert_ended(env, sid, "token_revoked")


async def test_sign_out_twice_at_once_gives_no_500(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    for _ in range(3):
        sid = await env.sign_in(sam)
        responses = await asyncio.gather(*(env.post(sid, LOGOUT) for _ in range(6)))
        statuses = {r.status_code for r in responses}
        assert 204 in statuses and statuses <= {204, 401}, statuses
        await assert_ended(env, sid, "signed_out")


# --- 4: the two clocks ------------------------------------------------------------------------
async def test_a_session_runs_on_the_real_clock_while_the_service_clock_stands(
    make: Make,
) -> None:
    """The demo: the service clock is fixed; sessions are not on it, the token expiry is."""
    now = datetime.now(UTC)
    service = Clock(now - timedelta(days=15))
    env = make(clock=service)
    sam = await env.user(["supervisor"])
    # over by the real clock, valid by the service clock
    _, token = await env.another_pat(
        sam, created_at=now - timedelta(days=20), expires_at=now - timedelta(days=10)
    )
    response = await env.login(token)
    assert response.status_code == 200, response.text
    sid, _ = cookie_of(response)
    assert (await env.get(sid)).status_code == 200
    row = await env.session(sid)
    for column in ("created_at", "last_seen_at"):
        assert abs(row[column] - datetime.now(UTC)) < timedelta(minutes=1), column
    assert row["expires_at"] - row["created_at"] == timedelta(hours=8)


async def test_the_session_times_come_from_the_session_clock(
    timed: ConsoleEnv, clock: Clock
) -> None:
    clock.now = clock.start = datetime(2027, 3, 1, 9, 0, tzinfo=UTC)
    sam = await timed.user(["supervisor"])
    sid = await timed.sign_in(sam)
    row = await timed.session(sid)
    assert (row["created_at"], row["last_seen_at"]) == (clock.now, clock.now)
    assert row["expires_at"] == clock.now + timedelta(hours=8)


@pytest.mark.parametrize("active", [False, True])
async def test_thirty_minutes_idle_end_the_session(
    timed: ConsoleEnv, clock: Clock, active: bool
) -> None:
    sam = await timed.user(["supervisor"])
    sid = await timed.sign_in(sam)
    clock.at(minutes=30)
    assert_401(await timed.get(sid, active=active))  # the header cannot bring it back
    await assert_ended(timed, sid, "idle_timeout")


async def test_just_under_thirty_minutes_idle_the_session_lives(
    timed: ConsoleEnv, clock: Clock
) -> None:
    sam = await timed.user(["supervisor"])
    sid = await timed.sign_in(sam)
    clock.at(minutes=30, seconds=-1)
    assert (await timed.get(sid)).status_code == 200
    await assert_open(timed, sid)


async def test_activity_cannot_prolong_a_session_over_eight_hours(
    timed: ConsoleEnv, clock: Clock
) -> None:
    sam = await timed.user(["supervisor"])
    sid = await timed.sign_in(sam)
    for minute in range(29, 8 * 60, 29):
        clock.at(minutes=minute)
        assert (await timed.get(sid, active=True)).status_code == 200, minute
    clock.at(hours=8, seconds=-1)
    assert (await timed.get(sid, active=True)).status_code == 200
    clock.at(hours=8)
    assert_401(await timed.get(sid, active=True))
    row = await assert_ended(timed, sid, "expired")
    assert row["expires_at"] == clock.start + timedelta(hours=8), "never moved"


async def test_polling_for_31_minutes_ends_the_session(timed: ConsoleEnv, clock: Clock) -> None:
    """The console reads every 5 seconds; a forgotten tab must not stay signed in."""
    sam = await timed.user(["supervisor"])
    sid = await timed.sign_in(sam)
    for second in range(5, 31 * 60 + 1, 5):
        clock.at(seconds=second)
        status = (await timed.get(sid)).status_code
        assert status == (200 if second < 30 * 60 else 401), second
        if second == 30 * 60 - 5:
            assert (await timed.session(sid))["last_seen_at"] == clock.start
    await assert_ended(timed, sid, "idle_timeout")


# --- 5: what moves last_seen_at ---------------------------------------------------------------
async def test_the_active_header_moves_last_seen_at_most_once_a_minute(
    timed: ConsoleEnv, clock: Clock
) -> None:
    sam = await timed.user(["supervisor"])
    sid = await timed.sign_in(sam)

    async def seen_after(second: int) -> datetime:
        clock.at(seconds=second)
        assert (await timed.get(sid, active=True)).status_code == 200
        return (await timed.session(sid))["last_seen_at"]

    start = clock.start
    assert await seen_after(59) == start
    assert await seen_after(60) == start + timedelta(seconds=60)
    assert await seen_after(119) == start + timedelta(seconds=60)
    assert await seen_after(120) == start + timedelta(seconds=120)


async def test_a_post_moves_last_seen(timed: ConsoleEnv, clock: Clock) -> None:
    sam = await timed.user(["supervisor"])
    sid = await timed.sign_in(sam)
    ticket = await timed.ticket()
    clock.at(minutes=29)
    assert (await timed.post(sid, f"/v1/tickets/{ticket}/takeover")).status_code == 200
    assert (await timed.session(sid))["last_seen_at"] == clock.now
    clock.at(minutes=58)
    assert (await timed.get(sid)).status_code == 200


@pytest.mark.parametrize("value", [None, "0", "true", ""])
async def test_a_get_without_the_active_header_moves_nothing(
    timed: ConsoleEnv, clock: Clock, value: str | None
) -> None:
    sam = await timed.user(["supervisor"])
    sid = await timed.sign_in(sam)
    clock.at(minutes=10)
    headers = {} if value is None else {ACTIVE: value}
    assert (await timed.send("GET", APPROVALS, headers=headers, sid=sid)).status_code == 200
    assert (await timed.send("GET", ME, headers=headers, sid=sid)).status_code == 200
    assert (await timed.session(sid))["last_seen_at"] == clock.start


async def test_a_post_refused_for_its_origin_moves_nothing(timed: ConsoleEnv, clock: Clock) -> None:
    sam = await timed.user(["supervisor"])
    sid = await timed.sign_in(sam)
    ticket = await timed.ticket()
    clock.at(minutes=29)
    refused = await timed.post(
        sid,
        f"/v1/tickets/{ticket}/takeover",
        headers={**console_headers(origin=EVIL_ORIGIN), ACTIVE: "1"},
    )
    assert refused.status_code == 403, refused.text
    assert (await timed.session(sid))["last_seen_at"] == clock.start
    assert await timed.takeovers(ticket) == []
    clock.at(minutes=30)
    assert_401(await timed.get(sid))


# --- 6: origin --------------------------------------------------------------------------------
@pytest.mark.parametrize("left_out", ["origin", "site"])
async def test_one_of_origin_and_fetch_site_is_enough(env: ConsoleEnv, left_out: str) -> None:
    headers = console_headers(**{left_out: None})
    sam = await env.user(["supervisor"])
    response = await env.login(sam.token, headers=headers)
    assert response.status_code == 200, response.text
    sid, _ = cookie_of(response)
    ticket = await env.ticket()
    taken = await env.post(sid, f"/v1/tickets/{ticket}/takeover", headers=headers)
    assert taken.status_code == 200, taken.text


async def test_a_configured_origin_signs_in(make: Make) -> None:
    env = make(console_origin="https://console.harborline.example")
    sam = await env.user(["supervisor"])
    response = await env.login(
        sam.token, headers=console_headers(origin="https://console.harborline.example")
    )
    assert response.status_code == 200, response.text


async def test_a_read_has_no_origin_rule(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    sid = await env.sign_in(sam)
    response = await env.send("GET", APPROVALS, headers={"Origin": EVIL_ORIGIN}, sid=sid)
    assert response.status_code == 200, response.text


async def test_a_request_with_an_access_token_has_no_origin_rule(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    ticket = await env.ticket()
    response = await env.send(
        "POST",
        f"/v1/tickets/{ticket}/takeover",
        headers={"Authorization": f"Bearer {sam.token}", "Origin": EVIL_ORIGIN},
    )
    assert response.status_code == 200, response.text


async def test_a_refused_sign_in_from_another_origin_writes_nothing(env: ConsoleEnv) -> None:
    now = datetime.now(UTC)
    sam = await env.user(["supervisor"])
    pat_id, expired = await env.another_pat(
        sam, created_at=now - timedelta(days=31), expires_at=now - timedelta(days=1)
    )
    open_sid = await env.add_session(sam)
    for token in (sam.token, expired):
        response = await env.login(token, headers=console_headers(origin=EVIL_ORIGIN), sid=open_sid)
        assert (response.status_code, response.json()) == (403, {"error": "origin_not_allowed"})
        assert "set-cookie" not in response.headers
    assert len(await env.sessions(sam)) == 1
    await assert_open(env, open_sid)
    async with env.owner.connect() as c:
        rows = await c.execute(
            text("SELECT action FROM app.pat_audit WHERE pat_id = :p"), {"p": pat_id}
        )
        assert rows.all() == []


async def test_a_decision_from_the_wrong_origin_writes_nothing(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    sid = await env.sign_in(sam)
    req = await env.request()
    row_before = await env.row(req.id)
    ticket_before = await env.ticket_row(req.ticket_id)
    refused = await env.post(
        sid,
        f"{APPROVALS}/{req.id}/decision",
        json={"decision": "approve", "revision": 1},
        headers=console_headers(origin="http://localhost:8069", site="same-site"),
    )
    assert (refused.status_code, refused.json()) == (403, {"error": "origin_not_allowed"})
    assert await env.row(req.id) == row_before
    assert await env.ticket_row(req.ticket_id) == ticket_before
    assert await env.decisions(req.id) == []
    assert await env.events(req.ticket_id) == []
    assert await env.tokens(req.id) == []
    assert env.enqueuer.resume_attempts == []


async def test_a_key_given_in_a_session_records_the_token_and_outlives_the_session(
    env: ConsoleEnv,
) -> None:
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    sid = await env.sign_in(sam)
    req = await env.request(Spec.refund_2400())
    first = await env.post(
        sid, f"{APPROVALS}/{req.id}/decision", json={"decision": "approve", "revision": 1}
    )
    assert first.status_code == 200, first.text
    [decision] = await env.decisions(req.id)
    assert (decision["user_id"], decision["pat_id"]) == (sam.id, sam.pat_id)
    assert (await env.post(sid, LOGOUT)).status_code == 204
    second = await env.decide(fei, req.id)
    assert second.status_code == 200, second.text
    assert (await env.row(req.id))["status"] == "approved", "the first key still counts"
    assert len(await env.decisions(req.id)) == 2


# --- 8: sign-out and me -----------------------------------------------------------------------
async def test_sign_out_ends_the_session_and_clears_the_cookie(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    sid = await env.sign_in(sam)
    response = await env.post(sid, LOGOUT)
    assert response.status_code == 204, f"{response.status_code} {response.text}"
    assert response.content == b""
    value, attributes = cookie_of(response)
    assert value == ""
    assert {"httponly", "secure", "samesite", "path"} <= set(attributes)
    assert "domain" not in attributes
    assert attributes["samesite"].lower() == "strict"
    assert attributes["path"] == "/"
    assert attributes.get("max-age") == "0" or "expires" in attributes
    await assert_ended(env, sid, "signed_out")
    assert_401(await env.get(sid))
    assert_401(await env.post(sid, LOGOUT))


async def test_sign_out_leaves_the_other_session(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    one, two = await env.sign_in(sam), await env.sign_in(sam)
    assert (await env.post(one, LOGOUT)).status_code == 204
    assert_401(await env.get(one))
    assert (await env.get(two)).status_code == 200
    await assert_open(env, two)


async def test_sign_out_with_an_access_token_is_401(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    sid = await env.sign_in(sam)
    headers = {**console_headers(), "Authorization": f"Bearer {sam.token}"}
    assert_401(await env.send("POST", LOGOUT, headers=headers))
    await assert_open(env, sid)


async def test_sign_out_from_another_origin_ends_nothing(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    sid = await env.sign_in(sam)
    refused = await env.post(sid, LOGOUT, headers=console_headers(origin=EVIL_ORIGIN))
    assert (refused.status_code, refused.json()) == (403, {"error": "origin_not_allowed"})
    assert "set-cookie" not in refused.headers
    await assert_open(env, sid)


# --- 9: every answer --------------------------------------------------------------------------
async def test_no_answer_may_be_stored_or_sniffed(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    lee = await env.user(["specialist"])
    login = await env.login(sam.token)
    assert login.status_code == 200, login.text
    sid, _ = cookie_of(login)
    of_lee = await env.sign_in(lee)
    ticket = await env.ticket()
    unknown = f"{APPROVALS}/{uuid.uuid4()}"
    answers = {
        200: [
            login,
            await env.send("GET", ME, sid=sid),
            await env.get(sid),
            await env.send("GET", APPROVALS, headers={"Authorization": f"Bearer {sam.token}"}),
            await env.post(sid, f"/v1/tickets/{ticket}/takeover"),
        ],
        401: [await env.login(pg.new_token()), await env.get(new_sid())],
        403: [
            await env.get(of_lee),
            await env.post(sid, LOGOUT, headers=console_headers(origin=EVIL_ORIGIN)),
        ],
        404: [await env.get(sid, unknown), await env.get(sid, "/v1/tickets/x/y/z")],
        422: [await env.post(sid, f"{unknown}/decision", json={"decision": 7})],
        204: [await env.post(sid, LOGOUT)],
    }
    for status, responses in answers.items():
        for response in responses:
            url = response.request.url.path
            assert response.status_code == status, (url, response.status_code)
            assert response.headers.get("cache-control") == "no-store", (status, url)
            assert response.headers.get("x-content-type-options") == "nosniff", (status, url)


# --- 10: scripts/users.py ---------------------------------------------------------------------
def users_cli() -> Any:
    return importlib.import_module("scripts.users")


async def test_revoke_token_ends_the_open_sessions_of_that_token(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    other_pat, _ = await env.another_pat(sam)
    one, two = await env.add_session(sam), await env.add_session(sam)
    kept = await env.add_session(sam, pat_id=other_pat)
    ended = await env.add_session(sam, ended_reason="idle_timeout")
    ended_before = await env.session(ended)
    async with env.owner.begin() as conn:
        await users_cli().revoke_token(conn, argparse.Namespace(id=str(sam.pat_id)))
    for sid in (one, two):
        await assert_ended(env, sid, "token_revoked")
    await assert_open(env, kept)
    assert await env.session(ended) == ended_before


async def test_deactivate_ends_every_open_session_of_the_user(env: ConsoleEnv) -> None:
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    other_pat, _ = await env.another_pat(sam)
    of_sam = [await env.add_session(sam), await env.add_session(sam, pat_id=other_pat)]
    of_fei = await env.add_session(fei)
    ended = await env.add_session(sam, ended_reason="signed_out")
    ended_before = await env.session(ended)
    async with env.owner.connect() as c:
        email = (
            await c.execute(text("SELECT email FROM app.users WHERE id = :u"), {"u": sam.id})
        ).scalar_one()
    for _ in range(2):  # a second run finds nothing to end and does not fail
        async with env.owner.begin() as conn:
            await users_cli().deactivate(conn, argparse.Namespace(email=email))
    for sid in of_sam:
        await assert_ended(env, sid, "user_inactive")
    await assert_open(env, of_fei)
    assert await env.session(ended) == ended_before


@pytest.mark.parametrize("command", ["revoke_token", "deactivate"])
async def test_the_sessions_end_in_the_transaction_of_the_command(
    env: ConsoleEnv, command: str
) -> None:
    sam = await env.user(["supervisor"])
    sid = await env.add_session(sam)
    async with env.owner.connect() as conn:
        trans = await conn.begin()
        email = (
            await conn.execute(text("SELECT email FROM app.users WHERE id = :u"), {"u": sam.id})
        ).scalar_one()
        args = argparse.Namespace(id=str(sam.pat_id), email=email)
        await getattr(users_cli(), command)(conn, args)
        inside = (
            await conn.execute(
                text("SELECT ended_at FROM app.user_sessions WHERE session_sha256 = :d"),
                {"d": sid_digest(sid)},
            )
        ).scalar_one()
        assert inside is not None
        await trans.rollback()
    await assert_open(env, sid)


# --- 11: nothing secret anywhere --------------------------------------------------------------
async def test_no_log_answer_or_metric_holds_a_secret(
    env: ConsoleEnv,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    now = datetime.now(UTC)
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    _, expired = await env.another_pat(
        sam, created_at=now - timedelta(days=31), expires_at=now - timedelta(days=1)
    )
    unknown = pg.new_token()
    caplog.set_level("DEBUG")
    responses: list[httpx.Response] = []
    sids: list[str] = []
    set_cookies: list[str] = []
    with capture_logs() as events:
        for who in (sam, fei):
            login = await env.login(who.token)
            assert login.status_code == 200, f"sign-in answered {login.status_code}"
            sids.append(cookie_of(login)[0])
            set_cookies.extend(login.headers.get_list("set-cookie"))
            responses.append(login)
        sid, of_fei = sids
        req = await env.request()
        for token in (unknown, expired):
            responses.append(await env.login(token))
        responses += [
            await env.login(sam.token, headers=console_headers(origin=EVIL_ORIGIN)),
            await env.send("POST", LOGIN, headers=console_headers(), content=sam.token.encode()),
            await env.send("GET", ME, sid=sid),
            await env.get(sid, active=True),
            await env.send(
                "GET", APPROVALS, headers={"Authorization": f"Bearer {sam.token}"}, sid=sid
            ),
            await env.get(sid, "/v1/tickets/x/y/z"),
            await env.post(
                sid, f"{APPROVALS}/{req.id}/decision", json={"decision": "approve", "revision": 1}
            ),
        ]
        await revoke(env, fei)
        responses.append(await env.get(of_fei))
        responses.append(await env.post(sid, LOGOUT))
        responses.append(await env.get(sid))
        metrics = await env.send("GET", "/metrics")
    out = capsys.readouterr()
    visible = "".join(
        r.text + str([(k, v) for k, v in r.headers.multi_items() if k.lower() != "set-cookie"])
        for r in responses
    )
    blob = repr(events) + caplog.text + out.out + out.err + visible + metrics.text
    secrets_ = [sam.token, fei.token, expired, unknown, *sids]
    for secret in secrets_:
        assert secret not in blob
    for sid_ in sids:
        assert sid_digest(sid_) not in blob
    for token in (sam.token, fei.token, expired, unknown):
        assert pg.digest(token) not in blob
    assert all(sam.token not in c and fei.token not in c for c in set_cookies)
