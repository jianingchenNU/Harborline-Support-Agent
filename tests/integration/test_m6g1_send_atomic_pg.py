# ruff: noqa: PT018, E501, F811
"""M6 gate round 1, finding F4: the send decision and the claim are one atomic step (real Postgres).

Defect: `send_gate` decides on the facts it reads, `send_reply` claims later; between the two
nodes another run can claim a reply to the same recipient (rate limit), a human can take the
ticket over or write HUMAN, and a crashed run can resume long after the decision.

Fix pinned here: in `send_reply`, inside the claim transaction and BEFORE the row is added, the run
takes the ticket lock (`SELECT ... FOR UPDATE`), then a transaction-level advisory lock per
lower-cased recipient address, rebuilds the send facts and decides again with the same
`decide_send`. Not sendable any more: the draft is held with that reason (the route of
`send_gate`'s hold: `draft.held`, `reply_hold`, `human_review`), nothing claimed, nothing sent. A
row that was claimed already keeps today's resume behaviour. Lock order everywhere: ticket first,
then address. The SQL of the rate count is unchanged.

Interface: `agent.nodes.send_reply.address_lock_key(address: str) -> int` (a signed 64-bit key for
`pg_advisory_xact_lock(bigint)`; the same for any casing of the address).

The window between the two nodes is reached with `CrashingSaver.after_node` (fakes/m54c_env.py): a
hook awaited right after the checkpoint of `send_gate`. Two workers have two connections.
"""

from __future__ import annotations

import asyncio
import importlib
import re
import uuid
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy.exc as sa_exc
from sqlalchemy import text

from fakes.m54b_env import SigningKeys
from fakes.m54b_fixtures import signing_keys  # noqa: F401  (pytest fixture)
from fakes.m54c_env import World
from fakes.m63_env import Died, ProbingOutbound, order_status_mail, owner_rows

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
async def world(tmp_path: Path, signing_keys: SigningKeys) -> Any:
    w = await World.open(tmp_path, signing_keys, autonomy_for=lambda _i: "L1")
    try:
        yield w
    finally:
        await w.close()


CLAIMS = "SELECT status FROM app.outbound_messages WHERE ticket_id = :t AND kind = 'reply'"
COUNTED = (
    "SELECT count(*) AS n FROM app.outbound_messages WHERE lower(to_addr) = :a"
    " AND kind IN ('reply', 'holding_reply') AND status IN ('sent', 'sending')"
)


async def prior_replies(world: World, n: int = 2) -> None:
    """`n` automatic replies to the world's sender, sent for real by earlier runs."""
    for i in range(n):
        ids, worker = await order_status_mail(world, holder=f"P{i}", outbound=ProbingOutbound())
        assert await worker.inbound(ids["message_id"]) == "processed"
    assert await counted(world) == n


async def counted(world: World) -> int:
    (row,) = await owner_rows(world, COUNTED, a=world.durable.address.lower())
    return int(row["n"])


async def ticket(world: World, ids: dict[str, Any]) -> dict[str, Any]:
    (row,) = await owner_rows(
        world,
        "SELECT status, status_reason, assignee_id, flags FROM app.tickets WHERE id = :t",
        t=uuid.UUID(ids["ticket_id"]),
    )
    return row


async def hold_event(world: World, ids: dict[str, Any]) -> list[dict[str, Any]]:
    rows = await owner_rows(
        world,
        "SELECT payload FROM app.ticket_events WHERE ticket_id = :t AND type = 'draft.held'",
        t=uuid.UUID(ids["ticket_id"]),
    )
    return [r["payload"] for r in rows]


async def draft_status(world: World, ids: dict[str, Any]) -> list[str]:
    rows = await owner_rows(
        world,
        "SELECT status FROM app.reply_drafts WHERE ticket_id = :t ORDER BY version",
        t=uuid.UUID(ids["ticket_id"]),
    )
    return [r["status"] for r in rows]


async def assert_held(world: World, ids: dict[str, Any], reason: str, out: ProbingOutbound) -> None:
    assert out.sent == [], "nothing was sent"
    assert await owner_rows(world, CLAIMS, t=uuid.UUID(ids["ticket_id"])) == [], "nothing claimed"
    assert [p["reason"] for p in await hold_event(world, ids)] == [reason]
    assert await draft_status(world, ids) == ["held"]
    row = await ticket(world, ids)
    assert row["status"] == "human_review"
    assert row["status_reason"] == reason


# --- two tickets of one sender at two sent replies: exactly one sends --------------------------------------
async def test_another_runs_claim_between_the_gate_and_the_claim_holds_the_second_reply(
    world: World,
) -> None:
    await prior_replies(world, 2)
    out_a, out_b = ProbingOutbound(), ProbingOutbound()
    ids_a, wa = await order_status_mail(world, holder="WA", outbound=out_a)
    ids_b, wb = await order_status_mail(world, holder="WB", outbound=out_b)

    async def b_runs_completely() -> None:  # B decides, claims and sends while A waits at the seam
        assert await wb.inbound(ids_b["message_id"]) == "processed"

    wa.saver.after_node = {"send_gate": b_runs_completely}
    assert await wa.inbound(ids_a["message_id"]) == "processed"
    assert len(out_b.sent) == 1 and await owner_rows(world, CLAIMS, t=uuid.UUID(ids_b["ticket_id"]))
    await assert_held(world, ids_a, "reply_rate_limited", out_a)
    assert await counted(world) == 3, "never a fourth automatic reply in the window"


