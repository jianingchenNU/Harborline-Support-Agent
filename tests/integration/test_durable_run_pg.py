# ruff: noqa: PT018
"""M5.1b: the durable worker run on committed rows of the dev Postgres (fakes/durable_env).

Owner rulings quoted:
- M5.1 note (M3 gate round 1): "do not hold row locks across model or tool calls once live models
  run". Carry-over: "No row lock is held across a model or tool call. A worker killed mid-run
  resumes from the checkpoint without repeating a completed tool call (idempotency keys are
  derived deterministically from ticket and action)."
- Ruling B (2026-12-18): "Lease with fencing. ... Test: worker A stalls past expiry inside a fake
  model call, worker B takes over and completes, A's late write is rejected and nothing is
  applied twice."

Interface fixed for the implementer (see also test_run_lease_and_effects_pg.py):
- `GraphDeps(..., session_factory=<async_sessionmaker>)`: nodes open their own short
  transactions; no session travels through the run config.
- `agent.pipeline.build_pipeline(deps, *, checkpointer=None)` returns
  `async pipeline(message_id: UUID, lease: Lease) -> RunResult` (no session parameter).
  thread_id = ticket id; every `graph.ainvoke` passes `durability="sync"`; a fresh run passes the
  initial state (with `graph_version`), a resume passes `None`. `agent.pipeline.GRAPH_VERSION` is
  a "MAJOR.MINOR" string read from the module at each run.
- `worker.main.process_inbound_message(ctx, message_id)` with `ctx` keys `session_factory`,
  `pipeline`, optional `holder` (default: unique per process), `lease_duration` (timedelta,
  default LEASE_DURATION) and `clock` (default `utcnow`). It returns "processed",
  "already_processed", "unknown" or "lease_lost" (this run lost the lease: nothing of it was
  written, the job ends quietly), and raises `arq.worker.Retry(defer=...)` when another holder's
  lease is live or the ticket's thread is pending for ANOTHER message. When the pipeline
  raises, the job releases the lease and re-raises.
"""

from __future__ import annotations

import asyncio
import importlib
from collections import Counter
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from arq.worker import Retry
from langgraph.checkpoint.memory import InMemorySaver

from common.time import utcnow
from fakes.durable_env import (
    DurableEnv,
    FlakySaver,
    HookedContacts,
    Lazy,
    SimulatedCrash,
    classify_hook_model,
    dump,
    open_saver,
    spy_on_build_graph,
    wait_for,
)

pytestmark = pytest.mark.integration

LEASE: Any = Lazy("agent.runs.lease")
PATH_TRIAGED = [
    "normalize",
    "guard_input",
    "identify_sender",
    "classify",
    "plan_subtasks",
    "run_sop",
    "risk_gate",
    "draft_reply",  # M6.1 (graph 1.3)
    "guard_output",
    "send_gate",
    "send_reply",  # M6.3: an informational reply that passed every guard is sent
    "update_ticket",
]


def job() -> Any:
    return importlib.import_module("worker.main").process_inbound_message


def build_pipeline(deps: Any, saver: Any) -> Any:
    return importlib.import_module("agent.pipeline").build_pipeline(deps, checkpointer=saver)


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[DurableEnv]:
    e = await DurableEnv.open(tmp_path)
    try:
        yield e
    finally:
        await e.close()


async def acquire(env: DurableEnv, ids: dict[str, Any], holder: str) -> Any:
    lease = await LEASE.acquire(
        env.factory,
        ticket_id=UUID(ids["ticket_id"]),
        message_id=UUID(ids["message_id"]),
        holder=holder,
        now=utcnow(),
    )
    assert lease is not None
    return lease


