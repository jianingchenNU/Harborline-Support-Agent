# ruff: noqa: PT018, F811
"""M5.7 T-SWP-1..3: the sweeper (m5b-plan §8, §11.3) on committed rows of the dev Postgres, run as
`app_worker`, time injected, `ctx["redis"]` a recording fake (`fakes.m57_env`; the interfaces
these tests fix are listed in that module's docstring, together with the owner decisions).
"""

from __future__ import annotations

import importlib
import uuid
from datetime import timedelta
from typing import Any

import pytest

from fakes.m57_env import NOW, SWEEP_AFTER, SweepWorld, sweep_world  # noqa: F401

pytestmark = pytest.mark.integration

YOUNG = SWEEP_AFTER - timedelta(minutes=1)
STALE = SWEEP_AFTER + timedelta(minutes=1)


def sweeper() -> Any:
    return importlib.import_module("worker.sweeper")


# --- T-SWP-1: which unprocessed messages ---
async def test_an_old_unprocessed_message_is_enqueued_once_with_a_fresh_job_id(
    sweep_world: SweepWorld,
) -> None:
    w = sweep_world
    _, mid = await w.stale_message(age=STALE)
    await w.sweep()
    assert w.redis.jobs("process_inbound_message", mid) == [
        ((str(mid),), {"_job_id": f"sweep:{mid}:1"})
    ]
    assert await w.sweep_count(mid) == 1


@pytest.mark.parametrize("age", [timedelta(0), timedelta(minutes=5), YOUNG])
async def test_a_message_not_older_than_the_limit_is_left_alone(
    sweep_world: SweepWorld, age: timedelta
) -> None:
    w = sweep_world
    _, mid = await w.stale_message(age=age)
    await w.sweep()
    assert w.inbound_jobs(mid) == []
    assert await w.sweep_count(mid) == 0


async def test_the_limit_is_ten_minutes_and_exceeds_the_lease() -> None:
    lease = importlib.import_module("agent.runs.lease")
    module = sweeper()
    assert timedelta(minutes=10) == module.SWEEP_AFTER
    assert module.SWEEP_AFTER > lease.LEASE_DURATION  # T-SWP-4
    assert module.SWEEP_ROUNDS == 3
    assert timedelta(minutes=2) == module.RESUME_AFTER


async def test_a_processed_message_is_left_alone(sweep_world: SweepWorld) -> None:
    w = sweep_world
    _, mid = await w.stale_message(age=STALE, processed=True)
    await w.sweep()
    assert w.inbound_jobs(mid) == []
    assert await w.sweep_count(mid) == 0


async def test_a_message_that_is_processed_between_sweeps_is_not_enqueued_again(
    sweep_world: SweepWorld,
) -> None:
    w = sweep_world
    _, mid = await w.stale_message(age=STALE)
    await w.sweep()
    await w.process(mid)
    w.advance(timedelta(minutes=5))
    await w.sweep()
    assert w.inbound_jobs(mid) == [f"sweep:{mid}:1"]


async def test_an_outbound_message_is_never_enqueued(sweep_world: SweepWorld) -> None:
    w = sweep_world
    _, mid = await w.stale_message(age=STALE)
    await w.exec("UPDATE app.messages SET direction = 'outbound' WHERE id = :m", m=mid)
    await w.sweep()
    assert w.inbound_jobs(mid) == []


async def test_each_sweep_round_uses_a_fresh_job_id_and_the_fourth_is_a_flag(
    sweep_world: SweepWorld,
) -> None:
    """ARQ2: the webhook's `inbound:<id>` (and a finished sweep's) result key makes a repeated id
    a silent no-op, so every round has its own id; after three rounds the message is stuck."""
    w = sweep_world
    tid, mid = await w.stale_message(age=STALE)
    for _ in range(3):
        await w.sweep()
        w.advance(timedelta(minutes=5))
    assert w.inbound_jobs(mid) == [f"sweep:{mid}:1", f"sweep:{mid}:2", f"sweep:{mid}:3"]
    assert await w.sweep_count(mid) == 3
    await w.sweep()  # still unprocessed after the third job: no fourth enqueue, a flag instead
    assert w.inbound_jobs(mid) == [f"sweep:{mid}:1", f"sweep:{mid}:2", f"sweep:{mid}:3"]
    assert await w.flags(tid) == ["processing_stuck"]
    (event,) = await w.sla.events(tid, "ticket.processing_stuck")
    assert event["actor"] == "system"
    assert event["payload"] == {"message_id": str(mid)}


