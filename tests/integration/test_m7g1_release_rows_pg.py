# ruff: noqa: F811, F401
"""M7 gate round 1 on rows written directly: the run's reason in the job (B1), the answered
message whose run has not ended (B1), and the guards of `worker.release` (N3)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from agent.drafting.models import HANDOFF_REASONS
from fakes.m7b5_env import add_event, add_message, at, decide, held_ticket, hold
from fakes.m7b6_env import (
    ReleaseWorker,
    answer,
    discard,
    discarded,
    draft_row,
    events,
    mail_rows,
    refused,
    release,
    released,
    set_message,
    shown_held,
    ticket_of,
)
from fakes.m54b_env import Env, User
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration


async def run_reason(env: Env, ticket: Any, message: Any, reason: str, minutes: int = 3) -> None:
    payload = {"message_id": str(message), "reason": reason}
    await add_event(env, ticket, "ticket.review_requested", payload, minutes)


async def released_by_rows(env: Env) -> tuple[User, Any, Any, Any]:
    """A held reply with a release row and the status, as if the API had accepted it."""
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    await env.owner_sql("UPDATE app.reply_drafts SET status = 'released' WHERE id = :d", d=draft)
    await decide(env, lee, ticket, draft, "release", 4)
    return lee, ticket, message, draft


async def assert_held_again(
    env: Env, worker: ReleaseWorker, ticket: Any, draft: Any, reason: str
) -> None:
    assert worker.outbound.sent == [], "a mail left"
    assert await mail_rows(env, draft) == []
    assert (await draft_row(env, draft))["status"] == "held"
    last = (await events(env, ticket, "draft.held"))[-1]
    assert last["payload"] == {"draft_id": str(draft), "reason": reason}


# --- B1: the run's reason ------------------------------------------------------------------------
@pytest.mark.parametrize("reason", [*HANDOFF_REASONS, "model_unavailable"])
async def test_the_job_holds_again_a_reply_whose_run_needs_a_person(env: Env, reason: str) -> None:
    _, ticket, message, draft = await released_by_rows(env)
    await run_reason(env, ticket, message, reason)
    worker = ReleaseWorker(env)
    await worker.run(draft)
    await assert_held_again(env, worker, ticket, draft, "ticket_changed")
    assert (await ticket_of(env, ticket))["status"] == "human_review"


async def test_the_newest_reason_of_the_message_counts(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, _ = await held_ticket(env)
    await run_reason(env, ticket, message, "autonomy_review", 3)
    await run_reason(env, ticket, message, "missing_data", 5)
    held = await shown_held(env, lee, ticket)
    assert held is not None
    assert held["release_blocked_by"] == {"code": "not_releasable", "reason": "missing_data"}


@pytest.mark.parametrize("whose", ["releasable_newest", "another_message"])
async def test_a_reason_that_does_not_count(env: Env, whose: str) -> None:
    """Control: an older reason of the message, or one of another message of the ticket."""
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    if whose == "another_message":
        earlier = await add_message(env, ticket, -30)
        await run_reason(env, ticket, earlier, "missing_data", 5)
    else:
        await run_reason(env, ticket, message, "missing_data", 3)
        await run_reason(env, ticket, message, "autonomy_review", 5)
    held = await shown_held(env, lee, ticket)
    assert held is not None
    assert held["release_blocked_by"] is None
    assert answer(await release(env, lee, ticket, draft)) == released(draft)


# --- B1: the run of the answered message has not ended -------------------------------------------
async def test_the_page_and_the_api_wait_for_the_run_of_the_answered_message(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    await set_message(env, message, processed_at=None)
    held = await shown_held(env, lee, ticket)
    assert held is not None
    assert held["release_blocked_by"] == {"code": "newer_message", "reason": None}
    assert held["can_discard"] is True
    assert answer(await release(env, lee, ticket, draft)) == refused("newer_message")

    await set_message(env, message, processed_at=at(1))
    held = await shown_held(env, lee, ticket)
    assert held is not None
    assert held["release_blocked_by"] is None
    assert answer(await release(env, lee, ticket, draft)) == released(draft)


async def test_an_unfinished_answered_message_can_be_discarded(env: Env) -> None:
    """Control."""
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    await set_message(env, message, processed_at=None)
    assert answer(await discard(env, lee, ticket, draft)) == discarded(draft)


async def test_the_job_waits_for_the_run_of_the_answered_message(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    assert answer(await release(env, lee, ticket, draft)) == released(draft)
    await set_message(env, message, processed_at=None)  # a redelivery runs the message again
    worker = ReleaseWorker(env)
    await worker.run(draft)
    await assert_held_again(env, worker, ticket, draft, "newer_message")

    # as every reply held again for a newer message: it can only be discarded
    await set_message(env, message, processed_at=datetime.now(UTC))
    again = await release(env, lee, ticket, draft)
    assert answer(again) == refused("not_releasable", reason="newer_message")
    assert answer(await discard(env, lee, ticket, draft)) == discarded(draft)


async def test_the_job_sends_once_the_run_of_the_answered_message_has_ended(env: Env) -> None:
    """Control: released and processed."""
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    await set_message(env, message, processed_at=datetime.now(UTC))
    assert answer(await release(env, lee, ticket, draft)) == released(draft)
    worker = ReleaseWorker(env)
    assert await worker.run(draft) == "sent"
    assert len(worker.outbound.sent) == 1


# --- N3: guards of worker/release.py (controls: green with the guards in place) -------------------
@pytest.mark.parametrize("minutes", [4, 5], ids=["equal", "later"])
async def test_a_hold_not_older_than_the_release_stops_the_send(env: Env, minutes: int) -> None:
    """`hold.at >= decision.at`: the draft was held again, its status still says `released`."""
    _, ticket, _, draft = await released_by_rows(env)  # the release is at minute 4
    await hold(env, ticket, draft, "autonomy_review", minutes)
    worker = ReleaseWorker(env)
    await worker.run(draft)
    await assert_held_again(env, worker, ticket, draft, "ticket_changed")


async def test_a_ticket_that_left_the_queue_during_the_send_stays(env: Env) -> None:
    """`ticket.status != HUMAN_REVIEW` in `_move_ticket`."""
    _, ticket, _, draft = await released_by_rows(env)
    worker = ReleaseWorker(env)

    async def leave(_email: Any) -> None:
        await env.set_ticket(ticket, status="in_progress", status_reason=None)

    worker.outbound.before = leave
    assert await worker.run(draft) == "sent"
    assert len(worker.outbound.sent) == 1
    after = await ticket_of(env, ticket)
    assert (after["status"], after["status_reason"]) == ("in_progress", None)


async def test_a_ticket_with_another_pending_approval_stays(env: Env) -> None:
    """`other_pending` in `_move_ticket`: another message's request appears during the send."""
    _, ticket, _, draft = await released_by_rows(env)
    worker = ReleaseWorker(env)

    async def ask(_email: Any) -> None:
        await env.request(ticket_id=ticket)

    worker.outbound.before = ask
    assert await worker.run(draft) == "sent"
    after = await ticket_of(env, ticket)
    assert (after["status"], after["status_reason"]) == ("human_review", "autonomy_review")
