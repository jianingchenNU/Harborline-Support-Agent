# ruff: noqa: F811, F401
"""M7 gate round 3, B1, through the graph, API and release job: a released reply that failed, is
uncertain or was cut off still needs a person when the reply to the next message is released.

The release job writes no review record, so what counts is what it did write: the events
`reply.failed` and `message.reply_uncertain`, or a mail row still `sending`."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from fakes.m7b6_env import ReleaseWorker, events, mail_rows
from fakes.m7g3_env import (
    draft_of,
    in_queue,
    mail,
    release_and_send,
    release_it,
    state_of,
)
from fakes.m54b_env import SigningKeys
from fakes.m54b_fixtures import signing_keys
from fakes.m54c_env import World
from fakes.m63_env import Died

pytestmark = pytest.mark.integration


@pytest.fixture
async def world(tmp_path: Path, signing_keys: SigningKeys) -> AsyncIterator[World]:
    w = await World.open(tmp_path, signing_keys, autonomy_for=lambda _i: "L0")
    try:
        yield w
    finally:
        await w.close()


async def refused_send(job: ReleaseWorker, draft: uuid.UUID) -> str:
    job.outbound.error = RuntimeError("the mail server refuses")
    assert await job.run(draft) == "failed"
    return "reply.failed"


async def crash_and_run_again(job: ReleaseWorker, draft: uuid.UUID) -> str:
    job.outbound.die_after = True
    with pytest.raises(Died):
        await job.run(draft)
    job.later()
    assert await job.run(draft) == "uncertain"
    return "message.reply_uncertain"


async def cut_off(job: ReleaseWorker, draft: uuid.UUID) -> str:
    """The job dies after the claim and is never run again: a `sending` row, no event."""
    job.outbound.die_before = True
    with pytest.raises(Died):
        await job.run(draft)
    return ""


@pytest.mark.parametrize("trouble", [refused_send, crash_and_run_again, cut_off])
async def test_the_next_released_reply_does_not_resolve_over_a_failed_one(
    world: World, trouble: object
) -> None:
    ids, first, _ = await mail(world, None)
    ticket = uuid.UUID(ids["ticket_id"])
    who = await world.api.user(["specialist"])
    lost = await draft_of(world, first)
    await release_it(world, who, ticket, lost)
    job = ReleaseWorker(world.api)
    event = await trouble(job, lost)  # type: ignore[operator]
    status = "failed" if trouble is refused_send else "sending"
    assert [r["status"] for r in await mail_rows(world.api, lost)] == [status]
    if event:
        assert len(await events(world.api, ticket, event)) == 1

    _, second, _ = await mail(world, ids)
    await release_and_send(world, who, ticket, await draft_of(world, second))

    assert await state_of(world, ticket) == ("human_review", "autonomy_review")
    assert await in_queue(world, who, ticket, "review")


async def test_the_next_released_reply_resolves_after_a_reply_that_went_out(
    world: World,
) -> None:
    """Control."""
    ids, _, _ = await mail(world, None)
    ticket = uuid.UUID(ids["ticket_id"])
    who = await world.api.user(["specialist"])
    _, second, _ = await mail(world, ids)
    await release_and_send(world, who, ticket, await draft_of(world, second))
    assert await state_of(world, ticket) == ("resolved", None)
