# ruff: noqa: PT018
"""No lost message between commit and enqueue (owner decision B) and the worker job's idempotency.

The provider retries on a non-2xx answer; a known Message-ID whose message is not processed yet
must enqueue its job again (job id `inbound:<message row id>`, deduplicated by arq); a processed
one must not. `process_inbound_message` runs the pipeline at most once per message.
"""

from __future__ import annotations

import importlib
from typing import Any
from uuid import UUID

import pytest

from fakes.eml import load_eml
from fakes.intake_env import CountingPipeline, IntakeEnv

pytestmark = pytest.mark.integration

RAW = load_eml("order_status_new.eml")


def _inbound() -> Any:
    return importlib.import_module("api.inbound")


async def test_commit_ok_enqueue_fails_provider_retries_processed_exactly_once() -> None:
    env = await IntakeEnv.open(enqueue_failures=1)
    try:
        first = await env.deliver(RAW)
        assert first.status_code == 503
        assert first.json() == {"error": "enqueue_failed"}
        # the rows are committed: the message exists and is not processed
        assert await env.count_messages() >= 1
        assert len(env.enqueuer.attempts) == 1 and env.enqueuer.enqueued == []
        message_id = env.enqueuer.attempts[0]
        row = await env.message(message_id)
        assert row.processed_at is None
        assert row.message_id == "<order-status-1@nordhavn.example>"

        # the provider retries the same request
        second = await env.redeliver_last()
        assert second.status_code == 200
        body = second.json()
        assert body["status"] == "duplicate"
        assert body["message_id"] == str(message_id)
        assert env.enqueuer.enqueued == [message_id]  # enqueued again, same message row id
        assert _inbound().inbound_job_id(message_id) == f"inbound:{message_id}"
        assert len(await env.messages_of(body["ticket_id"], "inbound")) == 1  # still one row

        # the worker runs the job; a second (redundant) run is a no-op
        pipeline = CountingPipeline()
        assert await env.run_worker(message_id, pipeline) == "processed"
        assert await env.run_worker(message_id, pipeline) == "already_processed"
        assert pipeline.seen == [message_id]  # exactly once
        done = await env.message(message_id)
        assert done.processed_at is not None and done.processed_at.tzinfo is not None
    finally:
        await env.close()


async def test_the_503_leaves_no_event_missing(intake: IntakeEnv) -> None:
    intake.enqueuer.fail_times = 1
    r = await intake.deliver(RAW)
    assert r.status_code == 503
    msg = await intake.message(intake.enqueuer.attempts[0])
    types = [e.type for e in await intake.events_of(msg.ticket_id)]
    assert types == ["ticket.created", "message.received"]  # committed before the enqueue


async def test_every_delivery_of_an_unprocessed_message_enqueues_again(intake: IntakeEnv) -> None:
    first = (await intake.deliver(RAW)).json()
    for _ in range(2):
        assert (await intake.redeliver_last()).json()["status"] == "duplicate"
    expected = UUID(first["message_id"])
    assert intake.enqueuer.enqueued == [expected, expected, expected]


async def test_redelivery_after_processing_enqueues_nothing(intake: IntakeEnv) -> None:
    body = (await intake.deliver(RAW)).json()
    assert intake.enqueuer.enqueued == [UUID(body["message_id"])]
    assert await intake.run_worker(body["message_id"]) == "processed"
    r = await intake.redeliver_last()
    assert r.status_code == 200 and r.json()["status"] == "duplicate"
    assert intake.enqueuer.attempts == [UUID(body["message_id"])]  # no second attempt


async def test_redelivery_while_the_enqueuer_is_down_again_returns_503(intake: IntakeEnv) -> None:
    intake.enqueuer.fail_times = 2
    assert (await intake.deliver(RAW)).status_code == 503
    r = await intake.redeliver_last()
    assert r.status_code == 503 and r.json() == {"error": "enqueue_failed"}
    assert (await intake.redeliver_last()).status_code == 200
    assert (
        len(await intake.messages_of((await intake.message(intake.enqueuer.enqueued[0])).ticket_id))
        == 1
    )


# --- the worker job -----------------------------------------------------------------------
async def test_unknown_message_id_returns_unknown_and_runs_nothing(intake: IntakeEnv) -> None:
    pipeline = CountingPipeline()
    result = await intake.run_worker("00000000-0000-4000-8000-000000000000", pipeline)
    assert result == "unknown"
    assert pipeline.seen == []


async def test_pipeline_failure_leaves_the_message_unprocessed_and_a_retry_succeeds(
    intake: IntakeEnv,
) -> None:
    body = (await intake.deliver(RAW)).json()
    pipeline = CountingPipeline(fail_with=RuntimeError("boom"))
    with pytest.raises(RuntimeError, match="boom"):
        await intake.run_worker(body["message_id"], pipeline)
    assert (await intake.message(body["message_id"])).processed_at is None
    assert await intake.run_worker(body["message_id"], pipeline) == "processed"
    assert (await intake.message(body["message_id"])).processed_at is not None
    assert len(pipeline.seen) == 2  # the failed attempt and the successful one


async def test_already_processed_does_not_call_the_pipeline(intake: IntakeEnv) -> None:
    body = (await intake.deliver(RAW)).json()
    await intake.run_worker(body["message_id"])
    pipeline = CountingPipeline()
    assert await intake.run_worker(body["message_id"], pipeline) == "already_processed"
    assert pipeline.seen == []


def test_worker_registers_the_job() -> None:
    main = importlib.import_module("worker.main")
    assert main.process_inbound_message in main.WorkerSettings.functions


# --- the arq enqueuer ---------------------------------------------------------------------
class _FakePool:
    def __init__(self, result: object = object()) -> None:
        self.result = result
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def enqueue_job(self, *args: Any, **kwargs: Any) -> object:
        self.calls.append((args, kwargs))
        return self.result


async def test_arq_enqueuer_uses_the_deterministic_job_id() -> None:
    pool = _FakePool()
    message_id = UUID("12345678-1234-5678-1234-567812345678")
    await _inbound().ArqEnqueuer(pool).enqueue_inbound(message_id)
    assert pool.calls == [
        (
            ("process_inbound_message", str(message_id)),
            {"_job_id": f"inbound:{message_id}"},
        )
    ]


async def test_arq_returning_none_means_already_queued_and_is_success() -> None:
    pool = _FakePool(result=None)
    await _inbound().ArqEnqueuer(pool).enqueue_inbound(UUID(int=1))  # must not raise
    assert len(pool.calls) == 1


async def test_arq_errors_propagate_so_the_webhook_can_answer_503() -> None:
    class Down:
        async def enqueue_job(self, *a: Any, **k: Any) -> object:
            raise ConnectionError("valkey down")

    with pytest.raises(ConnectionError):
        await _inbound().ArqEnqueuer(Down()).enqueue_inbound(UUID(int=2))
