"""Failed inbound job -> provider redelivery -> queued again -> processed (owner decision B).

Real Valkey and a real arq worker in burst mode, on a throwaway queue. The database is the
`intake` fixture's outer transaction: arq runs the worker in the test's own event loop, so the
worker's sessions share that connection and the rows are rolled back at teardown. Only Valkey
keys are created for real; they are deleted in `finally`.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import pytest
from arq import create_pool
from arq.connections import ArqRedis
from arq.worker import Worker

from api.inbound import ArqEnqueuer, inbound_job_id
from fakes.eml import build_eml
from fakes.intake_env import CountingPipeline, IntakeEnv
from worker.main import build_redis_settings, forget_inbound_result, process_inbound_message

pytestmark = pytest.mark.integration


@pytest.fixture
async def pool() -> AsyncIterator[ArqRedis]:
    queue = f"test:{uuid.uuid4().hex}"
    p = await create_pool(build_redis_settings(), default_queue_name=queue)
    try:
        yield p
    finally:
        await p.delete(queue)
        await p.aclose()


async def _burst(env: IntakeEnv, pool: ArqRedis, pipeline: CountingPipeline, *, hook: bool) -> None:
    async def startup(ctx: dict[str, Any]) -> None:
        ctx["session_factory"] = env.factory
        ctx["pipeline"] = pipeline

    worker = Worker(
        functions=[process_inbound_message],
        redis_settings=build_redis_settings(),
        queue_name=pool.default_queue_name,
        burst=True,
        poll_delay=0.05,
        handle_signals=False,
        on_startup=startup,
        after_job_end=forget_inbound_result if hook else None,
    )
    try:
        await worker.main()
    finally:
        await worker.close()


async def _scenario(
    intake: IntakeEnv, pool: ArqRedis, *, hook: bool
) -> tuple[UUID, CountingPipeline, list[str]]:
    """Deliver, enqueue, FAIL the job, redeliver. Returns (message id, the second pipeline,
    the job ids queued after the redelivery)."""
    raw = build_eml(message_id=f"<requeue-{uuid.uuid4().hex}@nordhavn.example>")
    body = (await intake.deliver(raw)).json()
    message_id = UUID(body["message_id"])
    job_id = inbound_job_id(message_id)
    enqueuer = ArqEnqueuer(pool)
    try:
        await enqueuer.enqueue_inbound(message_id)
        assert [j.job_id for j in await pool.queued_jobs(queue_name=pool.default_queue_name)] == [
            job_id
        ]

        failing = CountingPipeline(fail_with=RuntimeError("boom"))
        await _burst(intake, pool, failing, hook=hook)
        assert failing.seen == [message_id]  # the job ran and failed
        assert (await intake.message(message_id)).processed_at is None

        # the provider retries; the API answers "duplicate" and enqueues the same job id again
        await enqueuer.enqueue_inbound(message_id)
        queued = [str(j.job_id) for j in await pool.queued_jobs(queue_name=pool.default_queue_name)]

        second = CountingPipeline()
        if queued:
            await _burst(intake, pool, second, hook=hook)
        return message_id, second, queued
    finally:
        await pool.delete(f"arq:job:{job_id}", f"arq:result:{job_id}", f"arq:retry:{job_id}")
        await pool.delete(f"arq:in-progress:{job_id}")


async def test_a_failed_job_is_queued_again_by_the_redelivery_and_then_processed(
    intake: IntakeEnv, pool: ArqRedis
) -> None:
    message_id, second, queued = await _scenario(intake, pool, hook=True)
    assert queued == [inbound_job_id(message_id)]  # fails if the failed job's result blocks it
    assert second.seen == [message_id]  # the second run called the pipeline exactly once
    assert (await intake.message(message_id)).processed_at is not None


async def test_without_the_hook_arq_would_swallow_the_redelivery(
    intake: IntakeEnv, pool: ArqRedis
) -> None:
    """Sensitivity check of the test above: with the hook disabled arq keeps the failed job's
    result and enqueue_job returns None, so nothing is queued and the message stays unprocessed.
    Pins the arq behaviour the hook exists for (arq 0.28)."""
    message_id, second, queued = await _scenario(intake, pool, hook=False)
    assert queued == []
    assert second.seen == []
    assert (await intake.message(message_id)).processed_at is None
