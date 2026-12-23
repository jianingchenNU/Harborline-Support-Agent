# ruff: noqa: F811, F401
"""M7 gate round 3, B2: a flag that asks for a person is in a queue, whatever the status."""

from __future__ import annotations

from typing import Any

import pytest

from fakes.m7b5_env import add_ticket
from fakes.m7b6_env import ticket_of
from fakes.m54b_env import Env, User
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration

FLAGS = ["lookup_unavailable", "processing_stuck", "reply_uncertain", "escalation_signal"]
STATUSES = ["awaiting_approval", "awaiting_customer", "resolved"]


async def in_review(env: Env, who: User, ticket: Any) -> bool:
    number = (await ticket_of(env, ticket))["ticket_no"]
    response = await env.call(who, "GET", f"/v1/tickets?queue=review&cursor={number + 1}")
    assert response.status_code == 200, response.text
    return str(ticket) in [i["id"] for i in response.json()["items"]]


@pytest.mark.parametrize("status", STATUSES)
@pytest.mark.parametrize("flag", FLAGS)
async def test_the_flag_puts_the_ticket_in_the_review_queue(
    env: Env, flag: str, status: str
) -> None:
    who = await env.user(["specialist"])
    ticket = await add_ticket(env, status=status, flags=[flag])
    assert await in_review(env, who, ticket)


@pytest.mark.parametrize("flag", FLAGS)
async def test_not_when_closed_or_assigned(env: Env, flag: str) -> None:
    """Control."""
    who = await env.user(["specialist"])
    closed = await add_ticket(env, status="closed", flags=[flag])
    taken = await add_ticket(env, status="awaiting_customer", flags=[flag])
    await env.set_ticket(taken, assignee_id=str(who.id))
    assert not await in_review(env, who, closed)
    assert not await in_review(env, who, taken)