# --- 3. no row lock and no open transaction during any model or tool call -----------------------
async def test_no_row_lock_or_open_transaction_during_a_model_or_tool_call(
    env: DurableEnv,
) -> None:
    ids = await env.deliver_mail()
    seen: list[tuple[str, Any]] = []

    async def at_lookup() -> None:
        seen.append(("lookup", await env.probe_locks(ids["ticket_id"], ids["message_id"])))

    async def at_model(index: int) -> None:
        seen.append(("model", await env.probe_locks(ids["ticket_id"], ids["message_id"])))

    deps = env.deps(fast=classify_hook_model(at_model), contacts=HookedContacts(at_lookup))
    ctx = env.job_ctx(build_pipeline(deps, InMemorySaver()), holder="W")
    assert await job()(ctx, ids["message_id"]) == "processed"

    assert [kind for kind, _ in seen] == ["lookup", "model"]  # every call was probed
    for kind, probe in seen:
        assert probe.message_row_locked is False, f"message row locked during the {kind} call"
        assert probe.ticket_row_locked is False, f"ticket row locked during the {kind} call"
        assert probe.idle_in_transaction == 0, f"idle in transaction during the {kind} call"
    message = await env.message(ids["message_id"])
    assert message.processed_at is not None
    assert (await env.ticket(ids["ticket_id"])).status == "resolved"


# --- 4. takeover: worker A stalls past expiry, B completes, A's late write is rejected ----------
async def test_a_stalled_worker_loses_the_ticket_and_its_late_write_is_rejected(
    env: DurableEnv,
) -> None:
    ids = await env.deliver_mail()
    ticket_id, message_id = ids["ticket_id"], ids["message_id"]
    in_call, release = asyncio.Event(), asyncio.Event()

    async def stall(index: int) -> None:
        in_call.set()
        await release.wait()

    model_a, model_b = classify_hook_model(stall), classify_hook_model()
    contacts_a, contacts_b = HookedContacts(), HookedContacts()
    async with open_saver() as saver_a, open_saver() as saver_b:
        ctx_a = env.job_ctx(
            build_pipeline(env.deps(fast=model_a, contacts=contacts_a), saver_a),
            holder="A",
            lease_duration=timedelta(seconds=1),
        )
        ctx_b = env.job_ctx(
            build_pipeline(env.deps(fast=model_b, contacts=contacts_b), saver_b), holder="B"
        )
        task_a = asyncio.create_task(job()(ctx_a, message_id))
        try:
            await wait_for(in_call)  # A is inside the model call, its identify_sender is done
            await asyncio.sleep(1.5)  # past A's lease
            assert await job()(ctx_b, message_id) == "processed"  # B takes over and completes
            processed_at = (await env.message(message_id)).processed_at
            assert processed_at is not None
            lease_b = await env.lease_row(ticket_id)
            assert lease_b is not None and lease_b["holder"] == "B" and lease_b["fence"] >= 2
        finally:
            release.set()
        assert await task_a == "lease_lost"  # A's late effect transaction was rejected

    assert model_a.entered == 1 and model_b.entered == 1
    assert contacts_a.calls and contacts_b.calls == []  # the lookup A completed is not repeated
    assert len(await env.events(ticket_id, "message.classified")) == 1
    assert len(await env.events(ticket_id, "ticket.triaged")) == 1
    types = Counter(e.type for e in await env.events(ticket_id))
    assert types["message.received"] == 1
    effects = await env.effects(message_id)
    assert len(effects) == len(set(effects))  # one row per (node, seq)
    assert ("classify", 0) in effects and ("identify_sender", 0) in effects
    assert (await env.message(message_id)).processed_at == processed_at  # set once
    assert (await env.ticket(ticket_id)).status == "resolved"
    assert await env.lease_is_free(ticket_id)