async def test_the_stuck_flag_and_event_are_written_once(sweep_world: SweepWorld) -> None:
    w = sweep_world
    tid, mid = await w.stale_message(age=STALE, sweep_count=3)
    for _ in range(4):
        await w.sweep()
        w.advance(timedelta(minutes=5))
    assert await w.flags(tid) == ["processing_stuck"]
    assert len(await w.sla.events(tid, "ticket.processing_stuck")) == 1
    assert w.inbound_jobs(mid) == []
    assert await w.sweep_count(mid) == 3  # the cap is never exceeded


async def test_a_stuck_flag_keeps_the_flags_a_ticket_already_has(sweep_world: SweepWorld) -> None:
    w = sweep_world
    tid, _ = await w.stale_message(age=STALE, sweep_count=3, flags=["needs_review"])
    await w.sweep()
    assert sorted(await w.flags(tid)) == ["needs_review", "processing_stuck"]


async def test_a_stuck_message_is_not_flagged_while_the_third_job_may_still_run(
    sweep_world: SweepWorld,
) -> None:
    """Rounds 1..3 are enqueued; the flag is for a message found unprocessed AFTER them."""
    w = sweep_world
    tid, mid = await w.stale_message(age=STALE, sweep_count=2)
    await w.sweep()
    assert w.inbound_jobs(mid) == [f"sweep:{mid}:3"]
    assert "processing_stuck" not in await w.flags(tid)


# --- T-SWP-1: a run waiting for a human is not resumed ---
async def test_a_message_parked_at_a_request_awaiting_a_decision_is_never_swept(
    sweep_world: SweepWorld,
) -> None:
    w = sweep_world
    req = await w.request_on_stale_message(age=timedelta(hours=30))
    for _ in range(5):
        await w.sweep()
        w.advance(timedelta(minutes=5))
    assert w.inbound_jobs(req.message_id) == []
    assert w.resume_jobs(req.id) == []
    assert await w.sweep_count(req.message_id) == 0
    assert await w.flags(req.ticket_id) == []  # waiting for a human is not "stuck"


async def test_a_worker_restart_does_not_resume_a_pending_approval_until_it_is_decided(
    sweep_world: SweepWorld,
) -> None:
    """features/06 'Pending approvals survive a worker restart': a new worker process sweeps
    (a new context, the startup run of the cron); the pending request is left alone; once sam
    approves, the next sweep resumes it from the persisted checkpoint (the resume job)."""
    w = sweep_world
    req = await w.request_on_stale_message(age=timedelta(hours=2))
    await w.sweep(ctx=w.ctx())  # the restarted worker's startup sweep
    assert w.inbound_jobs(req.message_id) == []
    assert w.resume_jobs(req.id) == []
    await w.decide(req, "approved", ago=timedelta(minutes=3))
    await w.sweep(ctx=w.ctx())
    assert w.resume_jobs(req.id) == [sweeper().resume_job_id(req.id, w.now)]


@pytest.mark.parametrize("status", ["approved", "rejected", "taken_over"])
async def test_a_decided_request_whose_run_was_not_resumed_is_resumed_with_its_id_only(
    sweep_world: SweepWorld, status: str
) -> None:
    w = sweep_world
    req = await w.request_on_stale_message(age=timedelta(hours=1))
    await w.decide(req, status, ago=timedelta(minutes=3))
    await w.sweep()
    assert w.redis.jobs("resume_approval", req.id) == [
        ((str(req.id),), {"_job_id": sweeper().resume_job_id(req.id, w.now)})
    ]  # ruling C: the argument is the approval id and nothing else


@pytest.mark.parametrize("status", ["approved", "rejected", "taken_over"])
async def test_a_message_with_an_unclosed_decided_request_is_resumed_only_through_the_resume_job(
    sweep_world: SweepWorld, status: str
) -> None:
    """Owner ruling (M5.7): one path, no double processing. The message is old and unprocessed,
    but its request is decided and not closed: only `resume_approval` is enqueued, never a
    `sweep:<id>:<k>` inbound job, and no round is counted."""
    w = sweep_world
    req = await w.request_on_stale_message(age=timedelta(hours=1))
    await w.decide(req, status, ago=timedelta(minutes=3))
    for _ in range(3):
        await w.sweep()
        w.advance(timedelta(minutes=5))
    assert w.inbound_jobs(req.message_id) == []
    assert await w.sweep_count(req.message_id) == 0
    assert len(w.resume_jobs(req.id)) == 3  # one per 5-minute bucket, none under an inbound id
    assert await w.flags(req.ticket_id) == []


async def test_a_request_decided_less_than_two_minutes_ago_is_given_time(
    sweep_world: SweepWorld,
) -> None:
    w = sweep_world
    req = await w.request_on_stale_message(age=timedelta(hours=1))
    await w.decide(req, "approved", ago=timedelta(minutes=1, seconds=59))
    await w.sweep()
    assert w.resume_jobs(req.id) == []
    w.advance(timedelta(seconds=2))
    await w.sweep()
    assert len(w.resume_jobs(req.id)) == 1


