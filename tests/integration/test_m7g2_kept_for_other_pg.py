# ruff: noqa: F811, F401
"""M7 gate round 2, cell A: when the graph's own send keeps the ticket for another message, the
`ticket.status_changed` to `human_review` carries that OTHER message's id (the one whose reason it
carries). So it is that message's own need and does not keep the ticket when its reply is sent.

Message O has the held decline of a rejected request, recorded while another request was pending;
message M, an earlier one, is the one the graph answers by itself."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.nodes import update_ticket
from common.tickets.models import Ticket
from fakes.m7b5_env import add_draft, add_event, add_message, held_ticket
from fakes.m7b6_env import ReleaseWorker, answer, events, release, released, ticket_of
from fakes.m54b_env import Env
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration


async def kept_for_the_other(env: Env, kind: str) -> tuple[Any, Any, Any]:
    """(ticket, message O, its held decline) after the graph sent M's reply or question."""
    ticket, other, decline = await held_ticket(
        env, reason="decline_review", status="in_progress", status_reason=None
    )
    await env.owner_sql("UPDATE app.reply_drafts SET kind = 'decline' WHERE id = :d", d=decline)
    payload = {"message_id": str(other), "reason": "approval_rejected"}
    await add_event(env, ticket, "ticket.review_requested", payload, 4)

    message = await add_message(env, ticket, -30)
    drafted = "clarifying_question" if kind == "question" else "reply"
    own = await add_draft(env, ticket, message, -28, kind=drafted, status="ready")
    state: Any = {
        "ticket_id": str(ticket),
        "message_id": str(message),
        "draft": {"draft_id": str(own), "kind": drafted},
        "reply_sent": {"draft_id": str(own)},
    }
    factory = async_sessionmaker(env.owner, expire_on_commit=False)
    async with factory() as session, session.begin():
        row = await session.get_one(Ticket, ticket, with_for_update=True)
        if kind == "question":
            await update_ticket.await_customer(session, state, row)
        else:
            await update_ticket.resolve(session, state, row)
    return ticket, other, decline


@pytest.mark.parametrize("kind", ["reply", "question"])
async def test_the_move_carries_the_other_messages_id_and_reason(env: Env, kind: str) -> None:
    ticket, other, _ = await kept_for_the_other(env, kind)
    moves = [e["payload"] for e in await events(env, ticket, "ticket.status_changed")]
    assert moves == [
        {
            "from": "in_progress",
            "to": "human_review",
            "reason": "approval_rejected",
            "message_id": str(other),
        }
    ]


@pytest.mark.parametrize("kind", ["reply", "question"])
async def test_releasing_the_other_messages_decline_ends_the_ticket(env: Env, kind: str) -> None:
    """The copy of its own reason in that move must not keep the ticket."""
    ticket, _, decline = await kept_for_the_other(env, kind)
    row = await ticket_of(env, ticket)
    assert (row["status"], row["status_reason"]) == ("human_review", "approval_rejected")

    who = await env.user(["specialist"])
    assert answer(await release(env, who, ticket, decline)) == released(decline)
    job = ReleaseWorker(env)
    assert await job.run(decline) == "sent"
    assert len(job.outbound.sent) == 1
    row = await ticket_of(env, ticket)
    assert (row["status"], row["status_reason"]) == ("resolved", None)
