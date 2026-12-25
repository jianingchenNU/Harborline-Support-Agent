# ruff: noqa: PT018, S608 - ids and names made here, never input
"""Steps of 18_public_demo.feature, for `from fakes.public_demo_steps import *` next to
`fakes.console_steps`. The API is the real one with the settings of infra/compose.prod.yml on the
test database; the hourly reset runs on two throwaway databases. What the pages say and switch off
is tested in `apps/console/tests/public-demo.test.tsx`; here the API gives the page its reason."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from email import message_from_bytes, policy
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from pydantic import SecretStr
from pytest_bdd import given, parsers, then, when
from sqlalchemy import text

from common import demo_database
from common.webhook import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign
from fakes import m54a_pg as pg
from fakes.console_steps import Console
from fakes.llm_api import REPO
from fakes.m7b4_env import console_headers, cookie_of
from fakes.m7b6_env import path, query, ticket_of
from fakes.m54b_env import SigningKeys, User
from fakes.m54c_env import World
from fakes.m64_demo_db import demo_db
from fakes.reply_steps import get, post, run_queued_jobs
from worker.public_reset import reset_once

DEMO = "/v1/auth/demo"
ACCOUNTS = {
    "sam": ("demo-sam@harborline.example", "Sam", "supervisor"),
    "fei": ("demo-fei@harborline.example", "Fei", "finance"),
}
VISITOR_TEXT = "I was here, the words of a visitor"
PAGE_TEST = REPO / "apps" / "console" / "tests" / "public-demo.test.tsx"
COMPOSE = REPO / "infra" / "compose.prod.yml"


async def _accounts(owner: Any) -> dict[str, User]:
    """The two accounts, each with one `public-demo` token row; rows of earlier tests stay."""
    users: dict[str, User] = {}
    async with owner.begin() as c:
        for person, (email, name, role) in ACCOUNTS.items():
            row = await c.execute(
                text(
                    "INSERT INTO app.users (id, email, name, roles, active)"
                    " VALUES (:id, :e, :n, :r, true) ON CONFLICT (email) DO UPDATE"
                    " SET name = :n, roles = :r, active = true RETURNING id"
                ),
                {"id": uuid.uuid4(), "e": email, "n": name, "r": [role]},
            )
            user_id = row.scalar_one()
            pat_id, _ = await pg.add_pat(c, user_id)
            await c.execute(
                text("UPDATE app.personal_access_tokens SET label = 'public-demo' WHERE id = :p"),
                {"p": pat_id},
            )
            users[person] = User(user_id, "", pat_id, [role])
    return users


@pytest.fixture
def accounts(run: Any, console: Console) -> Iterator[None]:
    """The two accounts for one scenario. Their addresses are fixed, and another test of this
    database makes the same accounts itself: afterwards the rows move to other addresses."""
    console.users |= run(_accounts(console.env.owner))
    yield
    for email, _, _ in ACCOUNTS.values():
        run(
            console.env.owner_sql(
                "UPDATE app.users SET email = :new, active = false WHERE email = :e",
                new=f"gone-{uuid.uuid4().hex}@m9.test",
                e=email,
            )
        )


def _start(console: Console, state_file: Path) -> None:
    console.env.start_app(
        public_demo_state=state_file,
        database_url=SecretStr("postgresql+asyncpg://u:p@h/harborline_demo"),  # the name only
        model_mode="replay",
        runtime_live_models=False,
        erp_adapter="fake",
        fixed_now=datetime(2026, 12, 8, 10, tzinfo=UTC),
        anthropic_api_key=None,
    )


async def _chooses(console: Console, person: str) -> httpx.Response:
    return await console.env.send("POST", DEMO, headers=console_headers(), json={"person": person})


@given("the public demo is running")
def _running(console: Console, tmp_path: Path, accounts: None) -> None:
    state = tmp_path / "state.json"
    up = {"state": "up", "epoch": "e1", "next_reset_at": "2026-12-25T13:00:00+00:00"}
    state.write_text(json.dumps(up), encoding="utf-8")
    _start(console, state)


@given("the public demo is switched off")
def _off(accounts: None) -> None:
    """The API of the scenario starts without a state file."""


@given(parsers.parse('a visitor is signed in as "{person}"'))
@when(parsers.parse('a visitor chooses "{person}" on the sign-in page'))
def _signs_in(run: Any, console: Console, person: str) -> None:
    response = run(_chooses(console, person))
    assert response.status_code == 200, response.text
    console.last, console.response = person, response
    console.sids[person], _ = cookie_of(response)


@then(parsers.parse('the visitor is signed in as "{person}" with the role "{role}"'))
def _is(run: Any, console: Console, person: str, role: str) -> None:
    me = get(run, console, person, "/v1/auth/me").json()
    assert me == {"user_id": str(console.users[person].id), "name": "Sam", "roles": [role]}


@then("the page says that the company is fictional and the answers are recorded")
def _says_so(run: Any, console: Console) -> None:
    assert run(console.env.send("GET", DEMO)).json()["on"] is True
    assert "The company is fictional and the answers are recorded." in PAGE_TEST.read_text()


# --- switched off --------------------------------------------------------------------------------
@when(parsers.parse('a visitor asks for a session as "{person}" without a token'))
def _asks(run: Any, console: Console, person: str) -> None:
    console.response = run(_chooses(console, person))


@then(parsers.parse("the request gets status {status:d}"))
def _status(console: Console, status: int) -> None:
    assert console.response is not None
    assert console.response.status_code == status
    assert "set-cookie" not in console.response.headers


@then("the sign-in page asks for an access token")
def _token_page(run: Any, console: Console) -> None:
    demo = run(console.env.send("GET", DEMO)).json()
    assert demo == {"on": False, "people": [], "next_reset_at": None}
    assert "outside the public demo the sign-in page asks for an access token" in (
        PAGE_TEST.read_text()
    )


# --- the damage claim ----------------------------------------------------------------------------
async def _claim(console: Console, tmp_path: Path, keys: SigningKeys) -> None:
    """A buyer's claim, run by the graph until it asks for the first of two approvals."""
    world = await World.open(tmp_path, keys, api=console.env, autonomy_for=lambda _i: "L0")
    console.world = world
    console.ids, model = await world.claim_mail("1150.00", with_claim=False)
    console.ticket = uuid.UUID(console.ids["ticket_id"])
    worker = await world.worker("W1", model=model)
    assert await worker.inbound(console.ids["message_id"]) == "parked"
    console.port = worker.deps.outbound
    console.approval = await world.the_request(console.ids["message_id"], 0)