@pytest.mark.parametrize(
    ("closure", "reason"),
    [
        ("voided", "ticket_not_actionable"),
        ("expired", "token_expired"),
        ("consumed", "all_actions_executed"),
    ],
)
async def test_a_closed_request_is_not_resumed(
    sweep_world: SweepWorld, closure: str, reason: str
) -> None:
    w = sweep_world
    req = await w.request_on_stale_message(age=timedelta(hours=1))
    await w.decide(req, "approved", ago=timedelta(minutes=30))
    await w.sla.close_request(req, closure, reason)
    await w.sweep()
    assert w.resume_jobs(req.id) == []


async def test_a_decided_request_of_a_processed_message_is_not_resumed(
    sweep_world: SweepWorld,
) -> None:
    w = sweep_world
    req = await w.request_on_stale_message(age=timedelta(hours=1))
    await w.decide(req, "rejected", ago=timedelta(minutes=30))
    await w.process(req.message_id)
    await w.sweep()
    assert w.resume_jobs(req.id) == []
    assert w.inbound_jobs(req.message_id) == []


async def test_the_resume_job_id_changes_every_five_minutes_so_a_finished_job_cannot_block_it(
    sweep_world: SweepWorld,
) -> None:
    """ARQ2: `resume:<id>` stays a no-op while its result key exists; the sweep uses its own id
    per 5-minute bucket: the same id within a bucket (arq dedupes it), another one later."""
    w = sweep_world
    req = await w.request_on_stale_message(age=timedelta(hours=1))
    await w.decide(req, "approved", ago=timedelta(minutes=3))
    first = sweeper().resume_job_id(req.id, w.now)
    await w.sweep()
    await w.sweep()  # same instant: the same id, the fake queue (like arq) refuses the second
    assert w.resume_jobs(req.id) == [first]
    w.advance(timedelta(minutes=5))
    await w.sweep()
    ids = w.resume_jobs(req.id)
    assert len(ids) == 2 and ids[0] == first and ids[1] != first
    assert ids[1] == sweeper().resume_job_id(req.id, w.now)


# --- T-SWP-2: the lease ---
async def test_a_ticket_with_a_live_lease_is_left_alone(sweep_world: SweepWorld) -> None:
    w = sweep_world
    tid, mid = await w.stale_message(age=STALE)
    await w.hold_lease(tid, mid, until=timedelta(minutes=3))
    await w.sweep()
    assert w.inbound_jobs(mid) == []
    assert await w.sweep_count(mid) == 0  # not a round: the run is alive


async def test_a_lease_held_for_another_message_of_the_ticket_also_stops_the_sweep(
    sweep_world: SweepWorld,
) -> None:
    w = sweep_world
    tid, running = await w.stale_message(age=timedelta(minutes=1))
    _, waiting = await w.stale_message(age=STALE, ticket_id=tid)
    await w.hold_lease(tid, running, until=timedelta(minutes=4))
    await w.sweep()
    assert w.inbound_jobs(waiting) == []
    assert await w.sweep_count(waiting) == 0


async def test_an_expired_lease_does_not_stop_the_sweep(sweep_world: SweepWorld) -> None:
    w = sweep_world
    tid, mid = await w.stale_message(age=STALE)
    await w.hold_lease(tid, mid, until=timedelta(seconds=-1))
    await w.sweep()
    assert w.inbound_jobs(mid) == [f"sweep:{mid}:1"]


async def test_a_lease_that_runs_out_lets_the_next_sweep_through(sweep_world: SweepWorld) -> None:
    w = sweep_world
    tid, mid = await w.stale_message(age=STALE)
    await w.hold_lease(tid, mid, until=timedelta(minutes=3))
    await w.sweep()
    w.advance(timedelta(minutes=5))  # the lease (5 min at most) is over
    await w.sweep()
    assert w.inbound_jobs(mid) == [f"sweep:{mid}:1"]


async def test_a_decided_request_of_a_ticket_with_a_live_lease_is_not_resumed(
    sweep_world: SweepWorld,
) -> None:
    w = sweep_world
    req = await w.request_on_stale_message(age=timedelta(hours=1))
    await w.decide(req, "approved", ago=timedelta(minutes=10))
    await w.hold_lease(req.ticket_id, req.message_id, until=timedelta(minutes=2))
    await w.sweep()
    assert w.resume_jobs(req.id) == []
    w.advance(timedelta(minutes=3))
    await w.sweep()
    assert len(w.resume_jobs(req.id)) == 1


