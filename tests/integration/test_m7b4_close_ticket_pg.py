# ruff: noqa: F811, F401
"""M7b.4: the person who has taken a ticket closes it with a reason (the scenario "A person closes
a ticket with a reason" of 15_console_replies.feature)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from fakes.m7b5_env import add_draft, add_message, add_ticket
from fakes.m7b6_env import answer, events, ticket_of
from fakes.m54b_env import Env, SigningKeys, User
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration


async def close(env: Env, who: User, ticket: Any, reason: str, text: str = "") -> httpx.Response:
    return await env.call(
        who, "POST", f"/v1/tickets/{ticket}/close", {"reason": reason, "text": text}
    )


async def taken(env: Env, who: User, **ticket: Any) -> Any:
    values = {"status": "in_progress", "status_reason": None, "assignee_id": str(who.id)}
    return await add_ticket(env, **{**values, **ticket})


async def test_the_owner_closes_a_ticket_with_a_reason(env: Env) -> None:
    lee = await env.user(["specialist"])
    for status in ("in_progress", "awaiting_customer"):
        ticket = await taken(env, lee, status=status)
        for _ in range(2):  # sent twice: one close
            got = await close(env, lee, ticket, "other", "Solved by phone.")
            assert answer(got) == (200, {"ticket_id": str(ticket), "status": "closed"})
        assert (await ticket_of(env, ticket))["status"] == "closed"
        (event,) = await events(env, ticket, "ticket.closed")
        assert event["actor"] == f"user:{lee.id}"
        assert event["payload"] == {"reason": "other", "text": "Solved by phone."}
    assert env.enqueuer.releases == []


async def test_who_may_not_close_and_what_is_missing(env: Env) -> None:
    lee, kim = await env.user(["specialist"]), await env.user(["specialist"])
    ticket = await taken(env, lee)
    got = await close(env, kim, ticket, "answered")
    assert answer(got) == (403, {"error": "not_ticket_owner"})
    got = await close(env, lee, ticket, "other", "  ")
    assert answer(got) == (422, {"error": "validation_error"})
    assert (await ticket_of(env, ticket))["status"] == "in_progress"


async def test_a_ticket_with_a_reply_on_its_way_stays_open(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket = await taken(env, lee)
    await add_draft(env, ticket, await add_message(env, ticket), status="released")
    got = await close(env, lee, ticket, "answered")
    assert answer(got) == (409, {"error": "reply_in_progress"})
    assert (await ticket_of(env, ticket))["status"] == "in_progress"


async def test_a_message_the_person_has_not_seen_stops_the_close(env: Env) -> None:
    """M10.10: a new mail stops it; our own reply does not."""
    lee = await env.user(["specialist"])
    ticket = await taken(env, lee)
    first = await add_message(env, ticket, 0)
    second = await add_message(env, ticket, 1)
    await add_message(env, ticket, 2, direction="outbound")
    path = f"/v1/tickets/{ticket}/close"
    body = {"reason": "answered", "text": "", "last_message_id": str(first)}
    assert answer(await env.call(lee, "POST", path, body)) == (409, {"error": "new_message"})
    assert (await ticket_of(env, ticket))["status"] == "in_progress"
    got = await env.call(lee, "POST", path, body | {"last_message_id": str(second)})
    assert answer(got) == (200, {"ticket_id": str(ticket), "status": "closed"})
