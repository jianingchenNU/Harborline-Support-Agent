# ruff: noqa: F811, F401, PT018
"""M9.1: the one-click sign-in of the public demo (rest-api.md "Public demo").

The real app in-process on the test database as `app_api` (`fakes.m7b4_env`). The public demo is
switched on by settings: a state file, replayed models, the fake ERP, a fixed clock and the demo
database's name (only the name: the session factory is the test database's).

The two demo accounts have fixed addresses. They are created or reset here, never deleted.
"""

from __future__ import annotations

import importlib
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text

from fakes import m54a_pg as pg
from fakes.m7b4_env import (
    APPROVALS,
    EVIL_ORIGIN,
    LOGIN,
    ME,
    Clock,
    ConsoleEnv,
    console_headers,
    cookie_header,
    cookie_of,
    new_sid,
)
from fakes.m54b_env import SigningKeys, Spec, User
from fakes.m54b_fixtures import signing_keys  # pytest fixture

pytestmark = pytest.mark.integration

DEMO = "/v1/auth/demo"
LOGOUT = "/v1/auth/logout"
CLIENT = "X-Harborline-Client"
LABEL = "public-demo"
EMAILS = {"sam": "demo-sam@harborline.example", "fei": "demo-fei@harborline.example"}
ROLES = {"sam": "supervisor", "fei": "finance"}
NAMES = {"sam": "Sam", "fei": "Fei"}
PEOPLE = [
    {"person": "sam", "name": "Sam", "role": "supervisor"},
    {"person": "fei", "name": "Fei", "role": "finance"},
]
NEXT_RESET = "2026-12-25T13:00:00+00:00"
NOT_READY = (503, {"error": "demo_not_ready"})
TOO_MANY = (429, {"error": "too_many_requests"})
NOT_IN_DEMO = (403, {"error": "not_in_public_demo"})


def answer(response: httpx.Response) -> tuple[int, Any]:
    return response.status_code, response.json()