async def test_overlapping_sweeps_enqueue_a_message_and_a_resume_once(
    sweep_world: SweepWorld,
) -> None:
    """T-SWP-2: several workers sweeping at the same moment -> one job per message, one resume per
    request, one round counted. (The queue is slow so that the sweeps really overlap.)"""
    w = sweep_world
    w.redis.delay = 0.05
    _, mid = await w.stale_message(age=STALE)
    req = await w.request_on_stale_message(age=timedelta(hours=1))
    await w.decide(req, "approved", ago=timedelta(minutes=3))
    await w.sweeps_together(4)
    assert len(w.inbound_jobs(mid)) == 1
    assert await w.sweep_count(mid) == 1
    assert len(w.resume_jobs(req.id)) == 1


async def test_a_sweep_that_fails_to_enqueue_one_message_still_handles_the_others(
    sweep_world: SweepWorld,
) -> None:
    w = sweep_world
    _, bad = await w.stale_message(age=STALE)
    _, good = await w.stale_message(age=STALE)

    class Flaky:
        def __init__(self, inner: Any) -> None:
            self.inner = inner

        async def enqueue_job(self, function: str, *args: Any, **kwargs: Any) -> Any:
            if args and args[0] == str(bad):
                raise ConnectionError("valkey went away")
            return await self.inner.enqueue_job(function, *args, **kwargs)

    await w.sweep(ctx=w.ctx(redis=Flaky(w.redis)))
    assert w.inbound_jobs(good) == [f"sweep:{good}:1"]
    w.advance(timedelta(minutes=5))
    await w.sweep()  # the next run tries the failed one again
    assert f"sweep:{bad}:" in "".join(w.inbound_jobs(bad))


async def test_a_dying_process_is_not_swallowed(sweep_world: SweepWorld) -> None:
    w = sweep_world
    await w.stale_message(age=STALE)

    class Died(BaseException):
        pass

    class Dying:
        async def enqueue_job(self, *args: Any, **kwargs: Any) -> Any:
            raise Died

    with pytest.raises(Died):
        await w.sweep(ctx=w.ctx(redis=Dying()))


# --- the sweeper never acts on the buyer's behalf ---
async def test_the_sweep_runs_with_no_pipeline_and_no_model(sweep_world: SweepWorld) -> None:
    w = sweep_world
    _, mid = await w.stale_message(age=STALE)
    ctx = w.ctx()
    assert set(ctx) == {
        "session_factory",
        "redis",
        "clock",
        "sweeper_enabled",
    }  # nothing else is reachable
    await w.sweep(ctx=ctx)
    assert w.inbound_jobs(mid) == [f"sweep:{mid}:1"]


async def test_the_sweep_writes_no_message_outcome_itself(sweep_world: SweepWorld) -> None:
    w = sweep_world
    tid, mid = await w.stale_message(age=STALE)
    await w.sweep()
    (row,) = await w.sla.rows("SELECT processed_at FROM app.messages WHERE id = :m", m=mid)
    assert row["processed_at"] is None
    assert await w.sla.events(tid) == []  # a sweep round leaves no event (only the stuck one)
    assert await w.sla.outbound_rows(tid) == []


# --- off unless enabled ---
async def test_a_disabled_sweeper_touches_nothing(sweep_world: SweepWorld) -> None:
    """The running worker container runs the registered cron on the wall clock against the dev
    database; `on_startup` copies SWEEPER_ENABLED into `ctx["sweeper_enabled"]`; False returns
    before any table is touched (the session factory is never even called). A context WITHOUT
    the key is disabled too (the gate fails closed)."""
    w = sweep_world
    _, mid = await w.stale_message(age=STALE)

    def boom() -> Any:
        raise AssertionError("the disabled sweeper touched the database")

    off = w.ctx(sweeper_enabled=False)
    off["session_factory"] = boom
    keyless = {k: v for k, v in w.ctx().items() if k != "sweeper_enabled"}
    keyless["session_factory"] = boom
    await w.sweep(ctx=off)
    await w.sweep(ctx=keyless)
    main = importlib.import_module("worker.main")
    (job,) = [j for j in main.WorkerSettings.cron_jobs if j.name == "sweeper"]
    await job.coroutine(off)  # the registered entry point, as arq calls it
    await job.coroutine(keyless)
    assert w.redis.enqueued == []
    assert await w.sweep_count(mid) == 0
    await w.sweep(ctx=w.ctx(sweeper_enabled=True))
    assert w.inbound_jobs(mid) == [f"sweep:{mid}:1"]


async def test_the_sweep_is_the_registered_entry_point(sweep_world: SweepWorld) -> None:
    w = sweep_world
    _, mid = await w.stale_message(age=STALE)
    main = importlib.import_module("worker.main")
    (job,) = [j for j in main.WorkerSettings.cron_jobs if j.name == "sweeper"]
    await job.coroutine(w.ctx())
    assert w.inbound_jobs(mid) == [f"sweep:{mid}:1"]
    assert uuid.UUID(str(mid))