# --- 6. a crash between a node's commit and its checkpoint -------------------------------------
async def test_a_node_replayed_after_a_crash_before_its_checkpoint_applies_nothing_twice(
    env: DurableEnv,
) -> None:
    ids = await env.deliver_mail()
    saver = FlakySaver()

    async def arm(index: int) -> None:
        saver.arm()  # the first checkpoint write after the model call fails

    model = classify_hook_model(arm)
    pipeline = build_pipeline(env.deps(fast=model, contacts=HookedContacts()), saver)
    lease = await acquire(env, ids, "W")
    with pytest.raises(SimulatedCrash):
        await pipeline(UUID(ids["message_id"]), lease)
    assert len(await env.events(ids["ticket_id"], "message.classified")) == 1  # committed

    result = await pipeline(UUID(ids["message_id"]), lease)  # the re-run
    assert result.path == PATH_TRIAGED
    assert model.entered == 1  # the stored effect answers; the model is not asked again
    assert len(await env.events(ids["ticket_id"], "message.classified")) == 1
    assert len(await env.events(ids["ticket_id"], "ticket.triaged")) == 1
    effects = await env.effects(ids["message_id"])
    assert len(effects) == len(set(effects)) and ("classify", 0) in effects
    events = await env.events(ids["ticket_id"])
    keys = Counter((e.type, dump(e.payload)) for e in events)
    assert max(keys.values()) == 1, [k for k, n in keys.items() if n > 1]


