"""Gate fix 1, F4: the lease is renewed between the model calls INSIDE a node, and an expired
lease nobody took over is retried, not ended silently (committed rows, role `app_worker`).

Owner ruling B (quoted from `process_inbound_message`): "Renewing the lease at node start is not
enough: a model call can outlast the lease, and a second worker then runs the same ticket. Every
node-effect transaction verifies that the lease is still held by this run (holder and a fencing
counter) and aborts without writing if not."

Interface fixed for the implementer:
- `normalize` renews the run's lease (`agent.runs.lease.renew`) around each vision, translation
  and extraction call, so a node with many slow calls keeps its lease and completes;
- a job whose pipeline raises `LeaseLost` ends:
  - `"lease_lost"` (no retry) when ANOTHER holder took the ticket over (the lease row's holder
    or fence differ from the run's);
  - by raising `arq.worker.Retry` when the lease merely EXPIRED and nobody took it (the row is
    still this run's, expired, or gone): the work is redelivered and completes, instead of the
    message staying unprocessed with a quiet "lease_lost".
The fake clock below drives both `GraphDeps.clock` and the job's `clock`; no real waiting.
"""

from __future__ import annotations

import importlib
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from arq.worker import Retry
from langgraph.checkpoint.memory import InMemorySaver

from common.time import utcnow
from fakes.attachments import fixture_bytes
from fakes.classify_env import DEFAULT_CLASSIFICATION
from fakes.durable_env import DurableEnv, HookedChatModel
from fakes.eml import build_eml_with_attachments
from fakes.fake_chat_model import FakeResponse

pytestmark = pytest.mark.integration

VISION = FakeResponse(structured={"category": "damage", "description": "crushed corner"})
LEASE = timedelta(minutes=5)


class Clock:
    """A clock the model hooks advance (nothing sleeps)."""

    def __init__(self) -> None:
        self.now: datetime = utcnow()

    def __call__(self) -> datetime:
        return self.now

    def advance(self, by: timedelta) -> None:
        self.now += by


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[DurableEnv]:
    e = await DurableEnv.open(tmp_path)
    try:
        yield e
    finally:
        await e.close()


def job() -> Any:
    return importlib.import_module("worker.main").process_inbound_message


def pipeline_of(deps: Any) -> Any:
    return importlib.import_module("agent.pipeline").build_pipeline(
        deps, checkpointer=InMemorySaver()
    )


async def test_a_normalize_with_many_slow_calls_keeps_its_lease_and_completes(
    env: DurableEnv,
) -> None:
    clock = Clock()
    jpeg = fixture_bytes("damage_photo_1.jpg")
    files = [(f"p{i}.jpg", "image/jpeg", jpeg + bytes([i])) for i in range(4)]  # 4 distinct
    raw = build_eml_with_attachments(
        message_id=f"<lw-{uuid4().hex}@nordhavn.example>", attachments=files
    )
    ids = await env.deliver_raw(raw)

    async def slow(index: int) -> None:
        clock.advance(timedelta(minutes=2))  # each call takes 2 minutes: 4 calls > the 5 minutes

    model = HookedChatModel(responses=[VISION] * 4 + [DEFAULT_CLASSIFICATION], hook=slow)
    ctx = env.job_ctx(
        pipeline_of(env.deps(fast=model, clock=clock)),
        holder="A",
        clock=clock,
        lease_duration=LEASE,
    )
    assert await job()(ctx, ids["message_id"]) == "processed"
    assert model.entered >= 5  # four descriptions and the classification
    assert (await env.message(ids["message_id"])).processed_at is not None
    assert ("normalize", 0) in await env.effects(ids["message_id"])


async def test_an_expired_lease_nobody_took_is_retried_and_the_retry_completes(
    env: DurableEnv,
) -> None:
    clock = Clock()
    ids = await env.deliver_mail()
    stalled = {"done": False}

    async def stall_once(index: int) -> None:
        if not stalled["done"]:
            stalled["done"] = True
            clock.advance(LEASE + timedelta(minutes=1))  # the lease runs out during the call

    model = HookedChatModel(responses=[DEFAULT_CLASSIFICATION] * 2, hook=stall_once)
    pipeline = pipeline_of(env.deps(fast=model, clock=clock))
    ctx = env.job_ctx(pipeline, holder="A", clock=clock, lease_duration=LEASE)
    with pytest.raises(Retry):  # nobody took the ticket: not a quiet "lease_lost"
        await job()(ctx, ids["message_id"])
    assert (await env.message(ids["message_id"])).processed_at is None
    assert await env.events(ids["ticket_id"], "message.classified") == []  # nothing half-written

    assert await job()(ctx, ids["message_id"]) == "processed"  # the redelivered job completes
    assert len(await env.events(ids["ticket_id"], "message.classified")) == 1
    assert (await env.message(ids["message_id"])).processed_at is not None


async def test_a_lease_taken_over_ends_lease_lost_without_a_retry(env: DurableEnv) -> None:
    clock = Clock()
    ids = await env.deliver_mail()
    model_b = HookedChatModel(responses=[DEFAULT_CLASSIFICATION], hook=None)
    ctx_b = env.job_ctx(
        pipeline_of(env.deps(fast=model_b, clock=clock)),
        holder="B",
        clock=clock,
        lease_duration=LEASE,
    )

    async def takeover(index: int) -> None:
        clock.advance(LEASE + timedelta(minutes=1))
        assert await job()(ctx_b, ids["message_id"]) == "processed"  # B takes over and finishes

    model_a = HookedChatModel(responses=[DEFAULT_CLASSIFICATION], hook=takeover)
    ctx_a = env.job_ctx(
        pipeline_of(env.deps(fast=model_a, clock=clock)),
        holder="A",
        clock=clock,
        lease_duration=LEASE,
    )
    assert await job()(ctx_a, ids["message_id"]) == "lease_lost"  # no Retry raised
    assert len(await env.events(ids["ticket_id"], "message.classified")) == 1
