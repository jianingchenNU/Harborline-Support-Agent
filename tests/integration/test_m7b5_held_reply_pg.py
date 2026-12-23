# ruff: noqa: F811, F401
"""M7.B5: `held_reply` of a ticket and `has_held_reply` of the list, from the rows."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from agent.drafting.models import HANDOFF_REASONS
from agent.send_policy import HOLD_PRECEDENCE
from fakes.m7b5_env import (
    add_draft,
    add_event,
    add_mail,
    add_message,
    at,
    decide,
    held_ticket,
    hold,
)
from fakes.m54b_env import Env, User
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration


async def held_reply(env: Env, who: User, ticket: uuid.UUID) -> dict[str, Any] | None:
    """Also: the list and the ticket agree on whether there is one."""
    body = (await env.call(who, "GET", f"/v1/tickets/{ticket}")).json()
    listed = (await env.call(who, "GET", f"/v1/tickets?cursor={body['ticket_no'] + 1}")).json()
    (item,) = [i for i in listed["items"] if i["id"] == str(ticket)]
    assert item["has_held_reply"] == body["has_held_reply"] == (body["held_reply"] is not None)
    return body["held_reply"]


async def shown(env: Env, who: User, ticket: uuid.UUID) -> dict[str, Any]:
    held = await held_reply(env, who, ticket)
    assert held is not None
    return held


def block(code: str, reason: str | None = None) -> dict[str, Any]:
    return {"code": code, "reason": reason}


async def test_a_held_reply_that_may_be_released(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    (mail,) = (await env.call(lee, "GET", f"/v1/tickets/{ticket}")).json()["messages"]
    assert await held_reply(env, lee, ticket) == {
        "draft_id": str(draft),
        "message_id": str(message),
        "reason": "autonomy_review",
        "held_at": at(3).isoformat().replace("+00:00", "Z"),
        "to_addr": mail["from_addr"],
        "release_blocked_by": None,
        "can_discard": True,
    }


@pytest.mark.parametrize(
    "reason",
    [*HOLD_PRECEDENCE, *HANDOFF_REASONS, "guard_failed", "guard_unavailable", "brand_new", None],
)
async def test_every_hold_reason(env: Env, reason: str | None) -> None:
    lee = await env.user(["specialist"])
    ticket, _, draft = await held_ticket(env, "guard_failed")
    await hold(env, ticket, draft, reason, 4)  # the last event counts
    held = await shown(env, lee, ticket)
    assert held["reason"] == (reason or "")
    free = reason in {"autonomy_review", "decline_review", "reply_rate_limited"}
    wanted = None if free else block("not_releasable", reason or "")
    assert held["release_blocked_by"] == wanted
    assert held["can_discard"] is True


async def test_no_held_reply(env: Env) -> None:
    """No hold event, a status that is over, or a newer draft."""
    lee = await env.user(["specialist"])
    ticket, message, _ = await held_ticket(env)
    await add_draft(env, ticket, message, 5, version=2, status="ready")
    assert await held_reply(env, lee, ticket) is None
    for status in ("superseded", "released", "discarded"):
        ticket, _, draft = await held_ticket(env)
        await env.owner_sql(
            "UPDATE app.reply_drafts SET status = :s WHERE id = :d", s=status, d=draft
        )
        assert await held_reply(env, lee, ticket) is None


async def test_an_approvers_text_is_held_by_its_event(env: Env) -> None:
    lee = await env.user(["specialist"])
    sam = await env.user(["supervisor"])
    ticket, message, _ = await held_ticket(env)
    text = await add_draft(
        env, ticket, message, 5, version=2, status="approved", author=sam.actor, edited_by=sam.id
    )
    assert await held_reply(env, lee, ticket) is None  # approved, not held
    await hold(env, ticket, text, "autonomy_review", 6)
    assert (await shown(env, lee, ticket))["draft_id"] == str(text)


async def test_a_reply_held_again_after_its_release_shows_the_new_reason(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, _, draft = await held_ticket(env)
    await decide(env, lee, ticket, draft, "release", 4)
    assert await held_reply(env, lee, ticket) is None
    await hold(env, ticket, draft, "reply_rate_limited", 5)
    held = await shown(env, lee, ticket)
    assert (held["reason"], held["release_blocked_by"]) == ("reply_rate_limited", None)
    await decide(env, lee, ticket, draft, "release", 6)
    assert await held_reply(env, lee, ticket) is None


@pytest.mark.parametrize(
    ("change", "wanted", "discard"),
    [
        ({"status": "in_progress"}, block("not_held"), False),
        ({"status": "escalated"}, block("not_held"), False),
        ({"assignee_id": "someone"}, block("not_held"), False),
        ({"status_reason": "missing_data"}, block("not_releasable", "missing_data"), True),
        ({"status_reason": "approval_rejected"}, None, True),
        ({"flags": ["human_requested"]}, block("not_releasable", "human_requested"), True),
        ({"flags": ["injection_suspected"]}, block("not_releasable", "injection_suspected"), True),
        ({"flags": ["sanctions_hit"]}, block("not_releasable", "escalated"), True),
        ({"flags": ["unverified_reply"]}, None, True),
    ],
)
async def test_the_ticket_can_block(
    env: Env, change: dict[str, Any], wanted: dict[str, Any] | None, discard: bool
) -> None:
    lee = await env.user(["specialist"])
    ticket, _, _ = await held_ticket(env, **change)
    held = await shown(env, lee, ticket)
    assert (held["release_blocked_by"], held["can_discard"]) == (wanted, discard)


@pytest.mark.parametrize(
    ("status", "reason"), [("sending", "reply_uncertain"), ("failed", "send_failed")]
)
async def test_a_mail_row_blocks_both(env: Env, status: str, reason: str) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    await add_mail(env, ticket, message, draft, status)
    held = await shown(env, lee, ticket)
    assert held["release_blocked_by"] == block("not_releasable", reason)
    assert held["can_discard"] is False


@pytest.mark.parametrize(
    "sender",
    [
        {"sender_verified": False, "buyer_id": None},
        {"buyer_id": "B-OTHER"},
        {"auth_results": {"address": "a@b.example", "verified": False}},
        {"auth_results": None},
    ],
)
async def test_without_a_verified_address_there_is_no_recipient(
    env: Env, sender: dict[str, Any]
) -> None:
    lee = await env.user(["specialist"])
    ticket, _, _ = await held_ticket(env)
    message = await add_message(env, ticket, 10, **sender)
    draft = await add_draft(env, ticket, message, 12)
    await hold(env, ticket, draft, "autonomy_review", 13)
    held = await shown(env, lee, ticket)
    assert held["to_addr"] is None
    assert held["release_blocked_by"]["code"] == "not_releasable"
    assert held["release_blocked_by"]["reason"] in {"unverified_sender", "unverified_recipient"}


async def test_three_replies_in_a_day_block_until_there_are_fewer(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, _ = await held_ticket(env)
    to_addr = (await shown(env, lee, ticket))["to_addr"]
    for version in range(2, 5):
        assert (await shown(env, lee, ticket))["release_blocked_by"] is None
        old = await add_draft(env, ticket, message, 0, version=version, status="superseded")
        await add_mail(env, ticket, message, old, "sent", to_addr.upper())
    held = await shown(env, lee, ticket)
    assert held["release_blocked_by"] == block("not_releasable", "reply_rate_limited")


@pytest.mark.parametrize(
    ("later", "blocks"),
    [
        ({}, True),
        ({"sender_verified": False, "buyer_id": None, "processed_at": None}, True),
        ({"sender_verified": False, "buyer_id": None}, False),  # an outsider
        ({"buyer_id": "B-OTHER"}, False),
        ({"direction": "outbound"}, False),
    ],
)
async def test_a_newer_message_of_the_buyer_blocks(
    env: Env, later: dict[str, Any], blocks: bool
) -> None:
    lee = await env.user(["specialist"])
    ticket, _, _ = await held_ticket(env)
    await add_message(env, ticket, -5)  # an earlier one never does
    assert (await shown(env, lee, ticket))["release_blocked_by"] is None
    await add_message(env, ticket, 1, **later)
    held = await shown(env, lee, ticket)
    assert held["release_blocked_by"] == (block("newer_message") if blocks else None)
    assert held["can_discard"] is True


async def test_at_the_same_moment_the_events_say_which_message_is_newer(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, first, _ = await held_ticket(env)
    await add_event(env, ticket, "message.received", {"message_id": str(first)}, 0)
    second = await add_message(env, ticket, 0)
    await add_event(env, ticket, "message.received", {"message_id": str(second)}, 0)
    assert (await shown(env, lee, ticket))["release_blocked_by"] == block("newer_message")
    answer = await add_draft(env, ticket, second, 6)
    await hold(env, ticket, answer, "autonomy_review", 7)
    assert (await shown(env, lee, ticket))["release_blocked_by"] is None