def _approve(run: Any, console: Console, action: str) -> str:
    """The visitor approves; then the worker goes on, as the queued job makes it."""
    url = f"/v1/approvals/{console.approval}"
    shown = get(run, console, console.last, url).json()
    assert [a["action_type"] for a in shown["actions"]] == [action]
    body = {"decision": "approve", "revision": shown["revision"]}
    response = post(run, console, console.last, f"{url}/decision", body)
    assert response.status_code == 200, response.text
    assert console.world is not None
    return run(console.world.resume(console.approval))


@when("the visitor approves the claim and the credit note")
def _approves(run: Any, console: Console, tmp_path: Path, signing_keys: SigningKeys) -> None:
    run(_claim(console, tmp_path, signing_keys))
    assert console.world is not None
    assert _approve(run, console, "create_claim") == "parked"
    console.approval = run(console.world.the_request(console.ids["message_id"], 1))
    assert _approve(run, console, "issue_credit_note") == "processed"
    assert len(run(console.world.mcp.credit_notes())) == 1


@when("the visitor releases the reply")
def _releases(run: Any, console: Console) -> None:
    held = get(run, console, console.last, f"/v1/tickets/{console.ticket}").json()["held_reply"]
    assert held is not None, run(ticket_of(console.env, console.ticket))
    assert console.port.sent == []
    url = path(console.ticket, held["draft_id"], "release")
    response = post(run, console, console.last, url, {})
    assert response.status_code == 200, response.text
    run_queued_jobs(run, console)


@then("the ticket is resolved")
def _resolved(run: Any, console: Console) -> None:
    assert run(ticket_of(console.env, console.ticket))["status"] == "resolved"


