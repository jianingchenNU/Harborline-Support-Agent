"""M5.4b T-ENQ-1 (unit): the arq enqueue of the resume job uses the deterministic job id
`resume:<approval_id>` (plan §4.3, §3.3); the API never touches checkpoints and passes only the
approval id (ruling C: "the approval token is never in a checkpoint (resume value carries only
the approval id)")."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from api.inbound import ArqEnqueuer


class RecordingPool:
    def __init__(self, result: object = object()) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.result = result

    async def enqueue_job(self, function: str, *args: Any, **kwargs: Any) -> object:
        self.calls.append((function, args, kwargs))
        return self.result


async def test_resume_job_name_arguments_and_job_id() -> None:
    pool, approval_id = RecordingPool(), uuid.uuid4()
    await ArqEnqueuer(pool).enqueue_resume(approval_id)  # type: ignore[attr-defined]
    assert pool.calls == [
        ("resume_approval", (str(approval_id),), {"_job_id": f"resume:{approval_id}"})
    ]


async def test_an_already_queued_resume_job_is_success() -> None:
    """arq returns None while a job with the id exists (ARQ2): not an error."""
    pool = RecordingPool(result=None)
    await ArqEnqueuer(pool).enqueue_resume(uuid.uuid4())  # type: ignore[attr-defined]
    assert len(pool.calls) == 1


async def test_the_inbound_enqueue_is_unchanged() -> None:
    pool, message_id = RecordingPool(), uuid.uuid4()
    await ArqEnqueuer(pool).enqueue_inbound(message_id)
    assert pool.calls == [
        ("process_inbound_message", (str(message_id),), {"_job_id": f"inbound:{message_id}"})
    ]


@given(st.uuids())
def test_the_job_id_is_a_function_of_the_approval_id_only(approval_id: uuid.UUID) -> None:
    first, second = RecordingPool(), RecordingPool()

    async def both() -> None:
        await ArqEnqueuer(first).enqueue_resume(approval_id)  # type: ignore[attr-defined]
        await ArqEnqueuer(second).enqueue_resume(approval_id)  # type: ignore[attr-defined]

    asyncio.run(both())
    assert first.calls == second.calls
    assert first.calls[0][2]["_job_id"] == f"resume:{approval_id}"
