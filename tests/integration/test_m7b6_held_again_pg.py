# ruff: noqa: F811, F401
"""M7.B6, the job `release_reply`, written with the implementation: the reason a released reply is
held again for, and what happens when the lease or the ticket is lost during the send."""

from __future__ import annotations

from typing import Any

import pytest
from arq import Retry

from fakes.m7b5_env import add_draft, held_ticket
from fakes.m7b6_env import (
    ReleaseWorker,
    apply_fact,
    discard,
    draft_row,
    events,
    mail_rows,
    release,
    shown_held,
    ticket_of,
)
from fakes.m54b_env import Env
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    ("fact", "reason"),
    [
        ("assigned", "taken_over"),
        ("escalated_status", "escalated"),
        ("in_progress", "ticket_changed"),
        ("handoff_reason", "ticket_changed"),
        ("newer_message", "newer_message"),
        ("unfinished_message", "newer_message"),
    ],
)
async def test_the_new_hold_says_what_changed(env: Env, fact: str, reason: str) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    assert (await release(env, lee, ticket, draft)).status_code == 200
    await apply_fact(env, fact, ticket, message, draft)
    worker = ReleaseWorker(env)
    assert await worker.run(draft) == "held"
    assert worker.outbound.sent == []
    assert await mail_rows(env, draft) == []
    assert (await draft_row(env, draft))["status"] == "held"
    assert (await events(env, ticket, "draft.held"))[-1]["payload"]["reason"] == reason


async def test_a_new_reason_is_never_releasable_but_can_be_discarded(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    assert (await release(env, lee, ticket, draft)).status_code == 200
    await apply_fact(env, "handoff_reason", ticket, message, draft)
    await ReleaseWorker(env).run(draft)
    await env.set_ticket(ticket, status_reason="autonomy_review")  # as it was: the hold stays
    again = await release(env, lee, ticket, draft)
    assert again.json() == {"error": "not_releasable", "reason": "ticket_changed"}
    assert (await discard(env, lee, ticket, draft)).status_code == 200


async def test_a_newer_draft_puts_the_released_one_back(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    assert (await release(env, lee, ticket, draft)).status_code == 200
    await add_draft(env, ticket, message, 9, version=2, status="ready")
    worker = ReleaseWorker(env)
    await worker.run(draft)
    assert worker.outbound.sent == []
    assert (await draft_row(env, draft))["status"] == "held"
    assert (await events(env, ticket, "draft.held"))[-1]["payload"]["reason"] == "ticket_changed"


async def test_a_lease_lost_during_the_send_never_gives_a_second_mail(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, _, draft = await held_ticket(env)
    assert (await release(env, lee, ticket, draft)).status_code == 200
    worker = ReleaseWorker(env)

    async def steal(_email: Any) -> None:
        await env.owner_sql(
            "UPDATE app.ticket_run_leases SET holder = 'thief', fence = fence + 1"
            " WHERE ticket_id = :t",
            t=ticket,
        )

    worker.outbound.before = steal
    with pytest.raises(Retry):  # gate round 1, S1: somebody has to find the row `sending`
        await worker.run(draft)
    assert [r["status"] for r in await mail_rows(env, draft)] == ["sending"]
    other = ReleaseWorker(env, holder="release-w2")
    other.later()
    assert await other.run(draft) == "uncertain"
    assert len(worker.outbound.sent) == 1
    assert other.outbound.sent == []
    assert "reply_uncertain" in (await ticket_of(env, ticket))["flags"]


async def test_a_takeover_during_the_send_keeps_the_ticket_with_its_taker(env: Env) -> None:
    lee = await env.user(["specialist"])
    sam = await env.user(["supervisor"])
    ticket, _, draft = await held_ticket(env)
    assert (await release(env, lee, ticket, draft)).status_code == 200
    worker = ReleaseWorker(env)

    async def take(_email: Any) -> None:
        taken = await env.call(sam, "POST", f"/v1/tickets/{ticket}/takeover", {})
        assert taken.status_code == 200, taken.text

    worker.outbound.before = take
    assert await worker.run(draft) == "sent"
    after = await ticket_of(env, ticket)
    assert (after["status"], after["assignee_id"]) == ("in_progress", str(sam.id))
    assert await shown_held(env, lee, ticket) is None
    assert len(await events(env, ticket, "reply.sent")) == 1