class DemoEnv:
    def __init__(self, keys: SigningKeys, directory: Path, *, on: bool) -> None:
        self.state_file = directory / "state.json"
        self.write_state(json.dumps({"state": "up", "epoch": "e1", "next_reset_at": NEXT_RESET}))
        self.clock = Clock()  # the session clock, which the request limit runs on too
        values: dict[str, Any] = {}
        if on:
            values = {
                "public_demo_state": self.state_file,
                "database_url": SecretStr("postgresql+asyncpg://u:p@h/harborline_demo"),
                "model_mode": "replay",
                "runtime_live_models": False,
                "erp_adapter": "fake",
                "fixed_now": datetime(2026, 12, 14, 9, 0, tzinfo=UTC),
                "anthropic_api_key": None,
            }
        self.env = ConsoleEnv(keys, session_clock=self.clock, **values)

    def write_state(self, content: str) -> None:
        self.state_file.write_text(content, encoding="utf-8")

    # --- the demo accounts ---------------------------------------------------------------------
    async def account(
        self,
        person: str,
        *,
        roles: list[str] | None = None,
        active: bool = True,
        token: bool = True,
    ) -> User:
        """The demo account as wanted: earlier token rows revoked, then one usable `public-demo`
        row (unless `token` is off)."""
        roles = roles or [ROLES[person]]
        async with self.env.owner.begin() as c:
            row = await c.execute(
                text(
                    "INSERT INTO app.users (id, email, name, roles, active)"
                    " VALUES (:id, :e, :n, :r, :a) ON CONFLICT (email) DO UPDATE"
                    " SET name = :n, roles = :r, active = :a RETURNING id"
                ),
                {
                    "id": uuid.uuid4(),
                    "e": EMAILS[person],
                    "n": NAMES[person],
                    "r": roles,
                    "a": active,
                },
            )
            user_id = row.scalar_one()
            await c.execute(
                text(
                    "UPDATE app.personal_access_tokens SET revoked_at = now()"
                    " WHERE user_id = :u AND revoked_at IS NULL"
                ),
                {"u": user_id},
            )
        user = User(user_id, "", uuid.uuid4(), roles)
        if token:
            user.pat_id, user.token = await self.token_row(user)
        return user

    async def token_row(
        self, user: User, *, label: str = LABEL, **times: Any
    ) -> tuple[uuid.UUID, str]:
        async with self.env.owner.begin() as c:
            pat_id, token = await pg.add_pat(c, user.id, **times)
            await c.execute(
                text("UPDATE app.personal_access_tokens SET label = :l WHERE id = :p"),
                {"l": label, "p": pat_id},
            )
        return pat_id, token

    async def take_away(self, person: str) -> None:
        """The account is missing: its row moves to another address."""
        await self.env.owner_sql(
            "UPDATE app.users SET email = :new, active = false WHERE email = :e",
            new=f"gone-{uuid.uuid4().hex}@m9.test",
            e=EMAILS[person],
        )

    async def close(self) -> None:
        await self.env.owner_sql(
            "UPDATE app.personal_access_tokens SET revoked_at = now() WHERE revoked_at IS NULL"
            " AND user_id IN (SELECT id FROM app.users WHERE email IN (:s, :f))",
            s=EMAILS["sam"],
            f=EMAILS["fei"],
        )
        for person in EMAILS:  # another test of this database makes the demo accounts itself
            await self.take_away(person)
        await self.env.close()

    # --- HTTP ------------------------------------------------------------------------------------
    async def choose(
        self,
        person: Any = "sam",
        *,
        address: str | None = None,
        headers: dict[str, str] | None = None,
        sid: str | None = None,
    ) -> httpx.Response:
        sent = dict(console_headers() if headers is None else headers)
        if address is not None:
            sent[CLIENT] = address
        return await self.env.send("POST", DEMO, headers=sent, sid=sid, json={"person": person})

    async def signed_in(self, person: str) -> str:
        response = await self.choose(person)
        assert response.status_code == 200, f"{response.status_code} {response.text}"
        return cookie_of(response)[0]

    async def raw(
        self,
        path: str = APPROVALS,
        *,
        method: str = "GET",
        headers: list[tuple[str, str]] | None = None,
        times: int = 1,
    ) -> list[httpx.Response]:
        """Requests without the console contract check (429 comes before the operation)."""
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.env.app, raise_app_exceptions=False),
            base_url="http://t",
        ) as client:
            return [await client.request(method, path, headers=headers or []) for _ in range(times)]


Make = Callable[..., Awaitable[DemoEnv]]


@pytest.fixture
async def make(signing_keys: SigningKeys, tmp_path: Path) -> AsyncIterator[Make]:
    built: list[DemoEnv] = []

    async def build(*, on: bool = True, accounts: bool = True) -> DemoEnv:
        demo = DemoEnv(signing_keys, tmp_path, on=on)
        built.append(demo)
        if accounts:
            await demo.account("sam")
            await demo.account("fei")
        return demo

    yield build
    for demo in built:
        await demo.close()


@pytest.fixture
async def demo(make: Make) -> DemoEnv:
    return await make()


# --- switched off -----------------------------------------------------------------------------
async def test_off_there_is_no_demo_sign_in_whatever_is_sent(make: Make) -> None:
    off = await make(on=False)
    sam = await off.account("sam")
    before = await off.env.sessions(sam)
    for n in range(12):  # beyond the sign-in limit: still 404, not 429
        response = await off.choose("sam", address="192.0.2.1")
        assert answer(response) == (404, {"error": "not_found"}), n
        assert "set-cookie" not in response.headers
    for body in (b"not json", b"[]", b'{"person": "lee"}', b""):
        response = await off.env.send(
            "POST",
            DEMO,
            headers={**console_headers(), "Content-Type": "application/json"},
            content=body,
        )
        assert answer(response) == (404, {"error": "not_found"}), body
    assert await off.env.sessions(sam) == before
    assert answer(await off.env.send("GET", DEMO)) == (
        200,
        {"on": False, "people": [], "next_reset_at": None},
    )


