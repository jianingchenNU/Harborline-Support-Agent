"""M7 gate round 1, S2, on a real arq queue (Valkey) with the real worker class and settings: a
job that arq gives up on leaves no result, so the same job id can be queued at once. The two cron
jobs keep their results for an hour: one run per minute id, however many workers."""

from __future__ import annotations

import dataclasses
import random
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any

import pytest
from arq import create_pool
from arq.connections import ArqRedis
from arq.constants import result_key_prefix
from arq.worker import Worker, create_worker

from worker.main import WorkerSettings, build_redis_settings

pytestmark = pytest.mark.integration


class Queue:
    def __init__(self, pool: ArqRedis, name: str) -> None:
        self.pool, self.name = pool, name
        self.ids: set[str] = set()

    async def enqueue(self, function: str, job_id: str, **kwargs: Any) -> Any:
        self.ids.add(job_id)
        return await self.pool.enqueue_job(
            function, str(uuid.uuid4()), _job_id=job_id, _queue_name=self.name, **kwargs
        )

    def worker(self, **overrides: Any) -> Worker:
        """`WorkerSettings` as `python -m worker` reads it; no start-up (no job here runs)."""
        values: dict[str, Any] = {
            "redis_pool": self.pool,
            "queue_name": self.name,
            "on_startup": None,
            "on_shutdown": None,
            "cron_jobs": None,
            "burst": True,
            "poll_delay": 0.05,
            "handle_signals": False,
        }
        return create_worker(WorkerSettings, **{**values, **overrides})  # pyright: ignore


@pytest.fixture
async def queue() -> AsyncIterator[Queue]:
    pool = await create_pool(build_redis_settings())
    q = Queue(pool, f"test:{uuid.uuid4().hex}")
    try:
        yield q
    finally:
        for job_id in q.ids:
            await pool.delete(
                f"arq:job:{job_id}",
                f"arq:result:{job_id}",
                f"arq:retry:{job_id}",
                f"arq:in-progress:{job_id}",
            )
        await pool.delete(q.name, f"{q.name}:health-check")
        await pool.aclose()


JOBS = [("release_reply", "release"), ("resume_approval", "resume")]
JOBS.append(("process_inbound_message", "inbound"))


@pytest.mark.parametrize("given_up", ["tries_used_up", "function_not_found"])
@pytest.mark.parametrize(("function", "prefix"), JOBS)
async def test_a_job_given_up_can_be_queued_again_at_once(
    queue: Queue, function: str, prefix: str, given_up: str
) -> None:
    job_id = f"{prefix}:{uuid.uuid4()}"
    if given_up == "tries_used_up":
        job = await queue.enqueue(function, job_id, _job_try=WorkerSettings.max_tries + 1)
    else:  # queued by a newer process than the worker
        job = await queue.enqueue("a_function_this_worker_has_not", job_id)
    assert job is not None
    worker = queue.worker()
    await worker.main()
    assert (worker.jobs_failed, worker.jobs_complete, worker.jobs_retried) == (1, 0, 0)

    assert await queue.pool.exists(result_key_prefix + job_id) == 0, "arq kept a result"
    assert await queue.enqueue(function, job_id) is not None, "the job id is still blocked"


@pytest.mark.parametrize("name", ["approval_sla", "sweeper"])
async def test_a_cron_minute_runs_once_and_keeps_its_result(queue: Queue, name: str) -> None:
    (real,) = [c for c in WorkerSettings.cron_jobs if c.name == name]
    ran: list[str] = []

    async def tick(ctx: dict[str, Any]) -> None:
        ran.append(ctx["job_id"])

    # a minute of the past that no other test run or worker uses: due at once, its own job id
    minute = datetime(2001, 1, 1).astimezone() + timedelta(minutes=random.randrange(10**6))  # noqa: S311
    job_id = f"{name}:{int(minute.timestamp() * 1000)}"
    queue.ids.add(job_id)

    def cron_worker() -> Worker:
        copy = dataclasses.replace(real, coroutine=tick, next_run=None)
        return queue.worker(cron_jobs=[copy])

    first = cron_worker()
    await first.run_cron(minute, 0.5)
    assert [j.job_id for j in await queue.pool.queued_jobs(queue_name=queue.name)] == [job_id]
    first.cron_jobs = []  # its heart beat must not queue the minutes that follow
    await first.main()
    assert ran == [job_id]

    second = cron_worker()  # another worker process reaches the same minute
    await second.run_cron(minute, 0.5)
    assert await queue.pool.queued_jobs(queue_name=queue.name) == [], "the minute runs twice"
    assert 3000 < await queue.pool.ttl(result_key_prefix + job_id) <= 3600