@then("the reply is only in the test mailbox")
def _only_there(console: Console) -> None:
    """One mail through the worker's one port, and that port can reach nothing but Mailpit."""
    assert console.world is not None
    assert [m.to for m in console.port.sent] == [console.world.durable.address]
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    worker = compose["services"]["worker"]
    assert worker["environment"]["SMTP_HOST"] == "mailpit"
    assert worker["networks"] == ["inside"] and compose["networks"]["inside"]["internal"] is True


# --- what has no recorded answer -----------------------------------------------------------------
@when("the visitor opens the damage claim")
def _opens(run: Any, console: Console, tmp_path: Path, signing_keys: SigningKeys) -> None:
    run(_claim(console, tmp_path, signing_keys))
    get(run, console, console.last, f"/v1/approvals/{console.approval}")


@then('"Reject", "Change the amount" and "Draft with AI" are switched off')
def _switched_off(run: Any, console: Console) -> None:
    assert run(console.env.send("GET", DEMO)).json()["on"] is True  # what the page goes by
    page = PAGE_TEST.read_text()
    for button in ("Reject…", "Change the amount…", "Draft with AI"):
        assert f'expect(await button("{button}")).toBeDisabled()' in page


@then("the page says that they work in the local demo")
def _local() -> None:
    assert "They work in the local demo" in PAGE_TEST.read_text()


@then("the server refuses them as well")
def _refuses(run: Any, console: Console) -> None:
    decision = f"/v1/approvals/{console.approval}/decision"
    for url, body in (
        (decision, {"decision": "reject", "revision": 1, "comment": "no"}),
        (
            decision,
            {
                "decision": "edit",
                "revision": 1,
                "comment": "less",
                "edited_action": {
                    "action_index": 0,
                    "amount": {"amount_minor": 100, "currency": "EUR"},
                },
            },
        ),
        (f"/v1/tickets/{console.ticket}/draft-requests", {}),
    ):
        response = post(run, console, console.last, url, body)
        assert (response.status_code, response.json()) == (403, {"error": "not_in_public_demo"})
    assert run(console.env.row(console.approval))["status"] == "awaiting_approval"
    asked = "SELECT * FROM app.draft_suggestions WHERE ticket_id = :t"
    assert run(query(console.env, asked, t=console.ticket)) == []


# --- the hourly reset ----------------------------------------------------------------------------
class _Reset:
    """The reset's stack. The database part is real, on two throwaway databases that are read and
    written through `psql` (a test process may connect to its own database only); the four mails go
    through the real webhook to the test database."""

    def __init__(self, console: Console, state_file: Path) -> None:
        self.console, self.state_file = console, state_file
        tag = uuid.uuid4().hex[:10]
        self.demo = f"harborline_demo_it_{tag}"
        self.template = f"harborline_demo_template_it_{tag}"
        self.allowed = frozenset({self.demo, self.template})
        self.ex: Any = demo_db().DockerPsql()
        self.done: list[str] = []
        self.ids: list[str] = []  # the mails of the last reset

    def build(self) -> None:
        own = str(self.console.env.owner.url.database)
        source = own.rpartition("_")[0] + "_tpl"  # the migrated template of scripts/test_db.py
        assert source.startswith("hl_t_")
        self.ex.run("postgres", f'CREATE DATABASE "{self.template}" OWNER app TEMPLATE "{source}"')

    def remove(self) -> None:
        for name in (self.demo, self.template):
            demo_database.drop_database(self.ex, name, allowed=self.allowed)

    def count(self, table: str) -> int:
        return int(self.ex.scalar(self.demo, f"SELECT count(*) FROM {table}"))

    async def wait_until_stopped(self) -> None:
        self.done.append("stopped")

    async def clear(self) -> None:
        self.done.append("cleared")

    async def recreate_database(self) -> None:
        demo_database.reset(self.ex, demo=self.demo, template=self.template, allowed=self.allowed)

    async def wait_until_started(self) -> None: ...

    async def post_mails(self) -> None:
        env = self.console.env
        stamp = str(int(datetime.now(UTC).timestamp()))
        assert env.settings.email_webhook_secret is not None
        secret = env.settings.email_webhook_secret.get_secret_value()
        self.ids.clear()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=env.app), base_url="http://t"
        ) as client:
            for mail in sorted((REPO / "evals" / "demo" / "emails").glob("*.eml")):
                message = message_from_bytes(mail.read_bytes(), policy=policy.default)
                del message["Message-ID"]
                self.ids.append(f"<{uuid.uuid4().hex}@m9.example>")  # a row of this test
                message["Message-ID"] = self.ids[-1]
                raw = message.as_bytes()
                answer = await client.post(
                    "/v1/inbound/email/generic",
                    content=raw,
                    headers={
                        "Content-Type": "message/rfc822",
                        TIMESTAMP_HEADER: stamp,
                        SIGNATURE_HEADER: sign(secret, stamp, raw),
                    },
                )
                answer.raise_for_status()