async def test_off_tokens_work_and_the_client_header_means_nothing(make: Make) -> None:
    off = await make(on=False, accounts=False)
    lee = await off.env.user(["supervisor"])
    sid = await off.env.sign_in(lee)
    assert (await off.env.send("GET", ME, sid=sid)).status_code == 200
    bearer = {"Authorization": f"Bearer {lee.token}", CLIENT: "192.0.2.1"}
    assert (await off.env.send("GET", ME, headers=bearer)).status_code == 200
    responses = await off.raw(DEMO, headers=[(CLIENT, "192.0.2.1")], times=320)
    assert {r.status_code for r in responses} == {200}


# --- switched on: the two people --------------------------------------------------------------
async def test_on_the_two_people_and_the_next_reset_are_named(demo: DemoEnv) -> None:
    public: Any = importlib.import_module("api.public_demo")
    assert (public.SIGN_INS_PER_MINUTE, public.REQUESTS_PER_MINUTE) == (10, 300)
    assert public.CLIENT_HEADER == CLIENT
    body = (await demo.env.send("GET", DEMO)).json()
    assert (body["on"], body["people"]) == (True, PEOPLE)
    assert datetime.fromisoformat(body["next_reset_at"]) == datetime.fromisoformat(NEXT_RESET)
    for unreadable in ("not json", "{}", None):
        if unreadable is None:
            demo.state_file.unlink()
        else:
            demo.write_state(unreadable)
        response = await demo.env.send("GET", DEMO)
        assert answer(response) == (
            200,
            {"on": True, "people": PEOPLE, "next_reset_at": None},
        ), unreadable


@pytest.mark.parametrize("person", ["sam", "fei"])
async def test_a_click_signs_in_that_person_with_the_login_cookie(make: Make, person: str) -> None:
    demo = await make(accounts=False)
    who = await demo.account(person)
    response = await demo.choose(person)
    assert answer(response) == (
        200,
        {"user_id": str(who.id), "name": NAMES[person], "roles": [ROLES[person]]},
    )
    sid, attributes = cookie_of(response)
    assert set(attributes) == {"httponly", "secure", "samesite", "path"}
    assert (attributes["samesite"].lower(), attributes["path"]) == ("strict", "/")
    assert len(sid) == 43
    assert sid not in response.text
    row = await demo.env.session(sid)
    assert (row["user_id"], row["pat_id"]) == (who.id, who.pat_id)
    assert row["created_at"] == demo.clock.now
    assert row["expires_at"] - row["created_at"] == timedelta(minutes=30)
    assert (await demo.env.send("GET", ME, sid=sid)).json()["user_id"] == str(who.id)


async def test_the_newest_usable_public_demo_token_row_carries_the_session(
    demo: DemoEnv,
) -> None:
    now = datetime.now(UTC)
    sam = await demo.account("sam", token=False)
    await demo.token_row(sam, created_at=now - timedelta(days=3))
    wanted, _ = await demo.token_row(sam, created_at=now - timedelta(days=2))
    newer = now - timedelta(days=1)
    await demo.token_row(sam, created_at=newer, revoked_at=now)
    await demo.token_row(sam, created_at=newer, expires_at=now - timedelta(minutes=5))
    await demo.token_row(sam, label="laptop")
    sid = await demo.signed_in("sam")
    assert (await demo.env.session(sid))["pat_id"] == wanted


@pytest.mark.parametrize("busy", [True, False], ids=["active", "idle"])
async def test_thirty_minutes_on_the_real_clock_are_the_most(demo: DemoEnv, busy: bool) -> None:
    sid = await demo.signed_in("sam")
    if busy:
        for minutes in (10, 20):
            demo.clock.at(minutes=minutes)
            assert (await demo.env.get(sid, active=True)).status_code == 200
    demo.clock.at(minutes=30, seconds=-1)
    if busy:
        assert (await demo.env.get(sid, active=True)).status_code == 200
    demo.clock.at(minutes=30)
    assert answer(await demo.env.get(sid, active=True)) == (401, {"error": "unauthenticated"})
    assert (await demo.env.session(sid))["ended_at"] == demo.clock.now


