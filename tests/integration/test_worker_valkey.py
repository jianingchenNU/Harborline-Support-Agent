"""Valkey 9 + redis-py 5 + arq smoke test (plan.md section 2.1)."""

import uuid

import arq
import pytest
from arq.worker import Worker

from worker.main import build_redis_settings, ping

pytestmark = pytest.mark.integration


async def test_enqueue_and_run_ping() -> None:
    rs = build_redis_settings()
    queue = f"test:{uuid.uuid4().hex}"
    pool = await arq.create_pool(rs)
    worker: Worker | None = None
    try:
        job = await pool.enqueue_job("ping", _queue_name=queue)
        assert job is not None
        worker = Worker(functions=[ping], redis_settings=rs, burst=True, queue_name=queue)
        await worker.main()
        assert await job.result(timeout=10) == "pong"
    finally:
        if worker is not None:
            await worker.close()
        await pool.aclose()
