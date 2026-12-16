"""`after_job_end` hook: an ended inbound job must not block its own job id (owner decision B).

arq refuses to enqueue a job id while its result key exists; a failed inbound job would
otherwise make a provider redelivery queue nothing.
"""

from __future__ import annotations

from typing import Any

import pytest

from worker.main import WorkerSettings, forget_inbound_result


class _FakeRedis:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    async def delete(self, *keys: str) -> int:
        self.deleted.extend(keys)
        return len(keys)


def test_hook_is_registered_as_after_job_end() -> None:
    assert vars(WorkerSettings)["after_job_end"] is forget_inbound_result


async def test_inbound_job_result_key_is_deleted() -> None:
    redis = _FakeRedis()
    await forget_inbound_result({"job_id": "inbound:abc", "redis": redis})
    assert redis.deleted == ["arq:result:inbound:abc"]


@pytest.mark.parametrize("job_id", ["ping-1", "abc", "xinbound:abc", "Inbound:abc", ""])
async def test_other_jobs_are_left_alone(job_id: str) -> None:
    redis = _FakeRedis()
    await forget_inbound_result({"job_id": job_id, "redis": redis})
    assert redis.deleted == []


async def test_missing_job_id_is_left_alone() -> None:
    redis = _FakeRedis()
    ctx: dict[str, Any] = {"redis": redis}
    await forget_inbound_result(ctx)
    assert redis.deleted == []