async def test_the_session_of_the_cookie_sent_along_is_ended(demo: DemoEnv) -> None:
    lee = await demo.env.user(["supervisor"])
    foreign = await demo.env.add_session(lee)
    of_sam = cookie_of(await demo.choose("sam", sid=foreign))[0]
    of_fei = cookie_of(await demo.choose("fei", sid=of_sam))[0]
    assert of_sam != of_fei
    for old in (foreign, of_sam):
        assert (await demo.env.session(old))["end_reason"] == "signed_out"
        assert (await demo.env.get(old)).status_code == 401
    assert (await demo.env.session(of_fei))["ended_at"] is None
    assert (await demo.choose("sam", sid=new_sid())).status_code == 200  # an unknown cookie


async def test_the_origin_rule_comes_before_everything_else(demo: DemoEnv) -> None:
    sessions = await demo.env.session_count()
    for n in range(10):
        assert (await demo.choose("sam", address="192.0.2.7")).status_code == 200, n
    refused = [
        console_headers(origin=EVIL_ORIGIN),
        console_headers(console=None),
        console_headers(origin=None, site=None),
        console_headers(site="cross-site"),
    ]
    for headers in refused:
        for person in ("sam", "lee"):  # 403, not 429 and not 422
            response = await demo.choose(person, address="192.0.2.7", headers=headers)
            assert answer(response) == (403, {"error": "origin_not_allowed"}), headers
            assert "set-cookie" not in response.headers
    assert await demo.env.session_count() == sessions + 10


async def test_off_the_origin_rule_comes_before_404(make: Make) -> None:
    off = await make(on=False, accounts=False)
    response = await off.choose("sam", headers=console_headers(origin=EVIL_ORIGIN))
    assert answer(response) == (403, {"error": "origin_not_allowed"})
    assert (await off.env.send("GET", DEMO)).status_code == 200


async def test_no_other_person_and_no_extra_field_gets_in(demo: DemoEnv) -> None:
    lee = await demo.env.user(["admin"])
    sessions = await demo.env.session_count()
    bodies: list[Any] = [
        {"person": "lee"},
        {"person": "SAM"},
        {"person": "sam "},
        {"person": EMAILS["sam"]},
        {"person": str(lee.id)},
        {"person": ["sam"]},
        {"person": None},
        {"person": "sam", "email": "lee@harborline.example"},
        {"person": "sam", "user_id": str(lee.id)},
        {"user_id": str(lee.id)},
        {"access_token": lee.token},
        {},
        ["sam"],
        "sam",
    ]
    sent = [(json.dumps(b).encode(), "application/json") for b in bodies]
    sent += [(b"not json", "application/json"), (b'{"person": "sam"}', "text/plain")]
    for n, (content, media_type) in enumerate(sent):
        headers = {**console_headers(), "Content-Type": media_type, CLIENT: f"198.51.100.{n}"}
        response = await demo.env.send("POST", DEMO, headers=headers, content=content)
        assert answer(response) == (422, {"error": "validation_error"}), content
        assert "set-cookie" not in response.headers
    assert await demo.env.session_count() == sessions


async def test_an_account_that_is_not_exactly_right_is_not_signed_in(demo: DemoEnv) -> None:
    now = datetime.now(UTC)
    old = now - timedelta(days=31)

    async def missing() -> None:
        await demo.take_away("sam")

    async def inactive() -> None:
        await demo.account("sam", active=False)

    async def one_role_too_many() -> None:
        await demo.account("sam", roles=["supervisor", "finance"])

    async def another_role() -> None:
        await demo.account("sam", roles=["finance"])

    async def no_token_row() -> None:
        await demo.take_away("sam")
        await demo.account("sam", token=False)

    async def only_revoked() -> None:
        sam = await demo.account("sam", token=False)
        await demo.token_row(sam, revoked_at=now)

    async def only_expired() -> None:
        sam = await demo.account("sam", token=False)
        await demo.token_row(sam, created_at=old, expires_at=now - timedelta(days=1))

    async def only_another_label() -> None:
        sam = await demo.account("sam", token=False)
        await demo.token_row(sam, label="public-demo-2")

    cases = [
        missing,
        inactive,
        one_role_too_many,
        another_role,
        no_token_row,
        only_revoked,
        only_expired,
        only_another_label,
    ]
    for n, arrange in enumerate(cases):
        await arrange()
        sessions = await demo.env.session_count()
        response = await demo.choose("sam", address=f"203.0.113.{n}")
        assert answer(response) == NOT_READY, arrange.__name__
        assert "set-cookie" not in response.headers, arrange.__name__
        assert await demo.env.session_count() == sessions, arrange.__name__
    await demo.account("sam")
    assert (await demo.choose("sam", address="203.0.113.99")).status_code == 200


