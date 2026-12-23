# ruff: noqa: PT018, E501, F811
"""M6 gate round 2, finding G1 (blocking): the rate window's time is read UNDER the locks (real Postgres).

Defect: `send_reply` read `wall_now()` before it waited for the ticket and address locks. A claim
another run commits meanwhile has a later `claimed_at`, which `claimed_at <= now` does not count:
the reviewer reproduced four automatic replies to one address in 24 hours.

Fix pinned here: the time is read AFTER both locks are held, and that one value is used for the
count and for `claimed_at`. Under the address lock `now = max(wall_now(), newest claimed_at of this
address)`, so a clock that steps back (WSL2 did) or differs between hosts never hides a claim.
The rate-count SQL of `send_gate` stays unchanged.

The three orderings are deterministic: an external connection holds a lock, the test polls
`pg_blocking_pids` until the run is waiting for exactly that lock (a condition, never a sleep), and
only then does the other run go on. Orderings:
1. an external connection holds A's TICKET row; B claims and sends; A is released: A is held
   `reply_rate_limited`, three replies in total;
2. the same with the ADDRESS lock held by a second external connection while B waits for it, so
   B takes the lock after A has waited for the ticket row;
3. the wall clock steps back between two claims: the fourth reply is held; a third reply's
   `claimed_at` is never earlier than the newest earlier claim of that address.
"""

from __future__ import annotations

import asyncio
import importlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from test_m6g1_send_atomic_pg import assert_held, counted, lock_key, prior_replies

from fakes.m54b_env import SigningKeys
from fakes.m54b_fixtures import signing_keys  # noqa: F401  (pytest fixture)
from fakes.m54c_env import World
from fakes.m63_env import ProbingOutbound, order_status_mail, owner_rows

pytestmark = pytest.mark.integration

BLOCKED_BY = "SELECT count(*) AS n FROM pg_stat_activity WHERE :p = ANY(pg_blocking_pids(pid))"
CLAIM_TIMES = (
    "SELECT claimed_at FROM app.outbound_messages WHERE lower(to_addr) = :a"
    " AND kind = 'reply' ORDER BY claimed_at"
)


@pytest.fixture
async def world(tmp_path: Any, signing_keys: SigningKeys) -> Any:
    w = await World.open(tmp_path, signing_keys, autonomy_for=lambda _i: "L1")
    try:
        yield w
    finally:
        await w.close()


async def my_pid(conn: Any) -> int:
    pid = int((await conn.execute(text("SELECT pg_backend_pid()"))).scalar_one())
    await conn.rollback()  # the probe's autobegun transaction ends: the test begins its own
    return pid


async def wait_until_blocked_by(world: World, pid: int, *, runs: int = 1) -> None:
    """Poll (no fixed sleep) until `runs` backends wait for a lock `pid` holds."""
    for _ in range(600):  # at most 30 s
        (row,) = await owner_rows(world, BLOCKED_BY, p=pid)
        if int(row["n"]) >= runs:
            return
        await asyncio.sleep(0.05)
    pytest.fail(f"no run waited for the lock of backend {pid}")


# --- 1. the ticket row of A is held while B claims and sends -------------------------------------------------
async def test_a_run_that_waited_for_its_ticket_row_counts_the_claim_made_meanwhile(
    world: World,
) -> None:
    await prior_replies(world, 2)
    out_a, out_b = ProbingOutbound(), ProbingOutbound()
    ids_a, wa = await order_status_mail(world, holder="WA", outbound=out_a)
    ids_b, wb = await order_status_mail(world, holder="WB", outbound=out_b)
    ex = await world.api.owner.connect()
    held = asyncio.Event()
    pid = await my_pid(ex)

    async def hold_a_ticket() -> None:  # right after A's send_gate: the ticket row of A is locked
        await ex.begin()
        await ex.execute(
            text("SELECT 1 FROM app.tickets WHERE id = :t FOR UPDATE"),
            {"t": uuid.UUID(ids_a["ticket_id"])},
        )
        held.set()

    wa.saver.after_node = {"send_gate": hold_a_ticket}
    task = asyncio.create_task(wa.inbound(ids_a["message_id"]))
    try:
        await asyncio.wait_for(held.wait(), timeout=60)
        await wait_until_blocked_by(world, pid)  # A is waiting for its ticket row
        assert await wb.inbound(ids_b["message_id"]) == "processed"  # B claims and sends meanwhile
        assert len(out_b.sent) == 1 and await counted(world) == 3
        await ex.rollback()
        assert await asyncio.wait_for(task, timeout=60) == "processed"
    finally:
        await ex.close()
        if not task.done():
            task.cancel()
    await assert_held(world, ids_a, "reply_rate_limited", out_a)
    assert await counted(world) == 3, "never a fourth automatic reply in the window"


