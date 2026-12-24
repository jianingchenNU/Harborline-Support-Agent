# ruff: noqa: F811, F401
"""Steps that the scenarios of 14_console.feature and 15_console_replies.feature share: the people,
their sessions, a reply held by the real graph, and what was sent. A module takes them with
`from fakes.console_steps import *`: pytest-bdd finds steps by the names of the module."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from pytest_bdd import given, parsers, then

from fakes.m7b4_env import ConsoleEnv
from fakes.m7b5_env import add_event
from fakes.m7b6_env import events, query, ticket_of
from fakes.m54b_env import Req, SigningKeys, User
from fakes.m54b_fixtures import signing_keys  # pytest fixture
from fakes.m54c_env import World
from fakes.m63_env import order_status_mail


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
        self.deps: Any = None  # of the worker that ran the ticket
        self.listed: dict[str, Any] | None = None
        self.approval = uuid.UUID(int=0)
        self.before: dict[str, Any] = {}  # the draft before a person changed it
        self.own: dict[str, Any] = {}  # the request body of a person's own reply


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


@given(parsers.parse('"{name}" is signed in to the console'))
def sign_in(run: Any, console: Console, name: str) -> None:
    console.last = name
    console.sids[name] = run(console.env.sign_in(console.users[name]))
    assert run(console.env.get(console.sids[name])).status_code != 401


async def run_by_the_graph(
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
    run(run_by_the_graph(console, tmp_path, signing_keys, "L0"))
    if reason != "autonomy_review":  # what another run of the send gate would have written
        run(
            add_event(
                console.env, console.ticket, "draft.held",
                {"draft_id": str(console.draft), "reason": reason}, 0, at=datetime.now(UTC),
            )
        )  # fmt: skip
        run(console.env.set_ticket(console.ticket, status_reason=reason, flags=[reason]))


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