# --- switched on: every other way in ----------------------------------------------------------
async def test_on_access_tokens_open_nothing(demo: DemoEnv) -> None:
    lee = await demo.env.user(["supervisor"])
    sam = await demo.account("sam")  # its token is valid and known to this test
    sessions = await demo.env.session_count()
    for who in (lee, sam):
        login = await demo.env.login(who.token)
        assert answer(login) == (404, {"error": "not_found"})
        assert "set-cookie" not in login.headers
        for path in (ME, APPROVALS):
            bearer = {"Authorization": f"Bearer {who.token}"}
            response = await demo.env.send("GET", path, headers=bearer)
            assert answer(response) == (401, {"error": "unauthenticated"}), path
    takeover = f"/v1/tickets/{await demo.env.ticket()}/takeover"
    assert (await demo.env.call(lee, "POST", takeover, {})).status_code == 401
    assert await demo.env.session_count() == sessions


async def test_a_demo_session_reads_and_signs_out(demo: DemoEnv) -> None:
    sid = await demo.signed_in("sam")
    assert (await demo.env.get(sid)).status_code == 200
    assert (await demo.env.post(sid, LOGOUT)).status_code == 204
    assert (await demo.env.session(sid))["end_reason"] == "signed_out"
    assert (await demo.env.get(sid)).status_code == 401


async def test_reject_and_a_changed_amount_are_refused_and_write_nothing(demo: DemoEnv) -> None:
    sid = await demo.signed_in("sam")
    req = await demo.env.request(Spec.credit_note_1150())
    path = f"{APPROVALS}/{req.id}/decision"
    before = (await demo.env.row(req.id), await demo.env.events(req.ticket_id))
    amount = {"action_index": 0, "amount": {"amount_minor": 100_00, "currency": "EUR"}}
    refused: list[dict[str, Any]] = [
        {"decision": "reject", "revision": 1, "comment": "no"},
        {"decision": "edit", "revision": 1, "edited_action": amount},
        {"decision": "edit", "revision": 1},
        {"decision": "approve", "revision": 1, "edited_action": amount},
    ]
    for body in refused:
        assert answer(await demo.env.post(sid, path, json=body)) == NOT_IN_DEMO, body
    unknown = f"{APPROVALS}/{uuid.uuid4()}/decision"  # refused before anything is read
    response = await demo.env.post(sid, unknown, json=refused[0])
    assert answer(response) == NOT_IN_DEMO
    invalid = await demo.env.post(sid, path, json={"decision": "reject", "revision": "x"})
    assert invalid.status_code == 422
    assert (await demo.env.row(req.id), await demo.env.events(req.ticket_id)) == before
    assert await demo.env.decisions(req.id) == []
    assert await demo.env.tokens(req.id) == []
    assert demo.env.enqueuer.resume_attempts == []
    approved = await demo.env.post(sid, path, json={"decision": "approve", "revision": 1})
    assert approved.status_code == 200, approved.text


async def test_a_draft_request_is_refused_and_writes_nothing(demo: DemoEnv) -> None:
    sid = await demo.signed_in("sam")
    ticket = await demo.env.ticket()
    before = (await demo.env.ticket_row(ticket), await demo.env.events(ticket))
    for target in (ticket, uuid.uuid4()):
        response = await demo.env.post(
            sid, f"/v1/tickets/{target}/draft-requests", json={"instruction": "shorter"}
        )
        assert answer(response) == NOT_IN_DEMO
    assert (await demo.env.ticket_row(ticket), await demo.env.events(ticket)) == before
    async with demo.env.owner.connect() as c:
        rows = await c.execute(
            text("SELECT count(*) FROM app.draft_suggestions WHERE ticket_id = :t"), {"t": ticket}
        )
        assert rows.scalar_one() == 0
    assert demo.env.enqueuer.suggestions == []