async def test_two_runs_at_the_seam_together_send_exactly_one(world: World) -> None:
    await prior_replies(world, 2)
    out_a, out_b = ProbingOutbound(), ProbingOutbound()
    ids_a, wa = await order_status_mail(world, holder="WA", outbound=out_a)
    ids_b, wb = await order_status_mail(world, holder="WB", outbound=out_b)
    barrier = asyncio.Barrier(2)  # both have passed the gate on a count of two before either claims

    async def meet() -> None:
        await asyncio.wait_for(barrier.wait(), timeout=60)

    wa.saver.after_node = {"send_gate": meet}
    wb.saver.after_node = {"send_gate": meet}
    results = await asyncio.gather(wa.inbound(ids_a["message_id"]), wb.inbound(ids_b["message_id"]))
    assert results == ["processed", "processed"]
    assert len(out_a.sent) + len(out_b.sent) == 1, "exactly one of the two sends"
    sender, other_ids, other_out = (ids_a, ids_b, out_b) if out_a.sent else (ids_b, ids_a, out_a)
    assert len(await owner_rows(world, CLAIMS, t=uuid.UUID(sender["ticket_id"]))) == 1
    await assert_held(world, other_ids, "reply_rate_limited", other_out)
    assert await counted(world) == 3


async def test_below_the_limit_both_send(world: World) -> None:
    await prior_replies(world, 1)
    out_a, out_b = ProbingOutbound(), ProbingOutbound()
    ids_a, wa = await order_status_mail(world, holder="WA", outbound=out_a)
    ids_b, wb = await order_status_mail(world, holder="WB", outbound=out_b)
    barrier = asyncio.Barrier(2)

    async def meet() -> None:
        await asyncio.wait_for(barrier.wait(), timeout=60)

    wa.saver.after_node = {"send_gate": meet}
    wb.saver.after_node = {"send_gate": meet}
    await asyncio.gather(wa.inbound(ids_a["message_id"]), wb.inbound(ids_b["message_id"]))
    assert len(out_a.sent) == 1 and len(out_b.sent) == 1
    assert await counted(world) == 3


# --- a takeover, an escalation or HUMAN between the nodes ---------------------------------------------------------
async def take_over(world: World, ids: dict[str, Any]) -> None:
    sam = await world.person("sam")
    async with world.api.owner.begin() as c:
        await c.execute(
            text("UPDATE app.tickets SET assignee_id = :u WHERE id = :t"),
            {"u": str(sam.id), "t": uuid.UUID(ids["ticket_id"])},
        )


async def escalate(world: World, ids: dict[str, Any]) -> None:
    async with world.api.owner.begin() as c:
        await c.execute(
            text(
                "UPDATE app.tickets SET status = 'escalated', status_reason = 'compliance'"
                " WHERE id = :t"
            ),
            {"t": uuid.UUID(ids["ticket_id"])},
        )


async def write_human(world: World, ids: dict[str, Any]) -> None:
    async with world.api.owner.begin() as c:
        await c.execute(
            text(
                "UPDATE app.tickets SET flags = CASE WHEN flags @> '[\"human_requested\"]'::jsonb THEN flags"
                " ELSE flags || '[\"human_requested\"]'::jsonb END"
                " WHERE id = :t"
            ),
            {"t": uuid.UUID(ids["ticket_id"])},
        )


@pytest.mark.parametrize(
    ("change", "reason"),
    [(take_over, "taken_over"), (escalate, "escalated"), (write_human, "human_requested")],
)
async def test_a_change_between_the_gate_and_the_claim_holds_the_draft(
    world: World, change: Any, reason: str
) -> None:
    out = ProbingOutbound()
    ids, worker = await order_status_mail(world, holder="WA", outbound=out)

    async def flip() -> None:
        await change(world, ids)

    worker.saver.after_node = {"send_gate": flip}
    assert await worker.inbound(ids["message_id"]) == "processed"
    assert out.sent == [] and await owner_rows(world, CLAIMS, t=uuid.UUID(ids["ticket_id"])) == []
    assert [p["reason"] for p in await hold_event(world, ids)] == [reason]
    assert await draft_status(world, ids) == ["held"]
    row = await ticket(world, ids)
    assert row["status"] != "resolved"
    if reason == "taken_over":
        assert row["assignee_id"] is not None, "the human keeps the ticket"


