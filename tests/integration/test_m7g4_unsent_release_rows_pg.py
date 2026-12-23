# ruff: noqa: F811, F401
"""M7 gate round 4, S1, on rows: the fourth kind of record of the open-need matrix.

A draft of another message whose newest decision is `release`, while its message has no
`reply.sent`, is an open need for every sender: the job has not run, or it held the draft again.
It counts after the last `resolved` / `closed`; a newer `discard` of the draft ends it.

The word: the draft's last hold reason after the release, when there is one. Without one (the job
has not run) the brief leaves the word open, so only "in review, with a reason" is asserted."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.nodes import update_ticket
from common.tickets.models import Ticket
from fakes.m7b5_env import add_draft, add_event, add_mail, add_message, decide, held_ticket, hold
from fakes.m7b6_env import ReleaseWorker, ticket_of
from fakes.m7g2_env import ENDED, requested, status_record
from fakes.m54b_env import Env, User
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration

SENDERS = ["released_reply", "released_question", "graph_reply", "graph_question"]
# state of the other message's released draft -> the hold reason it got after the release
UNSENT = {
    "not_run": None,
    "held_again": "ticket_changed",
    "held_again_rate_limited": "reply_rate_limited",
}
RECORDS = ["none", "older_releasable", "newer_releasable", "older_handoff"]


async def released_draft(
    env: Env, who: User, ticket: Any, message: Any, minutes: int = -28
) -> uuid.UUID:
    """A held draft of `message` that a person released: the decision, its event, the status."""
    draft = await add_draft(env, ticket, message, minutes, version=7, status="released")
    await hold(env, ticket, draft, "autonomy_review", minutes + 1)
    await decide(env, who, ticket, draft, "release", minutes + 2)
    payload = {"draft_id": str(draft), "reason": "autonomy_review"}
    await add_event(env, ticket, "reply.released", payload, minutes + 2)
    return draft


async def held_again(env: Env, ticket: Any, draft: Any, reason: str, minutes: int = -25) -> None:
    await env.owner_sql("UPDATE app.reply_drafts SET status = 'held' WHERE id = :d", d=draft)
    await hold(env, ticket, draft, reason, minutes)


async def discarded(env: Env, who: User, ticket: Any, draft: Any, minutes: int = -24) -> None:
    await env.owner_sql("UPDATE app.reply_drafts SET status = 'discarded' WHERE id = :d", d=draft)
    await decide(env, who, ticket, draft, "discard", minutes)
    payload = {"draft_id": str(draft), "reason": "ticket_changed"}
    await add_event(env, ticket, "draft.discarded", payload, minutes)


async def sent(env: Env, ticket: Any, message: Any, draft: Any) -> None:
    await env.owner_sql("UPDATE app.reply_drafts SET status = 'released' WHERE id = :d", d=draft)
    await add_mail(env, ticket, message, draft, "sent")
    payload = {"draft_id": str(draft), "outbound_id": str(uuid.uuid4()), "message_id": "<m@x>"}
    await add_event(env, ticket, "reply.sent", payload, -23)


async def run(
    env: Env,
    who: User,
    sender: str,
    arrange: Any,
    *,
    own: bool = False,
    answered: list[Any] | None = None,
) -> tuple[str, str | None]:
    """The reply to M is sent by `sender`; `arrange(ticket, other)` runs before the move."""
    source, kind = sender.split("_")
    if source == "released":
        ticket, message, draft = await held_ticket(env)
        if answered is not None:
            answered.append(message)
        await env.owner_sql(
            "UPDATE app.reply_drafts SET status = 'released', kind = :k WHERE id = :d",
            k="clarifying_question" if kind == "question" else "reply",
            d=draft,
        )
        await decide(env, who, ticket, draft, "release", 4)
        job = ReleaseWorker(env)

        async def arrive(_email: Any) -> None:
            await arrange(ticket, message if own else await add_message(env, ticket, -30))

        job.outbound.before = arrive
        assert await job.run(draft) == "sent"
    else:
        ticket, message, draft = await held_ticket(env, status="in_progress", status_reason=None)
        await env.owner_sql("UPDATE app.reply_drafts SET status = 'ready' WHERE id = :d", d=draft)
        await arrange(ticket, message if own else await add_message(env, ticket, -30))
        state: Any = {
            "ticket_id": str(ticket),
            "message_id": str(message),
            "draft": {
                "draft_id": str(draft),
                "kind": "clarifying_question" if kind == "question" else "reply",
            },
            "reply_sent": {"draft_id": str(draft)},
        }
        factory = async_sessionmaker(env.owner, expire_on_commit=False)
        async with factory() as session, session.begin():
            row = await session.get_one(Ticket, ticket, with_for_update=True)
            if kind == "question":
                await update_ticket.await_customer(session, state, row)
            else:
                await update_ticket.resolve(session, state, row)
    after = await ticket_of(env, ticket)
    return after["status"], after["status_reason"]


def ended(sender: str) -> tuple[str, str | None]:
    return ENDED[sender.split("_")[1]]


@pytest.mark.parametrize("sender", SENDERS)
@pytest.mark.parametrize("state", UNSENT)
async def test_an_unsent_release_of_another_message_keeps_the_ticket(
    env: Env, state: str, sender: str
) -> None:
    who = await env.user(["specialist"])
    wrong: list[str] = []
    for record in RECORDS:

        async def arrange(ticket: Any, other: Any, record: str = record) -> None:
            if record == "older_releasable":
                await requested(env, ticket, other, "autonomy_review")
            if record == "older_handoff":
                await requested(env, ticket, other, "missing_data")
            draft = await released_draft(env, who, ticket, other)
            reason = UNSENT[state]
            if reason is not None:
                await held_again(env, ticket, draft, reason)
            if record == "newer_releasable":
                await requested(env, ticket, other, "autonomy_review")

        status, reason = await run(env, who, sender, arrange)
        if sender.startswith("released"):
            ok = (status, reason) == ("human_review", "autonomy_review")  # the ticket's stays
        elif record == "older_handoff" or UNSENT[state] is None:
            ok = status == "human_review" and bool(reason)
        else:
            ok = (status, reason) == ("human_review", UNSENT[state])
        if not ok:
            wrong.append(f"{record}: ({status}, {reason})")
    assert wrong == [], "\n".join(wrong)


@pytest.mark.parametrize("sender", SENDERS)
async def test_nothing_else_open_still_ends_the_ticket(env: Env, sender: str) -> None:
    """Control."""
    who = await env.user(["specialist"])

    async def arrange(_ticket: Any, _other: Any) -> None:
        return None

    assert await run(env, who, sender, arrange) == ended(sender)


@pytest.mark.parametrize("sender", SENDERS)
async def test_a_release_that_was_sent_does_not_count(env: Env, sender: str) -> None:
    """Control."""
    who = await env.user(["specialist"])

    async def arrange(ticket: Any, other: Any) -> None:
        draft = await released_draft(env, who, ticket, other)
        await sent(env, ticket, other, draft)

    assert await run(env, who, sender, arrange) == ended(sender)


@pytest.mark.parametrize("sender", SENDERS)
async def test_a_later_discard_of_the_draft_ends_the_need(env: Env, sender: str) -> None:
    """Control: released, held again by the job, discarded."""
    who = await env.user(["specialist"])

    async def arrange(ticket: Any, other: Any) -> None:
        draft = await released_draft(env, who, ticket, other)
        await held_again(env, ticket, draft, "ticket_changed")
        await discarded(env, who, ticket, draft)

    assert await run(env, who, sender, arrange) == ended(sender)


@pytest.mark.parametrize("sender", SENDERS)
async def test_the_answered_messages_own_unsent_release_does_not_count(
    env: Env, sender: str
) -> None:
    """Control: an earlier version of the reply to M itself."""
    who = await env.user(["specialist"])

    async def arrange(ticket: Any, other: Any) -> None:
        await released_draft(env, who, ticket, other)

    assert await run(env, who, sender, arrange, own=True) == ended(sender)


@pytest.mark.parametrize("closed", ["resolved", "closed"])
@pytest.mark.parametrize("sender", ["released_reply", "graph_reply"])
@pytest.mark.parametrize("when", ["before", "after"])
async def test_the_release_counts_after_the_last_close_only(
    env: Env, when: str, sender: str, closed: str
) -> None:
    """The close is at minute 3: the release is written before it, or after it and later."""
    who = await env.user(["specialist"])
    released = sender.startswith("released")

    answered: list[Any] = []

    async def close(ticket: Any) -> None:
        source = "human_review" if released else "in_progress"
        await status_record(env, ticket, source, closed)
        if released:  # back in review, for the answered message's own held reply
            await status_record(env, ticket, closed, source, "autonomy_review", answered[0])
        else:
            await status_record(env, ticket, closed, source)

    async def arrange(ticket: Any, other: Any) -> None:
        if when == "after":
            await close(ticket)
        await released_draft(env, who, ticket, other, -28 if when == "before" else 10)
        if when == "before":
            await close(ticket)

    status, _ = await run(env, who, sender, arrange, answered=answered)
    assert status == ("resolved" if when == "before" else "human_review")