# --- 7. resume rules ---------------------------------------------------------------------------
async def test_a_pending_run_of_the_same_message_is_resumed_with_none_and_durability_sync(
    env: DurableEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    spies = spy_on_build_graph(monkeypatch)
    ids = await env.deliver_mail()
    saver = FlakySaver()

    async def arm(index: int) -> None:
        saver.arm()

    pipeline = build_pipeline(
        env.deps(fast=classify_hook_model(arm), contacts=HookedContacts()), saver
    )
    lease = await acquire(env, ids, "W")
    with pytest.raises(SimulatedCrash):
        await pipeline(UUID(ids["message_id"]), lease)
    result = await pipeline(UUID(ids["message_id"]), lease)

    (spy,) = spies
    assert len(spy.invocations) == 2
    first, second = spy.invocations
    assert isinstance(first[0], dict) and first[0]["message_id"] == ids["message_id"]
    assert second[0] is None  # resume: no new input
    for _input, config, kwargs in spy.invocations:
        assert kwargs.get("durability") == "sync"
        # M5.4c (C-1, m5b-plan 4.1): one LangGraph thread PER MESSAGE RUN, so that a parked
        # approval of one message never blocks the next one; it was the ticket id until M5.4b.
        assert config["configurable"]["thread_id"] == f"{ids['ticket_id']}:{ids['message_id']}"
    graph_version = importlib.import_module("agent.pipeline").GRAPH_VERSION
    assert result.state["graph_version"] == graph_version


async def test_a_pending_run_of_another_message_defers_the_job(env: DurableEnv) -> None:
    saver = FlakySaver()
    first = await env.deliver_mail()
    reply = await env.deliver_mail(in_reply_to=first["rfc_message_id"])
    assert reply["ticket_id"] == first["ticket_id"]  # one ticket, one thread

    async def arm(index: int) -> None:
        saver.arm()

    crashed = build_pipeline(
        env.deps(fast=classify_hook_model(arm), contacts=HookedContacts()), saver
    )
    lease = await acquire(env, first, "W1")
    with pytest.raises(SimulatedCrash):
        await crashed(UUID(first["message_id"]), lease)
    await LEASE.release(env.factory, lease, now=utcnow())  # that worker is gone

    model_reply = classify_hook_model()
    ctx = env.job_ctx(
        build_pipeline(env.deps(fast=model_reply, contacts=HookedContacts()), saver), holder="W2"
    )
    with pytest.raises(Retry) as deferred:
        await job()(ctx, reply["message_id"])
    assert (deferred.value.defer_score or 0) > 0
    assert (await env.message(reply["message_id"])).processed_at is None
    assert model_reply.entered == 0
    assert await env.lease_is_free(first["ticket_id"])  # the deferred job holds nothing

    resumed_model = classify_hook_model()
    ctx_first = env.job_ctx(
        build_pipeline(env.deps(fast=resumed_model, contacts=HookedContacts()), saver),
        holder="W3",
    )
    assert await job()(ctx_first, first["message_id"]) == "processed"
    assert resumed_model.entered == 0  # classify was committed before the crash
    assert await job()(ctx, reply["message_id"]) == "processed"  # now it is the reply's turn
    assert model_reply.entered == 1
    assert len(await env.events(first["ticket_id"], "message.classified")) == 2


@pytest.mark.parametrize(
    ("resumed_with", "expected_status", "expected_reason"),
    [("2.0", "human_review", "graph_version_incompatible"), ("1.1", "triaged", None)],
)
async def test_resume_checks_the_major_graph_version(
    env: DurableEnv,
    monkeypatch: pytest.MonkeyPatch,
    resumed_with: str,
    expected_status: str,
    expected_reason: str | None,
) -> None:
    pipeline_mod: Any = importlib.import_module("agent.pipeline")
    monkeypatch.setattr(pipeline_mod, "GRAPH_VERSION", "1.0")
    ids = await env.deliver_mail()
    saver = FlakySaver()

    async def arm(index: int) -> None:
        saver.arm()

    crashed = build_pipeline(
        env.deps(fast=classify_hook_model(arm), contacts=HookedContacts()), saver
    )
    lease = await acquire(env, ids, "W1")
    with pytest.raises(SimulatedCrash):
        await crashed(UUID(ids["message_id"]), lease)
    await LEASE.release(env.factory, lease, now=utcnow())

    monkeypatch.setattr(pipeline_mod, "GRAPH_VERSION", resumed_with)
    ctx = env.job_ctx(
        build_pipeline(env.deps(fast=classify_hook_model(), contacts=HookedContacts()), saver),
        holder="W2",
    )
    assert await job()(ctx, ids["message_id"]) == "processed"
    ticket = await env.ticket(ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == (expected_status, expected_reason)
    assert (await env.message(ids["message_id"])).processed_at is not None


# --- the job around the pipeline ---------------------------------------------------------------
async def test_a_live_lease_of_another_worker_defers_the_job(env: DurableEnv) -> None:
    ids = await env.deliver_mail()
    await acquire(env, ids, "OTHER")
    model = classify_hook_model()
    ctx = env.job_ctx(
        build_pipeline(env.deps(fast=model, contacts=HookedContacts()), InMemorySaver()),
        holder="W",
    )
    with pytest.raises(Retry) as deferred:
        await job()(ctx, ids["message_id"])
    assert (deferred.value.defer_score or 0) > 0
    assert model.entered == 0
    assert (await env.message(ids["message_id"])).processed_at is None
    lease = await env.lease_row(ids["ticket_id"])
    assert lease is not None and lease["holder"] == "OTHER"  # untouched


async def test_a_failing_pipeline_releases_the_lease_and_leaves_the_message_unprocessed(
    env: DurableEnv,
) -> None:
    ids = await env.deliver_mail()

    received: list[tuple[Any, Any]] = []

    async def failing(message_id: UUID, lease: Any) -> None:
        received.append((message_id, lease))
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await job()(env.job_ctx(failing, holder="W"), ids["message_id"])
    ((got_id, got_lease),) = received
    assert got_id == UUID(ids["message_id"])  # the id, not a session and a row
    assert (got_lease.holder, got_lease.ticket_id) == ("W", UUID(ids["ticket_id"]))
    assert got_lease.fence >= 1
    assert (await env.message(ids["message_id"])).processed_at is None
    assert await env.lease_is_free(ids["ticket_id"])


async def test_a_finished_job_releases_the_lease_and_is_not_repeated(
    env: DurableEnv,
) -> None:
    ids = await env.deliver_mail()
    ctx = env.job_ctx(
        build_pipeline(
            env.deps(fast=classify_hook_model(), contacts=HookedContacts()), InMemorySaver()
        ),
        holder="W",
    )
    assert await job()(ctx, ids["message_id"]) == "processed"
    assert await job()(ctx, ids["message_id"]) == "already_processed"
    assert await env.lease_is_free(ids["ticket_id"])
