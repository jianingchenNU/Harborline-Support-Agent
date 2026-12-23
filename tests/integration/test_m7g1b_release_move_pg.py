# ruff: noqa: F811, F401
"""M7 gate round 1, G1b-2 on rows: after a released reply is sent, `_move_ticket` leaves the
ticket in `human_review` when ANOTHER message has a `ticket.review_requested` event with a
reason that is not releasable, newer than the last change to `resolved` or `closed`."""

from __future__ import annotations

from typing import Any

import pytest

from agent.drafting.models import HANDOFF_REASONS
from fakes.m7b5_env import add_event, add_message, held_ticket
from fakes.m7b6_env import ReleaseWorker, answer, release, released, ticket_of
from fakes.m54b_env import Env, User
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration

KINDS = ["reply", "clarifying_question"]
MOVED = {"reply": ("resolved", None), "clarifying_question": ("awaiting_customer", "needs_info")}
STAYS = ("human_review", "autonomy_review")


async def needs_person(env: Env, ticket: Any, message: Any, reason: str, minutes: int) -> None:
    payload = {"message_id": str(message), "reason": reason}
    await add_event(env, ticket, "ticket.review_requested", payload, minutes)


async def moved_to(env: Env, ticket: Any, status: str, minutes: int) -> None:
    payload = {"from": "in_progress", "to": status, "reason": None}
    await add_event(env, ticket, "ticket.status_changed", payload, minutes)


async def arranged(env: Env, kind: str) -> tuple[User, Any, Any, Any, Any]:
    """(who, ticket, an earlier message, the answered message, its held draft)."""
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    await env.owner_sql("UPDATE app.reply_drafts SET kind = :k WHERE id = :d", k=kind, d=draft)
    earlier = await add_message(env, ticket, -30)
    return lee, ticket, earlier, message, draft


async def release_and_send(env: Env, who: User, ticket: Any, draft: Any) -> tuple[str, str | None]:
    assert answer(await release(env, who, ticket, draft)) == released(draft)
    job = ReleaseWorker(env)
    assert await job.run(draft) == "sent"
    assert len(job.outbound.sent) == 1
    row = await ticket_of(env, ticket)
    return row["status"], row["status_reason"]


@pytest.mark.parametrize("reason", [*HANDOFF_REASONS, "model_unavailable"])
@pytest.mark.parametrize("kind", KINDS)
async def test_another_message_that_needs_a_person_keeps_the_ticket(
    env: Env, kind: str, reason: str
) -> None:
    lee, ticket, earlier, _, draft = await arranged(env, kind)
    await needs_person(env, ticket, earlier, reason, 1)
    assert await release_and_send(env, lee, ticket, draft) == STAYS


@pytest.mark.parametrize("kind", KINDS)
async def test_an_event_from_the_time_of_another_pending_request_counts(
    env: Env, kind: str
) -> None:
    """The flag `review_requested`, later changes of the status that resolve nothing."""
    lee, ticket, earlier, _, draft = await arranged(env, kind)
    await env.set_ticket(ticket, flags=["review_requested"])
    await needs_person(env, ticket, earlier, "missing_data", 1)
    await moved_to(env, ticket, "awaiting_approval", 2)
    await moved_to(env, ticket, "in_progress", 3)
    await moved_to(env, ticket, "human_review", 4)
    assert await release_and_send(env, lee, ticket, draft) == STAYS


@pytest.mark.parametrize("closed", ["resolved", "closed"])
async def test_an_event_newer_than_the_last_close_counts(env: Env, closed: str) -> None:
    lee, ticket, earlier, _, draft = await arranged(env, "reply")
    await moved_to(env, ticket, closed, 1)
    await needs_person(env, ticket, earlier, "needs_specialist", 2)
    assert await release_and_send(env, lee, ticket, draft) == STAYS


@pytest.mark.parametrize("closed", ["resolved", "closed"])
@pytest.mark.parametrize("kind", KINDS)
async def test_an_event_older_than_the_last_close_does_not_count(
    env: Env, kind: str, closed: str
) -> None:
    """Control."""
    lee, ticket, earlier, _, draft = await arranged(env, kind)
    await needs_person(env, ticket, earlier, "missing_data", 1)
    await moved_to(env, ticket, closed, 2)
    assert await release_and_send(env, lee, ticket, draft) == MOVED[kind]


@pytest.mark.parametrize("reason", ["autonomy_review", "decline_review", "approval_rejected"])
@pytest.mark.parametrize("kind", KINDS)
async def test_another_messages_releasable_reason_does_not_count(
    env: Env, kind: str, reason: str
) -> None:
    """Control."""
    lee, ticket, earlier, _, draft = await arranged(env, kind)
    await needs_person(env, ticket, earlier, reason, 1)
    assert await release_and_send(env, lee, ticket, draft) == MOVED[kind]


@pytest.mark.parametrize("kind", KINDS)
async def test_the_answered_messages_own_events_do_not_count(env: Env, kind: str) -> None:
    """Control: its newest reason is releasable, an older one of the same message is not."""
    lee, ticket, _, message, draft = await arranged(env, kind)
    await needs_person(env, ticket, message, "missing_data", 1)
    await needs_person(env, ticket, message, "autonomy_review", 2)
    assert await release_and_send(env, lee, ticket, draft) == MOVED[kind]
