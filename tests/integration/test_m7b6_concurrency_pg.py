# ruff: noqa: F811, F401, PT018
"""M7.B6 on real Postgres with separate connections: two people, two jobs, and somebody who
changes the ticket in the same moment (m7-plan §3.2, §3.3: ticket lock first, then the
recipient's lock).

The lock tests hold the lock themselves and see that the code waits for it, so they do not depend
on timing; the rounds with `gather` are there for the unique index and the 500s."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from arq.worker import Retry
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from agent.nodes.send_reply import address_lock_key
from fakes.m7b5_env import add_message, held_ticket
from fakes.m7b6_env import (
    EVENT_DISCARDED,
    EVENT_RELEASED,
    ReleaseWorker,
    address_of,
    answer,
    decisions,
    discard,
    discarded,
    draft_row,
    events,
    lock_address,
    lock_ticket,
    mail_rows,
    refused,
    release,
    released,
    replies_to,
    ticket_of,
    waits_for,
)
from fakes.m54b_env import Env
from fakes.m54b_fixtures import env, signing_keys
from fakes.m63_env import ProbingOutbound

pytestmark = pytest.mark.integration

ROUNDS = 5


# --- two people -----------------------------------------------------------------------------------
async def test_two_releases_at_once_are_one_decision(env: Env) -> None:
    lee = await env.user(["specialist"])
    sam = await env.user(["supervisor"])
    for _ in range(ROUNDS):
        ticket, _, draft = await held_ticket(env)
        got = await asyncio.gather(
            release(env, lee, ticket, draft), release(env, sam, ticket, draft)
        )
        assert [answer(r) for r in got] == [released(draft)] * 2
        assert len(await decisions(env, draft)) == 1
        assert len(await events(env, ticket, EVENT_RELEASED)) == 1


async def test_release_against_discard_one_counts(env: Env) -> None:
    lee = await env.user(["specialist"])
    sam = await env.user(["supervisor"])
    for i in range(ROUNDS * 2):
        ticket, _, draft = await held_ticket(env)
        calls = [release(env, lee, ticket, draft), discard(env, sam, ticket, draft)]
        if i % 2:
            calls.reverse()
        got = await asyncio.gather(*calls)
        assert sorted(r.status_code for r in got) == [200, 409], [r.text for r in got]
        (row,) = await decisions(env, draft)
        status = (await draft_row(env, draft))["status"]
        (loser,) = [r for r in got if r.status_code == 409]
        assert loser.json() == {"error": "already_decided", "status": status}
        assert status == {"release": "released", "discard": "discarded"}[row["decision"]]
        kinds = [EVENT_RELEASED, EVENT_DISCARDED]
        assert [len(await events(env, ticket, k)) for k in kinds] == (
            [1, 0] if status == "released" else [0, 1]
        )
        worker = ReleaseWorker(env)
        await worker.run(draft)
        assert len(worker.outbound.sent) == (1 if status == "released" else 0)


async def test_release_against_takeover_sends_nothing(env: Env) -> None:
    lee = await env.user(["specialist"])
    sam = await env.user(["supervisor"])
    for i in range(ROUNDS * 2):
        ticket, _, draft = await held_ticket(env)
        calls = [
            release(env, lee, ticket, draft),
            env.call(sam, "POST", f"/v1/tickets/{ticket}/takeover", {}),
        ]
        if i % 2:
            calls.reverse()
        got = await asyncio.gather(*calls)
        by_path = {r.request.url.path.rsplit("/", 1)[-1]: r for r in got}
        assert by_path["takeover"].status_code == 200
        first = by_path["release"]
        if first.status_code == 200:
            assert len(await decisions(env, draft)) == 1
        else:
            assert answer(first) == refused("not_held")
            assert await decisions(env, draft) == []
        worker = ReleaseWorker(env)
        await worker.run(draft)
        assert worker.outbound.sent == [] and await mail_rows(env, draft) == []


async def test_release_against_a_new_message_of_the_buyer_sends_nothing(env: Env) -> None:
    lee = await env.user(["specialist"])
    for _ in range(ROUNDS):
        ticket, _, draft = await held_ticket(env)
        response, _message = await asyncio.gather(
            release(env, lee, ticket, draft),
            add_message(env, ticket, 30, processed_at=None),
        )
        assert response.status_code == 200 or answer(response) == refused("newer_message")
        worker = ReleaseWorker(env)
        await worker.run(draft)
        assert worker.outbound.sent == [] and await mail_rows(env, draft) == []


# --- the API's locks ------------------------------------------------------------------------------
@pytest.mark.parametrize("decision", ["release", "discard"])
async def test_the_api_decides_under_the_ticket_lock(env: Env, decision: str) -> None:
    lee = await env.user(["specialist"])
    ticket, _, draft = await held_ticket(env)
    send = release if decision == "release" else discard
    async with env.owner.connect() as c:
        await lock_ticket(c, ticket)
        task = asyncio.create_task(send(env, lee, ticket, draft))
        await waits_for(env, c, task)
        await c.execute(
            text("UPDATE app.tickets SET assignee_id = 'someone' WHERE id = :t"), {"t": ticket}
        )
        await c.commit()
    assert answer(await task) == refused("not_held")
    assert await decisions(env, draft) == []
    assert env.enqueuer.release_attempts == []


async def test_the_api_locks_the_ticket_and_then_the_address(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    address = await address_of(env, message)
    async with env.owner.connect() as c:
        await lock_address(c, address)
        task = asyncio.create_task(release(env, lee, ticket, draft))
        await waits_for(env, c, task)
        async with env.owner.connect() as other:  # the ticket is locked while it waits
            with pytest.raises(DBAPIError, match="could not obtain lock"):
                await other.execute(
                    text("SELECT 1 FROM app.tickets WHERE id = :t FOR NO KEY UPDATE NOWAIT"),
                    {"t": ticket},
                )
        await replies_to(env, address)  # counted only after the lock is there
        await c.commit()
    assert answer(await task) == refused("not_releasable", reason="reply_rate_limited")
    assert await decisions(env, draft) == []


# --- the job's locks ------------------------------------------------------------------------------
async def test_the_job_judges_under_the_ticket_lock(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, _, draft = await held_ticket(env)
    assert (await release(env, lee, ticket, draft)).status_code == 200
    worker = ReleaseWorker(env)
    async with env.owner.connect() as c:
        await lock_ticket(c, ticket)
        task = asyncio.create_task(worker.run(draft))
        await waits_for(env, c, task)
        await c.execute(
            text("UPDATE app.tickets SET assignee_id = 'someone' WHERE id = :t"), {"t": ticket}
        )
        await c.commit()
    await task
    assert worker.outbound.sent == [] and await mail_rows(env, draft) == []


async def test_the_job_counts_under_the_ticket_and_then_the_address_lock(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    address = await address_of(env, message)
    assert (await release(env, lee, ticket, draft)).status_code == 200
    worker = ReleaseWorker(env)
    async with env.owner.connect() as c:
        await lock_address(c, address)
        task = asyncio.create_task(worker.run(draft))
        await waits_for(env, c, task)
        async with env.owner.connect() as other:
            with pytest.raises(DBAPIError, match="could not obtain lock"):
                await other.execute(
                    text("SELECT 1 FROM app.tickets WHERE id = :t FOR NO KEY UPDATE NOWAIT"),
                    {"t": ticket},
                )
        await replies_to(env, address)
        await c.commit()
    await task
    assert worker.outbound.sent == [] and await mail_rows(env, draft) == []
    assert (await events(env, ticket, "draft.held"))[-1]["payload"]["reason"] == (
        "reply_rate_limited"
    )


# --- two jobs -------------------------------------------------------------------------------------
@pytest.mark.parametrize("holders", [("w1", "w2"), ("w1", "w1")], ids=["two_workers", "one"])
async def test_a_second_job_during_the_send_neither_sends_nor_calls_it_uncertain(
    env: Env, holders: tuple[str, str]
) -> None:
    lee = await env.user(["specialist"])
    ticket, _, draft = await held_ticket(env)
    assert (await release(env, lee, ticket, draft)).status_code == 200
    port = ProbingOutbound()
    sending, go = asyncio.Event(), asyncio.Event()

    async def wait(_email: Any) -> None:
        sending.set()
        await go.wait()

    port.before = wait
    first = ReleaseWorker(env, outbound=port, holder=holders[0])
    second = ReleaseWorker(env, holder=holders[1])
    task = asyncio.create_task(first.run(draft))
    done, _ = await asyncio.wait({task, asyncio.create_task(sending.wait())}, timeout=10,
                                 return_when=asyncio.FIRST_COMPLETED)  # fmt: skip
    assert sending.is_set(), (
        f"the first job did not send: {[t.exception() for t in done if t is task]}"
    )
    with pytest.raises(Retry):
        await second.run(draft)
    go.set()
    await task
    second.later()
    await second.run(draft)
    assert len(port.sent) == 1 and second.outbound.sent == []
    assert "reply_uncertain" not in (await ticket_of(env, ticket))["flags"]
    assert await events(env, ticket, "message.reply_uncertain") == []


async def test_two_jobs_at_once_are_one_mail(env: Env) -> None:
    lee = await env.user(["specialist"])
    port = ProbingOutbound()
    for _ in range(ROUNDS):
        ticket, _, draft = await held_ticket(env)
        assert (await release(env, lee, ticket, draft)).status_code == 200
        before = len(port.sent)
        workers = [ReleaseWorker(env, outbound=port, holder=f"w{i}") for i in range(2)]
        got = await asyncio.gather(*(w.run(draft) for w in workers), return_exceptions=True)
        assert [g for g in got if isinstance(g, BaseException) and not isinstance(g, Retry)] == []
        assert len(port.sent) == before + 1
        assert len(await mail_rows(env, draft)) == 1
        assert len(await events(env, ticket, "reply.sent")) == 1


async def test_the_rate_limit_holds_across_tickets_of_one_address(env: Env) -> None:
    """Two releases are accepted while two replies are counted; only one of the jobs may send."""
    lee = await env.user(["specialist"])
    one = await held_ticket(env)
    two = await held_ticket(env)
    address = await address_of(env, one[1])
    await env.owner_sql(
        "UPDATE app.messages SET auth_results = jsonb_set(auth_results, '{address}',"
        " to_jsonb(CAST(:a AS text))) WHERE id = :m",
        a=address,
        m=two[1],
    )
    await replies_to(env, address, 2)
    for ticket, _, draft in (one, two):
        assert (await release(env, lee, ticket, draft)).status_code == 200
    port = ProbingOutbound()
    workers = [ReleaseWorker(env, outbound=port, holder=f"w{i}") for i in range(2)]
    await asyncio.gather(workers[0].run(one[2]), workers[1].run(two[2]))
    assert len(port.sent) == 1
    statuses = sorted([(await draft_row(env, t[2]))["status"] for t in (one, two)])
    assert statuses == ["held", "released"]
    held = one if (await draft_row(env, one[2]))["status"] == "held" else two
    assert (await events(env, held[0], "draft.held"))[-1]["payload"]["reason"] == (
        "reply_rate_limited"
    )
    assert address_lock_key(address) == address_lock_key(address.upper())
