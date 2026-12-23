# ruff: noqa: F811, F401, PT018
"""features/14_console.feature: sign-in and sessions (M7.B4), held replies and the specialist
queue (M7.B6).

The real app in-process on the test database as `app_api` (`fakes.m7b4_env`). The step "the access
token is not stored in the browser" is checked here as far as the API goes (no answer and no
cookie holds the token); what the browser stores is checked by Playwright in M7.B8.

The held replies are made by the real graph at autonomy L0 (`fakes.m54c_env.World`), decided
through the API with the console session, and sent by the job `release_reply` as the queue would
call it: once for every job the API queued, on a recording mail port.
"""

from __future__ import annotations

import argparse
import importlib
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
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
from fakes.m7b5_env import add_event
from fakes.m7b6_env import (
    ReleaseWorker,
    draft_row,
    events,
    mail_rows,
    path,
    query,
    ticket_of,
)
from fakes.m54b_env import Req, SigningKeys, User
from fakes.m54b_fixtures import signing_keys  # pytest fixture
from fakes.m54c_env import World
from fakes.m63_env import order_status_mail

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


@scenario(FEATURE, "A held reply is released once and sent once")
def test_a_released_reply_is_sent_once() -> None: ...


@scenario(FEATURE, "A discarded reply is never sent")
def test_a_discarded_reply_is_never_sent() -> None: ...


@scenario(FEATURE, "A reply held for suspected injection cannot be released")
def test_an_injection_hold_cannot_be_released() -> None: ...


@scenario(FEATURE, "A ticket whose buyer asked for a human is in the specialist queue")
def test_a_human_request_is_in_the_specialist_queue() -> None: ...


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
        self.world: World | None = None
        self.ids: dict[str, Any] = {}  # of the mail whose reply is held
        self.ticket = uuid.UUID(int=0)
        self.draft: uuid.UUID | None = None
        self.port: Any = None  # the recording mail port of the jobs
        self.listed: dict[str, Any] | None = None


@pytest.fixture
def console(run: Callable[[Any], Any], signing_keys: SigningKeys) -> Iterator[Console]:
    async def build() -> ConsoleEnv:
        return ConsoleEnv(signing_keys)

    env = run(build())
    console = Console(env)
    try:
        yield console
    finally:
        if console.world is not None:
            run(console.world.close())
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


# --- held replies ---------------------------------------------------------------------------------
async def _run_by_the_graph(
    console: Console, tmp_path: Path, signing_keys: SigningKeys, autonomy: str
) -> Any:
    """A buyer's mail run through the real graph; returns the run's recording mail port. At L0
    the reply is held, at L1 it is sent."""
    console.world = await World.open(
        tmp_path, signing_keys, api=console.env, autonomy_for=lambda _intent: autonomy
    )
    console.ids, worker = await order_status_mail(console.world)
    console.ticket = uuid.UUID(console.ids["ticket_id"])
    assert await worker.inbound(console.ids["message_id"]) == "processed"
    (row,) = await query(
        console.env, "SELECT id FROM app.reply_drafts WHERE ticket_id = :t", t=console.ticket
    )
    console.draft = row["id"]
    assert len(worker.deps.outbound.sent) == (0 if autonomy == "L0" else 1)
    return worker.deps.outbound


@given(parsers.parse('a ticket whose reply is held with the reason "{reason}"'))
def _held(
    run: Any, console: Console, tmp_path: Path, signing_keys: SigningKeys, reason: str
) -> None:
    run(_run_by_the_graph(console, tmp_path, signing_keys, "L0"))
    if reason != "autonomy_review":  # what another run of the send gate would have written
        run(
            add_event(
                console.env, console.ticket, "draft.held",
                {"draft_id": str(console.draft), "reason": reason}, 0, at=datetime.now(UTC),
            )
        )  # fmt: skip
        run(console.env.set_ticket(console.ticket, status_reason=reason, flags=[reason]))


def _decide(run: Any, console: Console, name: str, decision: str) -> httpx.Response:
    console.last = name
    url = path(console.ticket, console.draft, decision)
    response: httpx.Response = run(console.env.post(console.sids[name], url, json={}))
    console.response = response
    return response


def _run_queued_jobs(run: Any, console: Console) -> None:
    """The queue: one `release_reply` for every job the API asked for."""
    worker = ReleaseWorker(console.env, outbound=console.port)
    console.port = worker.outbound
    for draft in console.env.enqueuer.releases:
        run(worker.run(draft))


@when(parsers.parse('"{name}" releases the reply twice'))
def _releases_twice(run: Any, console: Console, name: str) -> None:
    for _ in range(2):
        response = _decide(run, console, name, "release")
        assert response.status_code == 200, response.text
    assert console.env.enqueuer.releases == [console.draft] * 2
    _run_queued_jobs(run, console)