# --- the request limit ------------------------------------------------------------------------
async def test_an_eleventh_sign_in_within_a_minute_is_refused(demo: DemoEnv) -> None:
    for n in range(10):
        assert (await demo.choose("sam", address="192.0.2.10")).status_code == 200, n
    sessions = await demo.env.session_count()
    response = await demo.choose("fei", address="192.0.2.10")
    assert answer(response) == TOO_MANY
    assert "set-cookie" not in response.headers
    assert await demo.env.session_count() == sessions
    assert (await demo.choose("fei", address="192.0.2.11")).status_code == 200
    demo.clock.at(minutes=2)
    assert (await demo.choose("fei", address="192.0.2.10")).status_code == 200


async def test_one_address_has_300_requests_a_minute_on_the_console_paths(
    demo: DemoEnv,
) -> None:
    one = [(CLIENT, "192.0.2.20")]
    first = await demo.raw(headers=one, times=300)
    assert {r.status_code for r in first} == {401}
    sid = await demo.env.add_session(await demo.env.user(["supervisor"]))
    for path, headers in (
        (APPROVALS, one),
        (APPROVALS, [*one, cookie_header(sid)]),  # also with a session that holds
        (DEMO, one),
        ("/v1/tickets", one),
        ("/v1/live", one),
    ):
        [response] = await demo.raw(path, headers=headers)
        assert answer(response) == TOO_MANY, path
        wait = response.headers["retry-after"]
        assert wait.isdigit() and 1 <= int(wait) <= 60, wait
    [other] = await demo.raw(headers=[(CLIENT, "192.0.2.21")])
    assert other.status_code == 401
    [health] = await demo.raw("/healthz", headers=one)
    assert health.status_code == 200
    demo.clock.at(minutes=2)
    [again] = await demo.raw(headers=one)
    assert again.status_code == 401


async def test_one_address_has_30_changes_a_minute(demo: DemoEnv) -> None:
    """Security review 2026-12-25: the checks of a text take the API's time."""
    one = [(CLIENT, "192.0.2.25")]
    path = "/v1/tickets/x/reply-check"
    first = await demo.raw(path, method="POST", headers=one, times=30)
    assert 429 not in {r.status_code for r in first}
    [response] = await demo.raw(path, method="POST", headers=one)
    assert answer(response) == TOO_MANY
    [read] = await demo.raw(headers=one)
    assert read.status_code == 401  # reading goes on


async def test_an_ipv6_address_counts_by_its_64_bit_prefix(demo: DemoEnv) -> None:
    for host in ("2001:db8:1:2::1", "2001:db8:1:2:ffff:ffff:ffff:ffff", "2001:0DB8:0001:0002::7"):
        sent = await demo.raw(headers=[(CLIENT, host)], times=100)
        assert {r.status_code for r in sent} == {401}, host
    [same] = await demo.raw(headers=[(CLIENT, "2001:db8:1:2:abcd::9")])
    assert same.status_code == 429
    [next_prefix] = await demo.raw(headers=[(CLIENT, "2001:db8:1:3::1")])
    assert next_prefix.status_code == 401


async def test_missing_repeated_and_unreadable_addresses_share_one_count(demo: DemoEnv) -> None:
    repeated = [(CLIENT, "192.0.2.30"), (CLIENT, "192.0.2.31")]
    for headers in ([], repeated, [(CLIENT, "not an address")]):
        sent = await demo.raw(headers=headers, times=100)
        assert {r.status_code for r in sent} == {401}, headers
    for headers in ([], repeated, [(CLIENT, "")], [(CLIENT, "192.0.2.30, 192.0.2.31")]):
        [response] = await demo.raw(headers=headers)
        assert response.status_code == 429, headers
    [named] = await demo.raw(headers=[(CLIENT, "192.0.2.30")])
    assert named.status_code == 401  # the repeated header did not count for this address
