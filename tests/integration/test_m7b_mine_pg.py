# ruff: noqa: F811, F401
"""M7b.5: the list "Mine" (features/15 "A taken ticket stays in sight when the buyer writes
again")."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from fakes.m7b5_env import add_event, add_message, add_ticket
from fakes.m54b_env import Env, User
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration


async def taken(env: Env, who: User, **values: Any) -> uuid.UUID:
    ticket = await add_ticket(env, **values)
    await write_again(env, ticket)  # before the takeover: not a new message
    resp = await env.call(who, "POST", f"/v1/tickets/{ticket}/takeover")
    assert resp.status_code == 200
    return ticket


async def write_again(env: Env, ticket: uuid.UUID) -> None:
    """All at the same time, as in the demo: only the order of the events counts."""
    message = await add_message(env, ticket)
    await add_event(env, ticket, "message.received", {"message_id": str(message)})


async def mine(env: Env, who: User) -> list[tuple[str, bool]]:
    resp = await env.call(who, "GET", "/v1/tickets?queue=mine")
    assert resp.status_code == 200
    return [(i["id"], i["new_message"]) for i in resp.json()["items"]]


async def test_a_taken_ticket_is_marked_until_the_buyer_has_an_answer(env: Env) -> None:
    lee, kim = await env.user(["specialist"]), await env.user(["specialist"])
    first, second = await taken(env, lee), await taken(env, lee)
    await add_ticket(env)  # nobody's
    assert await mine(env, lee) == [(str(second), False), (str(first), False)]
    assert await mine(env, kim) == []
    await write_again(env, first)
    assert await mine(env, lee) == [(str(first), True), (str(second), False)]
    one = (await env.call(lee, "GET", f"/v1/tickets/{first}")).json()
    assert one["new_message"] is True
    await add_event(env, first, "reply.sent", {})
    assert await mine(env, lee) == [(str(second), False), (str(first), False)]


async def test_a_resolved_ticket_only_with_a_new_message_and_no_closed_one(env: Env) -> None:
    lee = await env.user(["specialist"])
    resolved, closed = await taken(env, lee, status="resolved"), await taken(env, lee)
    await env.set_ticket(closed, status="closed")
    assert await mine(env, lee) == []
    for ticket in (resolved, closed):
        await write_again(env, ticket)
    assert await mine(env, lee) == [(str(resolved), True)]


async def test_the_next_page_goes_on_after_the_marked_ones(env: Env) -> None:
    lee = await env.user(["specialist"])
    made = [await add_ticket(env, assignee_id=str(lee.id)) for _ in range(51)]
    await write_again(env, made[0])
    page = (await env.call(lee, "GET", "/v1/tickets?queue=mine")).json()
    ids = [i["id"] for i in page["items"]]
    path = f"/v1/tickets?queue=mine&cursor={page['next_cursor']}"
    rest = (await env.call(lee, "GET", path)).json()
    ids += [i["id"] for i in rest["items"]]
    assert ids == [str(t) for t in (made[0], *reversed(made[1:]))]
    assert rest["next_cursor"] is None


async def test_to_do_holds_what_nobody_has_taken_and_says_what_it_waits_for(env: Env) -> None:
    """M10.5"""
    lee = await env.user(["specialist"])
    waiting = {
        "escalated": await add_ticket(env, status="escalated", status_reason="sanctions_hit"),
        "approval": await add_ticket(env, status="awaiting_approval", status_reason=None),
        "specialist": await add_ticket(env, flags=["human_requested"]),
        "review": await add_ticket(env),
        "flag": await add_ticket(env, status="resolved", flags=["unverified_reply"]),
    }
    done = await add_ticket(env, status="resolved", status_reason=None)
    held = await taken(env, lee)
    page = (await env.call(lee, "GET", "/v1/tickets?queue=to_do")).json()
    shown = {i["id"]: i["waits_for"] for i in page["items"]}
    assert {name: shown[str(ticket)] for name, ticket in waiting.items()} == {
        "escalated": "compliance",
        "approval": "approval",
        "specialist": "specialist",
        "review": "review",
        "flag": "review",
    }
    assert not {str(done), str(held)} & shown.keys()
    assert page["counts"]["mine"] == 1
    assert page["counts"]["to_do"] >= len(waiting)
    one = (await env.call(lee, "GET", f"/v1/tickets/{held}")).json()
    assert one["waits_for"] is None
