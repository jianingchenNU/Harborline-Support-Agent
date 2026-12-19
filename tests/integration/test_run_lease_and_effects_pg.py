# ruff: noqa: PT012, PT018
"""M5.1b: the fenced per-ticket lease and the node-effect record, on the dev Postgres.

Rolled-back `IntakeEnv` (one connection, savepoints): time is injected, nothing sleeps.

Owner ruling B (2026-12-18): "Every node-effect transaction verifies that the lease is still held
by this run (holder and a fencing counter) and aborts without writing if not; the lease duration
is stated and exceeds the longest allowed model call plus the tool timeout."

Interface fixed for the implementer (`agent.runs.lease`, `agent.runs.effects`):

    @dataclass(frozen=True) class Lease:
        ticket_id: UUID; message_id: UUID; holder: str; fence: int; expires_at: datetime
        duration: timedelta = LEASE_DURATION      # used by renew() and by the pipeline's renewals
    class LeaseLost(Exception)
    async acquire(session_factory, *, ticket_id, message_id, holder, now,
                  duration=LEASE_DURATION) -> Lease | None
        # None while ANOTHER holder's lease is live; a new or expired row is taken with fence + 1
    async renew(session_factory, lease, *, now) -> Lease        # LeaseLost if holder/fence differ
                                                                # or the lease has expired
    async release(session_factory, lease, *, now) -> None       # fenced no-op when lost; the row
                                                                # is expired, NOT deleted (the
                                                                # fence counter must survive)
    async stored_effect(session_factory, lease, *, node, seq=0) -> dict | None
    node_effect(session_factory, lease, *, node, seq=0, clock) -> async context manager
        # eff.stored: dict | None (the update recorded earlier); eff.session: the open
        # transaction; eff.update: dict set by the body. On exit: lease still (holder, fence,
        # not expired)? yes -> insert the effect row (if none stored) and commit; no -> rollback,
        # raise LeaseLost and write nothing.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import func, select, text

from common.tickets.models import GraphNodeEffect, Ticket, TicketEvent
from fakes.durable_env import Lazy
from fakes.eml import build_eml
from fakes.intake_env import FIXED_NOW, IntakeEnv

pytestmark = pytest.mark.integration

LEASE: Any = Lazy("agent.runs.lease")
EFFECTS: Any = Lazy("agent.runs.effects")
SHORT = timedelta(minutes=5)


async def a_message(env: IntakeEnv) -> tuple[UUID, UUID]:
    raw = build_eml(message_id="<lease-1@nordhavn.example>", subject="Order question")
    r = await env.deliver(raw)
    assert r.status_code == 200, r.text
    body = r.json()
    return UUID(body["ticket_id"]), UUID(body["message_id"])


async def acquire(env: IntakeEnv, ids: tuple[UUID, UUID], holder: str, at: Any = FIXED_NOW) -> Any:
    return await LEASE.acquire(
        env.factory, ticket_id=ids[0], message_id=ids[1], holder=holder, now=at, duration=SHORT
    )


# --- lease -------------------------------------------------------------------------------------
async def test_acquiring_a_free_ticket_gives_a_lease_with_a_fence(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    lease = await acquire(intake, ids, "A")
    assert lease is not None
    assert (lease.ticket_id, lease.message_id, lease.holder) == (ids[0], ids[1], "A")
    assert lease.fence == 1
    assert lease.expires_at == FIXED_NOW + SHORT


async def test_a_live_lease_of_another_holder_blocks(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    assert await acquire(intake, ids, "A") is not None
    assert await acquire(intake, ids, "B", FIXED_NOW + timedelta(minutes=4)) is None


async def test_an_expired_lease_is_taken_over_with_the_next_fence(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    first = await acquire(intake, ids, "A")
    second = await acquire(intake, ids, "B", FIXED_NOW + SHORT + timedelta(seconds=1))
    assert first is not None and second is not None
    assert second.fence == first.fence + 1
    assert second.holder == "B"


async def test_a_stale_holder_cannot_renew_after_a_takeover(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    first = await acquire(intake, ids, "A")
    late = FIXED_NOW + SHORT + timedelta(seconds=1)
    assert await acquire(intake, ids, "B", late) is not None
    with pytest.raises(LEASE.LeaseLost):
        await LEASE.renew(intake.factory, first, now=late)


async def test_renew_extends_the_expiry_and_keeps_the_fence(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    lease = await acquire(intake, ids, "A")
    later = FIXED_NOW + timedelta(minutes=3)
    renewed = await LEASE.renew(intake.factory, lease, now=later)
    assert renewed.fence == lease.fence
    assert renewed.holder == "A"
    assert renewed.expires_at == later + SHORT
    # B still cannot take it at the original expiry
    assert await acquire(intake, ids, "B", FIXED_NOW + SHORT + timedelta(seconds=1)) is None


async def test_renewing_an_expired_lease_nobody_took_is_lost(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    lease = await acquire(intake, ids, "A")
    with pytest.raises(LEASE.LeaseLost):
        await LEASE.renew(intake.factory, lease, now=FIXED_NOW + SHORT + timedelta(seconds=1))


async def test_release_frees_the_ticket_and_the_fence_keeps_growing(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    first = await acquire(intake, ids, "A")
    await LEASE.release(intake.factory, first, now=FIXED_NOW + timedelta(seconds=5))
    second = await acquire(intake, ids, "B", FIXED_NOW + timedelta(seconds=6))
    assert second is not None
    assert second.fence > first.fence  # a stale fence can never match a later lease


async def test_a_stale_release_does_not_free_the_new_holders_lease(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    first = await acquire(intake, ids, "A")
    late = FIXED_NOW + SHORT + timedelta(seconds=1)
    assert await acquire(intake, ids, "B", late) is not None
    await LEASE.release(intake.factory, first, now=late)  # fenced no-op, no exception
    assert await acquire(intake, ids, "C", late + timedelta(seconds=1)) is None


# --- node effects ------------------------------------------------------------------------------
async def test_a_nodes_writes_and_its_effect_row_commit_together(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    lease = await acquire(intake, ids, "A")
    update = {"path": ["classify"], "classification": {"x": 1}}
    async with EFFECTS.node_effect(
        intake.factory, lease, node="classify", seq=0, clock=lambda: FIXED_NOW
    ) as eff:
        assert eff.stored is None
        ticket = await eff.session.get(Ticket, ids[0])
        ticket.primary_intent = "order_status"
        eff.update = update
    assert (await intake.ticket(ids[0])).primary_intent == "order_status"
    async with intake.factory() as s:
        row = await s.get(GraphNodeEffect, (ids[1], "classify", 0))
        assert row is not None and row.update == update


async def test_rerunning_a_node_finds_its_effect_and_writes_nothing(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    lease = await acquire(intake, ids, "A")
    update = {"path": ["classify"]}

    async def attempt() -> Any:
        async with EFFECTS.node_effect(
            intake.factory, lease, node="classify", seq=0, clock=lambda: FIXED_NOW
        ) as eff:
            if eff.stored is None:
                ticket = await eff.session.get(Ticket, ids[0])
                ticket.priority = "high"
                eff.update = update
            return eff.stored

    assert await attempt() is None
    events_before = await intake.count_events()
    assert await attempt() == update  # the stored update comes back
    assert await intake.count_events() == events_before
    async with intake.factory() as s:
        n = (
            await s.execute(
                select(func.count())
                .select_from(GraphNodeEffect)
                .where(GraphNodeEffect.message_id == ids[1])
            )
        ).scalar_one()
    assert n == 1
    assert await EFFECTS.stored_effect(intake.factory, lease, node="classify", seq=0) == update
    assert await EFFECTS.stored_effect(intake.factory, lease, node="classify", seq=1) is None


async def test_the_same_node_with_another_seq_is_another_effect(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    lease = await acquire(intake, ids, "A")
    for seq in (0, 1):
        async with EFFECTS.node_effect(
            intake.factory, lease, node="run_sop", seq=seq, clock=lambda: FIXED_NOW
        ) as eff:
            assert eff.stored is None
            eff.update = {"seq": seq}
    async with intake.factory() as s:
        rows = (
            await s.execute(select(GraphNodeEffect.seq).where(GraphNodeEffect.message_id == ids[1]))
        ).scalars()
        assert sorted(rows) == [0, 1]


async def test_a_lost_lease_writes_nothing_at_all(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    a = await acquire(intake, ids, "A")
    late = FIXED_NOW + SHORT + timedelta(seconds=1)
    assert await acquire(intake, ids, "B", late) is not None  # takeover: fence + 1
    events_before = await intake.count_events()
    with pytest.raises(LEASE.LeaseLost):
        async with EFFECTS.node_effect(
            intake.factory, a, node="classify", seq=0, clock=lambda: late
        ) as eff:
            ticket = await eff.session.get(Ticket, ids[0])
            ticket.primary_intent = "refund_request"
            eff.session.add(
                TicketEvent(ticket_id=ids[0], type="message.classified", actor="agent", payload={})
            )
            eff.update = {"path": ["classify"]}
    assert (await intake.ticket(ids[0])).primary_intent is None
    assert await intake.count_events() == events_before
    async with intake.factory() as s:
        assert await s.get(GraphNodeEffect, (ids[1], "classify", 0)) is None


async def test_an_expired_lease_nobody_took_also_aborts_the_write(intake: IntakeEnv) -> None:
    ids = await a_message(intake)
    a = await acquire(intake, ids, "A")
    late = FIXED_NOW + SHORT + timedelta(seconds=1)
    with pytest.raises(LEASE.LeaseLost):
        async with EFFECTS.node_effect(
            intake.factory, a, node="classify", seq=0, clock=lambda: late
        ) as eff:
            ticket = await eff.session.get(Ticket, ids[0])
            ticket.priority = "urgent"
            eff.update = {"path": ["classify"]}
    row = (await intake.ticket(ids[0])).priority
    assert row != "urgent"
    async with intake.factory() as s:
        count = (
            await s.execute(
                text("SELECT count(*) FROM app.graph_node_effects WHERE message_id = :m"),
                {"m": ids[1]},
            )
        ).scalar_one()
        assert count == 0