@pytest.fixture
def hourly(console: Console, tmp_path: Path) -> Iterator[_Reset]:
    reset = _Reset(console, tmp_path / "state.json")
    try:
        reset.build()
        yield reset
    finally:
        reset.remove()


@given("a visitor has written a text on a ticket")
def _wrote(run: Any, hourly: _Reset) -> None:
    """A demo of an hour: a visitor's session, a ticket and an event with the visitor's words."""
    run(reset_once(hourly, hourly.state_file))
    ticket, user, token = (uuid.uuid4() for _ in range(3))
    for sql in (
        f"INSERT INTO app.users (id, email, name, roles) VALUES"
        f" ('{user}', '{user}@m9.test', 'Sam', ARRAY['supervisor'])",
        f"INSERT INTO app.personal_access_tokens (id, user_id, token_sha256, label, expires_at)"
        f" VALUES ('{token}', '{user}', repeat('a', 64), 'public-demo', now() + interval '1 day')",
        f"INSERT INTO app.user_sessions (id, session_sha256, user_id, pat_id, expires_at) VALUES"
        f" ('{uuid.uuid4()}', repeat('b', 64), '{user}', '{token}', now() + interval '1 hour')",
        f"INSERT INTO app.tickets (id, status) VALUES ('{ticket}', 'closed')",
        f"INSERT INTO app.ticket_events (ticket_id, type, actor, payload) VALUES"
        f" ('{ticket}', 'ticket.closed', 'user:{user}', '{{\"text\": \"{VISITOR_TEXT}\"}}')",
    ):
        hourly.ex.run(hourly.demo, sql)
    assert (hourly.count("app.ticket_events"), hourly.count("app.user_sessions")) == (1, 1)


@when("the hourly reset has run")
def _reset(run: Any, hourly: _Reset) -> None:
    hourly.done.clear()
    state = run(reset_once(hourly, hourly.state_file))
    assert timedelta(minutes=59) < state.next_reset_at - datetime.now(UTC) <= timedelta(hours=1)


@then("the text of the visitor is gone")
def _gone(hourly: _Reset) -> None:
    assert hourly.count("app.ticket_events") == 0
    assert hourly.done == ["stopped", "cleared"]  # attachments, the queue and the mailbox


@then("the four demo mails are there again")
def _four(run: Any, console: Console, hourly: _Reset) -> None:
    sql = "SELECT DISTINCT message_id FROM app.messages WHERE message_id = ANY(:ids)"
    assert len(run(query(console.env, sql, ids=hourly.ids))) == len(hourly.ids) == 4


@then("sessions from before the reset are not valid any more")
def _no_session(hourly: _Reset) -> None:
    assert hourly.count("app.user_sessions") == 0  # a session is a row, not a signed cookie


# --- the limit -----------------------------------------------------------------------------------
def _from(run: Any, console: Console, address: str) -> int:
    async def ask() -> int:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=console.env.app), base_url="http://t"
        ) as client:
            answer = await client.get(DEMO, headers={"X-Harborline-Client": address})
            return answer.status_code

    return run(ask())


@when("one address sends more requests than the limit allows")
def _many(run: Any, console: Console) -> None:
    from api.public_demo import REQUESTS_PER_MINUTE

    codes = [_from(run, console, "192.0.2.1") for _ in range(REQUESTS_PER_MINUTE)]
    assert set(codes) == {200}


@then(parsers.parse("further requests from it get status {status:d}"))
def _further(run: Any, console: Console, status: int) -> None:
    assert _from(run, console, "192.0.2.1") == status


@then("other visitors are still served")
def _others(run: Any, console: Console) -> None:
    assert _from(run, console, "192.0.2.2") == 200