# --- a crash after the decision and before the claim: the resume decides again ----------------------------------------
async def test_a_run_that_dies_between_the_gate_and_the_claim_decides_again_when_resumed(
    world: World,
) -> None:
    first, second = ProbingOutbound(), ProbingOutbound()
    ids, w1 = await order_status_mail(world, holder="W1", outbound=first)

    async def die() -> None:
        raise Died("between the gate and the claim")

    w1.saver.after_node = {"send_gate": die}
    with pytest.raises(Died):
        await w1.inbound(ids["message_id"])
    assert first.sent == [] and await owner_rows(world, CLAIMS, t=uuid.UUID(ids["ticket_id"])) == []
    await take_over(world, ids)  # a human takes the ticket while the run is dead
    w2 = await world.worker("W2", model=w1.model, outbound=second)
    assert await w2.inbound(ids["message_id"]) == "processed"
    assert second.sent == [] and first.sent == []
    assert await owner_rows(world, CLAIMS, t=uuid.UUID(ids["ticket_id"])) == []
    assert [p["reason"] for p in await hold_event(world, ids)] == ["taken_over"]


async def test_a_resume_without_any_change_still_sends_once(world: World) -> None:
    first, second = ProbingOutbound(), ProbingOutbound()
    ids, w1 = await order_status_mail(world, holder="W1", outbound=first)

    async def die() -> None:
        raise Died("between the gate and the claim")

    w1.saver.after_node = {"send_gate": die}
    with pytest.raises(Died):
        await w1.inbound(ids["message_id"])
    w2 = await world.worker("W2", model=w1.model, outbound=second)
    assert await w2.inbound(ids["message_id"]) == "processed"
    assert first.sent == [] and len(second.sent) == 1
    (claim,) = await owner_rows(world, CLAIMS, t=uuid.UUID(ids["ticket_id"]))
    assert claim["status"] == "sent"


# --- the locks: ticket first, then the address ---------------------------------------------------------------------------
def lock_key(address: str) -> int:
    return int(importlib.import_module("agent.nodes.send_reply").address_lock_key(address))


def test_the_address_lock_key_is_the_same_for_any_casing_and_fits_a_bigint() -> None:
    key = lock_key("Anna.Berg@Nordhavn.example")
    assert key == lock_key("anna.berg@nordhavn.example") == lock_key("ANNA.BERG@NORDHAVN.EXAMPLE")
    assert -(2**63) <= key < 2**63
    assert lock_key("anna.berg@nordhavn.example") != lock_key("lars.holm@kystbo.example")


async def test_the_claim_waits_for_the_address_lock_while_it_already_holds_the_ticket_lock(
    world: World,
) -> None:
    out = ProbingOutbound()
    ids, worker = await order_status_mail(world, holder="WA", outbound=out)
    ticket_id = uuid.UUID(ids["ticket_id"])
    key = lock_key(world.durable.address)
    holder = await world.api.owner.connect()
    task: asyncio.Task[str] | None = None
    try:
        tx = await holder.begin()
        await holder.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": key})
        task = asyncio.create_task(worker.inbound(ids["message_id"]))
        blocked = False
        for _ in range(150):  # up to 15 s: the run reaches `send_reply` and stops at the lock
            await asyncio.sleep(0.1)
            assert not task.done(), "the run did not wait for the address lock"
            async with world.api.owner.connect() as probe:
                try:
                    await probe.execute(text("SET LOCAL lock_timeout = '0'"))
                    await probe.execute(
                        text("SELECT 1 FROM app.tickets WHERE id = :t FOR UPDATE NOWAIT"),
                        {"t": ticket_id},
                    )
                except sa_exc.DBAPIError:
                    blocked = True
                finally:
                    await probe.rollback()
            if blocked:
                break
        assert blocked, "the run waits for the address lock holding the ticket lock (ticket first)"
        assert out.sent == []
        assert await owner_rows(world, CLAIMS, t=ticket_id) == []
        await tx.commit()
        assert await asyncio.wait_for(task, timeout=60) == "processed"
        assert len(out.sent) == 1
    finally:
        if task is not None and not task.done():
            task.cancel()
        await holder.close()
    # a transaction-level lock: nothing is left once the run is done
    async with world.api.owner.connect() as c:
        got = (await c.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": key})).scalar_one()
        assert got is True
        await c.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})


# --- one rule set -----------------------------------------------------------------------------------------------------------
def test_send_reply_decides_again_with_the_same_decide_send_and_has_no_second_rule_set() -> None:
    source = (REPO / "packages/agent/src/agent/nodes/send_reply.py").read_text(encoding="utf-8")
    assert "decide_send" in source
    assert "send_facts" in source
    assert (
        "pg_advisory_xact_lock" in source and "FOR UPDATE" in source.upper()
    ) or "with_for_update" in source
    for second_rule in (
        "RATE_LIMIT",
        "RATE_WINDOW",
        "reply_rate_limited",
        "taken_over",
        "human_requested",
    ):
        assert second_rule not in re.sub(r'""".*?"""', "", source, flags=re.DOTALL), second_rule
    assert source.index("with_for_update") < source.index("pg_advisory_xact_lock"), "ticket first"
    gate = (REPO / "packages/agent/src/agent/nodes/send_gate.py").read_text(encoding="utf-8")
    assert "func.lower(OutboundMessage.to_addr) == to_addr" in gate, "the rate count is unchanged"
