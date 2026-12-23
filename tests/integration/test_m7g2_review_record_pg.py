# ruff: noqa: F811, F401
"""M7 gate round 2: every run that ends with a person leaves its reason with its message id.

INTERFACE FIXED: `common.tickets.service.set_status(..., message_id: UUID | None = None)`; the
payload of `ticket.status_changed` gets `message_id` (a string) only when it is given."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.nodes.human_review import hand_to_human
from common.tickets.models import Ticket
from common.tickets.service import set_status
from common.tickets.status import TicketStatus
from fakes.m7b5_env import add_message, add_ticket
from fakes.m7b6_env import events
from fakes.m54b_env import Env
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration


async def hand(env: Env, ticket: Any, message: Any, reason: str, **state: Any) -> None:
    values: Any = {
        "ticket_id": str(ticket),
        "message_id": str(message),
        "review_reason": reason,
        **state,
    }
    factory = async_sessionmaker(env.owner, expire_on_commit=False)
    async with factory() as session, session.begin():
        await hand_to_human(session, values)


async def records(env: Env, ticket: Any) -> list[tuple[str, dict[str, Any]]]:
    return [
        (e["type"], e["payload"])
        for e in await events(env, ticket)
        if e["type"] in ("ticket.status_changed", "ticket.review_requested")
    ]


async def arranged(env: Env, status: str, reason: str | None = None) -> tuple[Any, Any]:
    ticket = await add_ticket(env, status=status, status_reason=reason)
    return ticket, await add_message(env, ticket)


async def test_the_move_into_review_names_its_message(env: Env) -> None:
    ticket, message = await arranged(env, "in_progress")
    await hand(env, ticket, message, "action_blocked")
    assert await records(env, ticket) == [
        (
            "ticket.status_changed",
            {
                "from": "in_progress",
                "to": "human_review",
                "reason": "action_blocked",
                "message_id": str(message),
            },
        )
    ]


@pytest.mark.parametrize("shown", ["model_unavailable", "missing_data"])
async def test_a_run_that_finds_the_ticket_in_review_records_its_reason(
    env: Env, shown: str
) -> None:
    """Also when it is the reason the ticket shows already."""
    ticket, message = await arranged(env, "human_review", shown)
    await hand(env, ticket, message, "model_unavailable")
    assert await records(env, ticket) == [
        ("ticket.review_requested", {"message_id": str(message), "reason": "model_unavailable"})
    ]


@pytest.mark.parametrize(
    ("status", "reason", "extra"),
    [
        ("human_review", "missing_data", {"may_change_ticket": False}),
        ("in_progress", "missing_data", {"may_change_ticket": False}),
        ("human_review", "taken_over", {}),
        ("escalated", "missing_data", {}),
    ],
    ids=["not_the_buyer_in_review", "not_the_buyer", "taken_over", "escalated"],
)
async def test_the_branches_that_keep_out_record_nothing(
    env: Env, status: str, reason: str, extra: dict[str, Any]
) -> None:
    """Control."""
    shown = "autonomy_review" if status != "in_progress" else None
    ticket, message = await arranged(env, status, shown)
    await hand(env, ticket, message, reason, **extra)
    assert await records(env, ticket) == []


async def move(env: Env, ticket: Any, new: TicketStatus, **kwargs: Any) -> None:
    factory = async_sessionmaker(env.owner, expire_on_commit=False)
    async with factory() as session, session.begin():
        row = await session.get_one(Ticket, ticket)
        await set_status(session, row, new, actor="system", **kwargs)


async def test_set_status_writes_the_payload_of_today_without_a_message(env: Env) -> None:
    """Control."""
    ticket, _ = await arranged(env, "in_progress")
    await move(env, ticket, TicketStatus.HUMAN_REVIEW, reason="missing_data")
    assert await records(env, ticket) == [
        (
            "ticket.status_changed",
            {"from": "in_progress", "to": "human_review", "reason": "missing_data"},
        )
    ]


async def test_set_status_takes_the_message_of_a_move(env: Env) -> None:
    ticket, message = await arranged(env, "in_progress")
    await move(env, ticket, TicketStatus.HUMAN_REVIEW, reason="missing_data", message_id=message)
    ((_, payload),) = await records(env, ticket)
    assert payload["message_id"] == str(message)


async def test_the_console_trail_shows_the_message_of_a_status_change(env: Env) -> None:
    who = await env.user(["specialist"])
    ticket, message = await arranged(env, "in_progress")
    await hand(env, ticket, message, "missing_data")
    response = await env.call(who, "GET", f"/v1/tickets/{ticket}/events")
    assert response.status_code == 200, response.text
    (item,) = [i for i in response.json()["items"] if i["type"] == "ticket.status_changed"]
    assert item["payload"] == {
        "from": "in_progress",
        "to": "human_review",
        "reason": "missing_data",
        "message_id": str(message),
    }