@when(parsers.parse('"{name}" discards the reply'))
def _discards(run: Any, console: Console, name: str) -> None:
    response = _decide(run, console, name, "discard")
    assert response.status_code == 200, response.text


@when(parsers.parse('"{name}" tries to release the reply'))
def _tries_to_release(run: Any, console: Console, name: str) -> None:
    _decide(run, console, name, "release")


@then("exactly one email is sent to the verified sender address")
def _one_mail(console: Console) -> None:
    assert console.world is not None
    assert [m.to for m in console.port.sent] == [console.world.durable.address]


@then(parsers.parse('the event "{type_}" names "{name}"'))
def _event_names(run: Any, console: Console, type_: str, name: str) -> None:
    (event,) = run(events(console.env, console.ticket, type_))
    assert event["actor"] == console.users[name].actor


@then(parsers.parse('the ticket status is "{status}"'))
def _ticket_status(run: Any, console: Console, status: str) -> None:
    assert run(ticket_of(console.env, console.ticket))["status"] == status


def _assert_nothing_sent(run: Any, console: Console) -> None:
    """Even when a job runs for the draft although the API queued none."""
    assert console.env.enqueuer.release_attempts == []
    worker = ReleaseWorker(console.env, outbound=console.port)
    console.port = worker.outbound
    run(worker.run(console.draft))
    assert console.port.sent == []
    assert run(mail_rows(console.env, console.draft)) == []


@then("no email is sent for that draft")
def _no_mail_for_the_draft(run: Any, console: Console) -> None:
    _assert_nothing_sent(run, console)
    assert run(draft_row(console.env, console.draft))["status"] == "discarded"


@then("no email is sent")
def _no_mail(run: Any, console: Console) -> None:
    _assert_nothing_sent(run, console)


@then(parsers.parse("releasing it afterwards gets status {status:d}"))
def _release_afterwards(run: Any, console: Console, status: int) -> None:
    response = _decide(run, console, console.last, "release")
    assert response.status_code == status, response.text
    _assert_nothing_sent(run, console)


@then(parsers.parse('the request gets status {status:d} with the code "{code}"'))
def _status_and_code(console: Console, status: int, code: str) -> None:
    assert console.response is not None
    assert console.response.status_code == status, console.response.text
    assert console.response.json()["error"] == code


# --- the specialist queue -------------------------------------------------------------------------
@given(parsers.parse('a buyer replied "{word}" on a ticket'))
def _buyer_replied(
    run: Any, console: Console, tmp_path: Path, signing_keys: SigningKeys, word: str
) -> None:
    """The buyer answers our sent reply. (A HUMAN reply while our reply is still held leaves the
    ticket's reason as it was: the ticket is in `human_review` already. The release of such a
    held reply is in tests/integration/test_m7b6_graph_reach_pg.py.)"""
    run(_run_by_the_graph(console, tmp_path, signing_keys, "L1"))

    async def reply() -> None:
        assert console.world is not None
        ids = await console.world.durable.deliver_mail(
            body=f"{word}\n", in_reply_to=console.ids["rfc_message_id"]
        )
        assert ids["ticket_id"] == console.ids["ticket_id"]
        console.world.messages.append(uuid.UUID(ids["message_id"]))
        worker = await console.world.worker("W2")  # no model: HUMAN is read by code
        assert await worker.inbound(ids["message_id"]) == "processed"

    run(reply())


@when(parsers.parse('"{name}" opens the specialist queue'))
def _opens_the_queue(run: Any, console: Console, name: str) -> None:
    console.last = name
    if name not in console.sids:  # the scenario says nothing about the sign-in
        console.sids[name] = run(console.env.sign_in(console.users[name]))
    number = run(ticket_of(console.env, console.ticket))["ticket_no"]
    response = run(
        console.env.get(console.sids[name], f"/v1/tickets?queue=specialist&cursor={number + 1}")
    )
    assert response.status_code == 200, response.text
    found = [i for i in response.json()["items"] if i["id"] == str(console.ticket)]
    console.listed = found[0] if found else None


@then(parsers.parse('the ticket is listed with the reason "{reason}"'))
def _listed(console: Console, reason: str) -> None:
    assert console.listed is not None, "not in the specialist queue"
    assert console.listed["status_reason"] == reason


@then("the ticket offers no release of a reply")
def _offers_no_release(run: Any, console: Console) -> None:
    detail = run(console.env.get(console.sids[console.last], f"/v1/tickets/{console.ticket}"))
    assert detail.json()["held_reply"] is None and detail.json()["has_held_reply"] is False
    response = _decide(run, console, console.last, "release")
    assert response.status_code == 409, response.text
    assert console.env.enqueuer.release_attempts == []
    worker = ReleaseWorker(console.env)
    run(worker.run(console.draft))
    assert worker.outbound.sent == []
    assert len(run(mail_rows(console.env, console.draft))) == 1  # the one of the first send
