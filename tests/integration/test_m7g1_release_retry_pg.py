# ruff: noqa: F811, F401
"""M7 gate round 1, S1: a failure of `release_reply` other than the mail server's own refusal
makes arq run the job again (`Retry`, short defer). After the claim the next run finds the row
`sending`, flags `reply_uncertain` once and never sends again."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
import structlog
from arq.worker import Retry
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from fakes.m7b5_env import held_ticket
from fakes.m7b6_env import (
    ReleaseWorker,
    address_of,
    events,
    mail_rows,
    release,
    ticket_of,
)
from fakes.m54b_env import Env
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration

SECRET = "SECRET-7f3a anna@secret.example"
SHORT_MS = 60_000


class FaultySessions:
    """The session factory with ONE fault: `lookup` (the next session cannot be opened), `claim`
    (the commit of the transaction that holds the mail row), `outcome` (the next commit)."""

    def __init__(self, env: Env, draft: Any, error: type[Exception] = ConnectionError) -> None:
        self.real = async_sessionmaker(env.owner, expire_on_commit=False)
        self.draft, self.error = draft, error
        self.where: str | None = None
        self.fired = 0

    def _fire(self) -> None:
        self.where = None
        self.fired += 1
        raise self.error(SECRET)

    def __call__(self) -> Any:
        if self.where == "lookup":
            self._fire()
        session = self.real()
        commit = session.commit

        async def faulty_commit() -> None:
            if self.where == "outcome":
                self._fire()
            if self.where == "claim":
                sql = text("SELECT 1 FROM app.outbound_messages WHERE draft_id = :d")
                if (await session.execute(sql, {"d": self.draft})).first() is not None:
                    self._fire()
            await commit()

        session.commit = faulty_commit  # type: ignore[method-assign]
        return session


async def released_reply(env: Env) -> tuple[Any, Any, Any]:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    response = await release(env, lee, ticket, draft)
    assert response.status_code == 200, response.text
    return ticket, message, draft


async def run_expecting_retry(worker: ReleaseWorker, draft: Any) -> None:
    with pytest.raises(Retry) as caught:
        await worker.run(draft)
    defer = caught.value.defer_score
    assert defer is not None, "no defer"
    assert 0 < defer <= SHORT_MS, defer


async def assert_uncertain_once(env: Env, worker: ReleaseWorker, ticket: Any, draft: Any) -> None:
    for _ in range(2):
        worker.later()
        await worker.run(draft)
    assert "reply_uncertain" in (await ticket_of(env, ticket))["flags"]
    assert len(await events(env, ticket, "message.reply_uncertain")) == 1
    assert [r["status"] for r in await mail_rows(env, draft)] == ["sending"]
    assert await events(env, ticket, "reply.sent") == []


@pytest.mark.parametrize("error", [ConnectionError, RuntimeError])
async def test_an_outcome_that_could_not_be_recorded_runs_the_job_again(
    env: Env, error: type[Exception]
) -> None:
    ticket, message, draft = await released_reply(env)
    sessions = FaultySessions(env, draft, error)
    worker = ReleaseWorker(env, factory=sessions)

    async def arm(_email: Any) -> None:
        sessions.where = "outcome"

    worker.outbound.before = arm
    with structlog.testing.capture_logs() as logs:
        await run_expecting_retry(worker, draft)
    assert sessions.fired == 1
    assert "SECRET" not in str(logs)
    assert await address_of(env, message) not in str(logs)
    worker.outbound.before = None
    await assert_uncertain_once(env, worker, ticket, draft)
    assert len(worker.outbound.sent) == 1


async def test_a_refusal_that_could_not_be_recorded_runs_the_job_again(env: Env) -> None:
    ticket, _, draft = await released_reply(env)
    sessions = FaultySessions(env, draft)
    worker = ReleaseWorker(env, factory=sessions)
    worker.outbound.error = ConnectionRefusedError("550")

    async def arm(_email: Any) -> None:
        sessions.where = "outcome"

    worker.outbound.before = arm
    await run_expecting_retry(worker, draft)
    worker.outbound.before = worker.outbound.error = None
    await assert_uncertain_once(env, worker, ticket, draft)
    assert worker.outbound.sent == []


async def test_a_lease_taken_over_after_the_send_runs_the_job_again(env: Env) -> None:
    ticket, _, draft = await released_reply(env)
    worker = ReleaseWorker(env)

    async def take_over(_email: Any) -> None:
        await env.owner_sql(
            "UPDATE app.ticket_run_leases SET holder = 'another-run', fence = fence + 1"
            " WHERE ticket_id = :t",
            t=ticket,
        )

    worker.outbound.before = take_over
    await run_expecting_retry(worker, draft)
    worker.outbound.before = None
    await assert_uncertain_once(env, worker, ticket, draft)
    assert len(worker.outbound.sent) == 1


@pytest.mark.parametrize("where", ["lookup", "claim"])
async def test_a_failure_before_the_claim_is_run_again_and_sent_once(env: Env, where: str) -> None:
    ticket, _, draft = await released_reply(env)
    sessions = FaultySessions(env, draft)
    sessions.where = where
    worker = ReleaseWorker(env, factory=sessions)
    with structlog.testing.capture_logs() as logs:
        await run_expecting_retry(worker, draft)
    assert sessions.fired == 1
    assert "SECRET" not in str(logs)
    assert worker.outbound.sent == []
    assert await mail_rows(env, draft) == []
    worker.later()
    assert await worker.run(draft) == "sent"
    assert len(worker.outbound.sent) == 1
    assert "reply_uncertain" not in (await ticket_of(env, ticket))["flags"]


async def test_a_cancelled_job_stays_cancelled(env: Env) -> None:
    """Control: arq itself runs a cancelled job again."""
    _, _, draft = await released_reply(env)
    worker = ReleaseWorker(env)

    async def cancel(_email: Any) -> None:
        raise asyncio.CancelledError

    worker.outbound.before = cancel
    with pytest.raises(asyncio.CancelledError):
        await worker.run(draft)
    assert [r["status"] for r in await mail_rows(env, draft)] == ["sending"]
