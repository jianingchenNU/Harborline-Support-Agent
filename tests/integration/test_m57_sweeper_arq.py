# ruff: noqa: F811
"""M5.7 T-SWP-3 on a real arq queue (Valkey): a decided approval whose `resume:<id>` job already
ran (its result key was forgotten by `after_job_end`) is re-enqueued by the sweep and the job is
really queued; the sweep's own ids make a leftover result key of the plain `resume:<id>` or of
an earlier sweep bucket harmless (ARQ2: `enqueue_job(_job_id)` returns None while the job or its
result key exists).
"""

from __future__ import annotations

import importlib
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import pytest
from arq import create_pool
from arq.connections import ArqRedis
from arq.worker import Worker, func

from fakes.m57_env import SweepWorld, sweep_world  # noqa: F401
from worker.main import build_redis_settings, forget_inbound_result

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


async def test_a_finished_resume_job_does_not_block_the_sweeps_reenqueue(
    sweep_world: SweepWorld, pool: ArqRedis
) -> None:
    w = sweep_world
    req = await w.request_on_stale_message(age=timedelta(hours=1))
    await w.decide(req, "approved", ago=timedelta(minutes=3))
    plain = f"resume:{req.id}"
    ran: list[str] = []

    async def resume_approval(ctx: dict[str, Any], approval_id: str) -> str:
        ran.append(approval_id)
        return "parked"  # the run did not finish: the request stays decided and unclosed

    try:
        assert await pool.enqueue_job("resume_approval", str(req.id), _job_id=plain) is not None
        worker = Worker(
            functions=[func(resume_approval, name="resume_approval")],
            redis_settings=build_redis_settings(),
            queue_name=pool.default_queue_name,
            burst=True,
            poll_delay=0.05,
            handle_signals=False,
            after_job_end=forget_inbound_result,
        )
        try:
            await worker.main()
        finally:
            await worker.close()
        assert ran == [str(req.id)]  # the API's job ran and ended

        await w.sweep(ctx=w.ctx(redis=pool))
        queued = [j.job_id for j in await pool.queued_jobs(queue_name=pool.default_queue_name)]
        module = importlib.import_module("worker.sweeper")
        assert module.resume_job_id(req.id, w.now) in queued
        # the sweep enqueued the job for exactly this request and nothing under the plain id
        assert plain not in queued
        assert [q for q in queued if str(q).startswith(f"resume:{req.id}")] == [
            module.resume_job_id(req.id, w.now)
        ]
    finally:
        await pool.delete(f"arq:result:{plain}", f"arq:job:{plain}")
