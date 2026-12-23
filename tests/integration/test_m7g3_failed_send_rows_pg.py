# ruff: noqa: F811, F401
"""M7 gate round 3, B1, on rows: the third kind of record of the open-need matrix.

`reply.failed` (`send_failed`) and `message.reply_uncertain` (`reply_uncertain`) name the message
of the event's draft and count after the last `resolved` / `closed`; a mail row of kind `reply`
of another message still `sending` counts as `reply_uncertain` without an event. They keep the
ticket for every sender, and only a `reply.sent` of the same message overtakes them: no newer
or older record of that message does."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from fakes.m7b5_env import add_draft, add_event, add_mail, add_message, decide, held_ticket
from fakes.m7b6_env import ReleaseWorker, events, ticket_of
from fakes.m7g2_env import ENDED, graph_cell, released_cell, requested, status_record
from fakes.m54b_env import Env
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration

KINDS = {"failed": "send_failed", "uncertain": "reply_uncertain", "sending": "reply_uncertain"}
SENDERS = ["released_reply", "released_question", "graph_reply", "graph_question"]
OTHER_RECORDS = ["none", "older_releasable", "newer_releasable", "newer_status"]


async def lost_reply(env: Env, ticket: Any, message: Any, kind: str, minutes: int = -20) -> None:
    """The reply to `message` failed, is uncertain, or its job was cut off."""
    status = "held" if kind == "failed" else "released"
    # a version of its own: the answered message has its own draft already
    draft = await add_draft(env, ticket, message, minutes, version=7, status=status)
    await add_mail(env, ticket, message, draft, "failed" if kind == "failed" else "sending")
    ids = {"draft_id": str(draft), "outbound_id": str(uuid.uuid4())}
    if kind == "failed":
        await add_event(env, ticket, "reply.failed", {**ids, "reason": "refused"})
        await add_event(
            env, ticket, "draft.held", {"draft_id": str(draft), "reason": "send_failed"}
        )
    elif kind == "uncertain":
        await add_event(env, ticket, "message.reply_uncertain", ids)


async def run(
    env: Env, sender: str, arrange: Any, *, own: bool = False, closed: str | None = None
) -> tuple[str, str | None]:
    """The reply to M is sent by `sender`; `arrange(ticket, other)` runs before the move."""
    source, kind = sender.split("_")
    if source == "released":
        who = await env.user(["specialist"])
        ticket, message, draft = await held_ticket(env)
        await env.owner_sql(
            "UPDATE app.reply_drafts SET status = 'released', kind = :k WHERE id = :d",
            k="clarifying_question" if kind == "question" else "reply",
            d=draft,
        )
        await decide(env, who, ticket, draft, "release", 4)
        job = ReleaseWorker(env)

        async def arrive(_email: Any) -> None:
            other = message if own else await add_message(env, ticket, -30)
            await arrange(ticket, other)
            if closed:
                await status_record(env, ticket, "human_review", closed)
                await status_record(env, ticket, closed, "human_review", "autonomy_review", message)

        job.outbound.before = arrive
        assert await job.run(draft) == "sent"
    else:
        from sqlalchemy.ext.asyncio import async_sessionmaker

        from agent.nodes import update_ticket
        from common.tickets.models import Ticket

        ticket, message, draft = await held_ticket(env, status="in_progress", status_reason=None)
        await env.owner_sql("UPDATE app.reply_drafts SET status = 'ready' WHERE id = :d", d=draft)
        other = message if own else await add_message(env, ticket, -30)
        await arrange(ticket, other)
        if closed:
            await status_record(env, ticket, "in_progress", closed)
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


def kept_as(sender: str, kind: str) -> tuple[str, str]:
    """A released reply leaves the ticket's reason; the graph shows the need's."""
    released = sender.startswith("released")
    return "human_review", "autonomy_review" if released else KINDS[kind]


@pytest.mark.parametrize("sender", SENDERS)
@pytest.mark.parametrize("kind", KINDS)
async def test_a_lost_reply_of_another_message_keeps_the_ticket(
    env: Env, kind: str, sender: str
) -> None:
    wrong: list[str] = []
    for record in OTHER_RECORDS:

        async def arrange(ticket: Any, other: Any, record: str = record) -> None:
            if record == "older_releasable":
                await requested(env, ticket, other, "autonomy_review")
            await lost_reply(env, ticket, other, kind)
            if record == "newer_releasable":
                await requested(env, ticket, other, "autonomy_review")
            if record == "newer_status":
                await status_record(env, ticket, "new", "human_review", "decline_review", other)

        got = await run(env, sender, arrange)
        # which of two records gives the shown reason is the product's: only the status is fixed
        ok = got == kept_as(sender, kind) if record == "none" else got[0] == "human_review"
        if not ok:
            wrong.append(f"{record}: {got}, want {kept_as(sender, kind)}")
    assert wrong == [], "\n".join(wrong)


@pytest.mark.parametrize("sender", SENDERS)
@pytest.mark.parametrize("kind", ["failed", "uncertain"])
async def test_a_reply_sent_later_for_the_same_message_ends_the_need(
    env: Env, kind: str, sender: str
) -> None:
    """Control."""

    async def arrange(ticket: Any, other: Any) -> None:
        await lost_reply(env, ticket, other, kind)
        draft = await add_draft(env, ticket, other, -10, version=2, status="released")
        await add_mail(env, ticket, other, draft, "sent")
        sent = {"draft_id": str(draft), "outbound_id": str(uuid.uuid4()), "message_id": "<m@x>"}
        await add_event(env, ticket, "reply.sent", sent)

    assert await run(env, sender, arrange) == ENDED[sender.split("_")[1]]


@pytest.mark.parametrize("closed", ["resolved", "closed"])
@pytest.mark.parametrize("sender", ["released_reply", "graph_reply"])
@pytest.mark.parametrize("kind", ["failed", "uncertain"])
async def test_an_event_before_the_last_close_does_not_count(
    env: Env, kind: str, sender: str, closed: str
) -> None:
    """Control."""

    async def arrange(ticket: Any, other: Any) -> None:
        await lost_reply(env, ticket, other, kind)

    assert await run(env, sender, arrange, closed=closed) == ("resolved", None)


@pytest.mark.parametrize("sender", SENDERS)
@pytest.mark.parametrize("kind", KINDS)
async def test_the_answered_messages_own_lost_reply_does_not_count(
    env: Env, kind: str, sender: str
) -> None:
    """Control: an earlier version of the reply to M itself."""

    async def arrange(ticket: Any, other: Any) -> None:
        await lost_reply(env, ticket, other, kind)

    assert await run(env, sender, arrange, own=True) == ENDED[sender.split("_")[1]]


@pytest.mark.parametrize("sender", ["released_reply", "graph_reply"])
async def test_a_holding_reply_still_sending_is_not_an_open_need(env: Env, sender: str) -> None:
    """Control: only a mail row of kind `reply` counts."""

    async def arrange(ticket: Any, other: Any) -> None:
        await add_mail(env, ticket, other, None, "sending")
        await env.owner_sql(
            "UPDATE app.outbound_messages SET kind = 'holding_reply'"
            " WHERE ticket_id = :t AND draft_id IS NULL",
            t=ticket,
        )

    assert await run(env, sender, arrange) == ("resolved", None)


async def test_every_uncertain_draft_writes_its_own_event(env: Env) -> None:
    """Round 2 N3: the flag once per ticket, the event once per draft."""
    who = await env.user(["specialist"])
    ticket, message, first = await held_ticket(env)
    second_message = await add_message(env, ticket, 10)
    second = await add_draft(env, ticket, second_message, 12)
    for draft, owner in ((first, message), (second, second_message)):
        await env.owner_sql(
            "UPDATE app.reply_drafts SET status = 'released' WHERE id = :d", d=draft
        )
        await decide(env, who, ticket, draft, "release", 20)
        await add_mail(env, ticket, owner, draft, "sending")
        job = ReleaseWorker(env)
        assert await job.run(draft) == "uncertain"
        assert await job.run(draft) == "uncertain"
    found = await events(env, ticket, "message.reply_uncertain")
    assert [e["payload"]["draft_id"] for e in found] == [str(first), str(second)]
    assert (await ticket_of(env, ticket))["flags"].count("reply_uncertain") == 1
