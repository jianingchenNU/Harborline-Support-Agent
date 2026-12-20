"""M5.4c: the worker's registration of the resume job, its retry budget, and the job-result
cleanup (m5b-plan §4.3, §9, T-SWP-3).

Owner decisions binding these tests (quoted):
- ruling B: "fenced lease; exactly-once node effects (app.graph_node_effects)";
- plan §4.3: the resume job is enqueued as `resume:<approval_id>` and, like the inbound job, is
  `max_tries` 20 with `Retry` while the lease is live;
- plan §9: "`forget_inbound_result` also deletes the `resume:` result key" (a finished job's
  stored result would otherwise make arq refuse the re-enqueue of the same `_job_id`).
"""

from __future__ import annotations

import importlib
import uuid
from typing import Any

import pytest

pytestmark = pytest.mark.asyncio


class FakeRedis:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    async def delete(self, *keys: str) -> int:
        self.deleted.extend(keys)
        return len(keys)


def main() -> Any:
    return importlib.import_module("worker.main")


def test_resume_approval_is_registered_with_the_inbound_retry_budget() -> None:
    settings = main().WorkerSettings
    names = {f.__name__ if callable(f) else f.name for f in settings.functions}
    assert {"process_inbound_message", "resume_approval"} <= names
    assert settings.max_tries == 20


async def test_forget_deletes_the_resume_result_key_and_still_the_inbound_one() -> None:
    redis = FakeRedis()
    approval = uuid.uuid4()
    forget = main().forget_inbound_result
    await forget({"redis": redis, "job_id": f"resume:{approval}"})
    await forget({"redis": redis, "job_id": f"inbound:{approval}"})
    assert redis.deleted == [
        "arq:result:" + f"resume:{approval}",
        "arq:result:" + f"inbound:{approval}",
    ]


async def test_forget_leaves_other_jobs_alone() -> None:
    redis = FakeRedis()
    await main().forget_inbound_result({"redis": redis, "job_id": "sweep:abc"})
    await main().forget_inbound_result({"redis": redis, "job_id": "resume"})  # no id after it
    assert redis.deleted == []