# --- 2. the same with the address lock held ------------------------------------------------------------------
async def test_a_run_that_waited_for_its_ticket_row_counts_a_claim_made_under_the_address_lock(
    world: World,
) -> None:
    await prior_replies(world, 2)
    out_a, out_b = ProbingOutbound(), ProbingOutbound()
    ids_a, wa = await order_status_mail(world, holder="WA", outbound=out_a)
    ids_b, wb = await order_status_mail(world, holder="WB", outbound=out_b)
    ticket_conn = await world.api.owner.connect()
    address_conn = await world.api.owner.connect()
    held = asyncio.Event()
    ticket_pid, address_pid = await my_pid(ticket_conn), await my_pid(address_conn)

    async def hold_a_ticket() -> None:
        await ticket_conn.begin()
        await ticket_conn.execute(
            text("SELECT 1 FROM app.tickets WHERE id = :t FOR UPDATE"),
            {"t": uuid.UUID(ids_a["ticket_id"])},
        )
        held.set()

    wa.saver.after_node = {"send_gate": hold_a_ticket}
    task_a = asyncio.create_task(wa.inbound(ids_a["message_id"]))
    task_b: asyncio.Task[str] | None = None
    try:
        await asyncio.wait_for(held.wait(), timeout=60)
        await wait_until_blocked_by(
            world, ticket_pid
        )  # A waits for its ticket row, time not yet read (fixed) or read (before)
        await address_conn.begin()
        await address_conn.execute(
            text("SELECT pg_advisory_xact_lock(:k)"), {"k": lock_key(world.durable.address)}
        )
        task_b = asyncio.create_task(wb.inbound(ids_b["message_id"]))
        await wait_until_blocked_by(world, address_pid)  # B waits for the address lock
        await address_conn.commit()  # B takes the address lock first and claims
        assert await asyncio.wait_for(task_b, timeout=60) == "processed"
        assert len(out_b.sent) == 1 and await counted(world) == 3
        await ticket_conn.rollback()  # now A goes on: its ticket row, then the address lock
        assert await asyncio.wait_for(task_a, timeout=60) == "processed"
    finally:
        await ticket_conn.close()
        await address_conn.close()
        for task in (task_a, task_b):
            if task is not None and not task.done():
                task.cancel()
    await assert_held(world, ids_a, "reply_rate_limited", out_a)
    assert await counted(world) == 3


# --- 3. the wall clock steps back between two claims ---------------------------------------------------------
def stepped_back(hours: float = 1.0) -> Any:
    return lambda: datetime.now(UTC) - timedelta(hours=hours)


async def test_a_wall_clock_that_stepped_back_does_not_hide_the_earlier_claims(
    world: World,
) -> None:
    await prior_replies(world, 3)
    out = ProbingOutbound()
    ids, worker = await order_status_mail(
        world, holder="WA", outbound=out, wall_clock=stepped_back()
    )
    assert await worker.inbound(ids["message_id"]) == "processed"
    await assert_held(world, ids, "reply_rate_limited", out)
    assert await counted(world) == 3


@pytest.mark.parametrize("hours", [0.01, 1.0, 30.0])
async def test_a_claim_is_never_stamped_earlier_than_the_newest_claim_of_its_address(
    world: World, hours: float
) -> None:
    await prior_replies(world, 2)
    before = [
        r["claimed_at"]
        for r in await owner_rows(world, CLAIM_TIMES, a=world.durable.address.lower())
    ]
    out = ProbingOutbound()
    ids, worker = await order_status_mail(
        world, holder="WA", outbound=out, wall_clock=stepped_back(hours)
    )
    assert await worker.inbound(ids["message_id"]) == "processed"
    assert len(out.sent) == 1, "two earlier replies: the third is still sent"
    (mine,) = await owner_rows(
        world,
        "SELECT claimed_at FROM app.outbound_messages WHERE ticket_id = :t AND kind = 'reply'",
        t=uuid.UUID(ids["ticket_id"]),
    )
    assert mine["claimed_at"] >= max(before), (
        "claimed_at = max(wall clock, newest claim of the address)"
    )
    assert len(before) == 2


def test_the_rate_window_is_unchanged() -> None:
    """The rate-count SQL of `send_gate` is unchanged: a window of 24 h up to `now`."""
    gate = importlib.import_module("agent.send_policy")
    assert gate.RATE_LIMIT == 3
    assert timedelta(hours=24) == gate.RATE_WINDOW
