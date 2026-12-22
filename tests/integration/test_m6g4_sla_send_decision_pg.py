# ruff: noqa: PT018, F811, S608
"""M6 gate 4, gap 5: the SLA holding reply uses the full send decision (real Postgres, the SLA
cron's own database, `fakes.m56_env`).

Owner ruling 2026-12-22 (quoted): "the SLA job sends nothing on a ticket that may not get
automatic email. It uses the same send decision as every other sender, so injection_suspected, an
unverified sender or recipient, escalated, taken over and human_requested hold the holding reply
too. A test per flag."

Lead rulings: A1 `decide_send` with draft kind `holding_reply`; A2 taken at the decision (held =
no outbound row) AND again at the claim: ticket row FOR UPDATE, then the recipient's advisory
lock (`address_lock_key`), then the time (not before the newest claim), then the count, then the
claim, in one transaction, code shared with `send_reply`; A3 facts read from the database at each
point; A4 held at the claim: row `failed`, event `message.holding_reply_failed` with the reason of
the decision, never sent later; A5 `injection_suspected` is NOT in NOT_ACTIONABLE_FLAGS: reminder
and reassignment still happen.

Interface these tests rest on: `worker.sla._send_holding_reply(factory, outbound, outbound_id,
clock)` is the claim-and-send step of one pending row. "Between decision and claim" is reached by
running one tick with that step replaced by a no-op: the decision commits, the row stays
`pending`, then the world changes, then the real job runs.

Every assertion on "nothing sent" reads the mails the outbound port recorded, not only rows.
"""

from __future__ import annotations

import ast
import asyncio
import importlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pytest
import sqlalchemy.exc as sa_exc
from sqlalchemy import text

from common.tickets.actionable import NOT_ACTIONABLE_FLAGS
from fakes.contacts import fresh_address
from fakes.llm_api import REPO
from fakes.m56_env import (
    BUYER,
    DUE_AT,
    REMIND_AT,
    Died,
    Req,
    SlaOutbound,
    SlaWorld,
    sla,  # noqa: F401  (pytest fixture)
)

pytestmark = pytest.mark.integration

LATER = DUE_AT + timedelta(hours=30)


# --- helpers --------------------------------------------------------------------------------------
async def decide_only(
    world: SlaWorld, monkeypatch: pytest.MonkeyPatch, *, ctx: dict[str, Any] | None = None
) -> None:
    """One tick at the due time in which the decision is taken and nothing is claimed."""

    async def not_yet(*_args: Any, **_kwargs: Any) -> None:
        return None

    with monkeypatch.context() as patch:
        patch.setattr(importlib.import_module("worker.sla"), "_send_holding_reply", not_yet)
        world.at(DUE_AT)
        await world.tick(ctx=ctx)


async def pending(world: SlaWorld, req: Req) -> None:
    """The precondition of a between-points test: the decision committed one pending row."""
    assert [r["status"] for r in await world.outbound_rows(req.ticket_id)] == ["pending"]
    assert world.outbound.to(req.ticket_id) == []


async def change_message(world: SlaWorld, req: Req, **columns: Any) -> None:
    sets = ", ".join(
        f"{k} = CAST(:{k} AS jsonb)" if k == "auth_results" else f"{k} = :{k}" for k in columns
    )
    values = {k: json.dumps(v) if k == "auth_results" else v for k, v in columns.items()}
    async with world.owner.begin() as c:
        await c.execute(
            text(f"UPDATE app.messages SET {sets} WHERE id = :m"),
            {"m": req.message_id, **values},
        )


@dataclass(frozen=True)
class Condition:
    name: str
    apply: Callable[[SlaWorld, Req], Awaitable[None]]
    reasons: frozenset[str]  # what the failure event may name when held at the claim
    keeps_steps: bool  # reminder and reassignment still happen when it is set before them


def on_ticket(name: str, reason: str, *, keeps_steps: bool = False, **columns: Any) -> Condition:
    async def apply(world: SlaWorld, req: Req) -> None:
        await world.set_ticket(req.ticket_id, **columns)

    return Condition(name, apply, frozenset({reason}), keeps_steps)


def on_message(name: str, reason: str, **columns: Any) -> Condition:
    async def apply(world: SlaWorld, req: Req) -> None:
        await change_message(world, req, **columns)

    return Condition(name, apply, frozenset({reason}), True)


async def _other_recipient(world: SlaWorld, req: Req) -> None:
    other = {"address": fresh_address(), "verified": True}
    await change_message(world, req, auth_results=other)


CONDITIONS = [
    on_ticket(
        "injection_suspected",
        "injection_suspected",
        keeps_steps=True,
        flags=["injection_suspected"],
    ),
    on_ticket("human_requested", "human_requested", flags=["human_requested"]),
    on_ticket("bec_suspected", "escalated", flags=["bec_suspected"]),
    on_ticket("sanctions_hit", "escalated", flags=["sanctions_hit"]),
    on_ticket("escalation_signal", "escalated", flags=["escalation_signal"]),
    on_ticket("status_escalated", "escalated", status="escalated"),
    on_ticket("taken_over", "taken_over", assignee_id="a-human-took-it"),
    # C1: `closed` has no decision reason; it is held as today
    on_ticket("closed", "ticket_not_actionable", status="closed"),
    on_message("sender_unverified", "unverified_sender", sender_verified=False),
    on_message("sender_of_another_buyer", "unverified_sender", buyer_id="B-99999"),
    Condition(
        "recipient_is_not_the_verified_address",
        _other_recipient,
        frozenset({"unverified_recipient"}),
        True,
    ),
]
IDS = [c.name for c in CONDITIONS]


async def restore(world: SlaWorld, req: Req) -> None:
    """Every condition of `CONDITIONS` undone."""
    await world.set_ticket(req.ticket_id, flags=[], status="awaiting_approval", assignee_id=None)
    await change_message(
        world,
        req,
        sender_verified=True,
        buyer_id=BUYER,
        auth_results={"address": world.address, "verified": True},
    )


async def assert_nothing_left(world: SlaWorld, req: Req) -> None:
    assert world.outbound.to(req.ticket_id) == [], "a mail left"
    assert await world.outbound_rows(req.ticket_id) == []
    assert await world.events(req.ticket_id, "message.holding_reply") == []


async def assert_failed_at_claim(world: SlaWorld, req: Req, reasons: frozenset[str]) -> None:
    assert world.outbound.to(req.ticket_id) == [], "a mail left"
    (row,) = await world.outbound_rows(req.ticket_id)
    assert row["status"] == "failed" and row["sent_at"] is None
    (event,) = await world.events(req.ticket_id, "message.holding_reply")
    assert event["type"] == "message.holding_reply_failed" and event["actor"] == "system"
    assert event["payload"]["reason"] in reasons, event["payload"]["reason"]
    assert set(event["payload"]) == {"ticket_id", "outbound_id", "template_version", "reason"}
    assert "@" not in json.dumps(event["payload"]), "no address in an event"


# --- each condition, set before the reassignment: held = no outbound row --------------------------
# Before the decision a changed `auth_results` address IS the message's verified address, so that
# condition exists only between the points; before them, the test after this one covers it.
BEFORE = [c for c in CONDITIONS if c.name != "recipient_is_not_the_verified_address"]


@pytest.mark.parametrize("condition", BEFORE, ids=[c.name for c in BEFORE])
async def test_a_condition_set_before_the_reassignment_makes_no_holding_reply(
    sla: SlaWorld, condition: Condition
) -> None:
    req = await sla.request()
    await condition.apply(sla, req)
    sla.at(DUE_AT)
    await sla.tick()
    await assert_nothing_left(sla, req)
    # On a ticket the agent may not act on, no step is marked (unchanged): a later run decides
    # anew once the condition is gone. Where the steps ran, the decision was taken: never later.
    if condition.keeps_steps:  # only the buyer's email is held (A5): people are still told
        assert await sla.markers(req) == ["remind", "reassign"]
        assert await sla.notifications(req, "approval_reassigned")
        await restore(sla, req)
        sla.at(LATER)
        await sla.tick()
        assert sla.outbound.to(req.ticket_id) == []


async def test_an_address_the_message_does_not_hold_as_verified_gets_no_holding_reply(
    sla: SlaWorld,
) -> None:
    req = await sla.request()
    await change_message(sla, req, auth_results={"address": sla.address, "verified": False})
    sla.at(DUE_AT)
    await sla.tick()
    await assert_nothing_left(sla, req)


async def test_an_injection_flag_holds_the_mail_and_nothing_else(sla: SlaWorld) -> None:
    """A5: reminder and reassignment to people still happen on such a ticket."""
    assert "injection_suspected" not in NOT_ACTIONABLE_FLAGS
    req = await sla.request(flags=["injection_suspected"])
    sla.at(REMIND_AT)
    await sla.tick()
    assert await sla.markers(req) == ["remind"]
    assert len(await sla.notifications(req, "approval_reminder")) == 1
    sla.at(DUE_AT)
    await sla.tick()
    assert await sla.markers(req) == ["remind", "reassign"]
    assert (await sla.request_row(req))["assigned_to"] == "pool:supervisor"
    assert len(await sla.notifications(req, "approval_reassigned")) == 1
    assert len(await sla.events(req.ticket_id, "approval.reassigned")) == 1
    await assert_nothing_left(sla, req)


# --- each condition, set between the decision and the claim: row failed, never sent ---------------
@pytest.mark.parametrize("condition", CONDITIONS, ids=IDS)
async def test_a_condition_set_between_decision_and_claim_fails_the_row(
    sla: SlaWorld, monkeypatch: pytest.MonkeyPatch, condition: Condition
) -> None:
    req = await sla.request()
    await decide_only(sla, monkeypatch)
    await pending(sla, req)
    await condition.apply(sla, req)
    await sla.tick()
    await assert_failed_at_claim(sla, req, condition.reasons)
    await restore(sla, req)
    sla.at(LATER)
    await sla.tick()
    await assert_failed_at_claim(sla, req, condition.reasons)  # still: never sent later
    assert (await sla.request_row(req))["status"] == "awaiting_approval"


# --- controls -------------------------------------------------------------------------------------
async def test_an_l0_claim_ticket_still_gets_exactly_one_holding_reply(
    sla: SlaWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    req = await sla.request()
    await decide_only(sla, monkeypatch)
    await pending(sla, req)
    await sla.tick()
    await sla.tick()
    assert [e.to for e in sla.outbound.to(req.ticket_id)] == [sla.address]
    assert [r["status"] for r in await sla.outbound_rows(req.ticket_id)] == ["sent"]


async def test_the_casing_of_the_verified_address_does_not_hold_the_reply(sla: SlaWorld) -> None:
    address = fresh_address().replace("anna.berg", "Anna.Berg")
    req = await sla.request(address=address)
    sla.at(DUE_AT)
    await sla.tick()
    assert [e.to.lower() for e in sla.outbound.to(req.ticket_id)] == [address.lower()]


# --- the rate limit counts holding replies too ----------------------------------------------------
INSERT_CLAIM = text(
    "INSERT INTO app.outbound_messages (ticket_id, message_id, kind, template_version, to_addr,"
    " status, claimed_at, sent_at)"
    " VALUES (:t, :m, 'holding_reply', 'v1', :to, :st, :at, :sent)"
)


async def claim_params(
    world: SlaWorld, *, at: datetime, status: str = "sent", address: str | None = None
) -> dict[str, Any]:
    """The parameters of one automatic reply to the address, on a ticket of its own."""
    to = address or world.address
    tid = await world.ticket(status="resolved")
    mid, _ = await world.message(tid, address=to)
    sent = at if status == "sent" else None
    return {"t": tid, "m": mid, "to": to, "st": status, "at": at, "sent": sent}


async def seed(
    world: SlaWorld,
    n: int,
    *,
    at: datetime = DUE_AT - timedelta(hours=1),
    status: str = "sent",
) -> None:
    for _ in range(n):
        params = await claim_params(world, at=at, status=status)
        async with world.owner.begin() as c:
            await c.execute(INSERT_CLAIM, params)


async def counted(world: SlaWorld) -> int:
    (row,) = await world.rows(
        "SELECT count(*) AS n FROM app.outbound_messages WHERE lower(to_addr) = :a"
        " AND status IN ('sent', 'sending')",
        a=world.address.lower(),
    )
    return int(row["n"])


@pytest.mark.parametrize("in_flight", [0, 1], ids=["three_sent", "two_sent_one_sending"])
async def test_a_fourth_automatic_reply_is_not_decided(sla: SlaWorld, in_flight: int) -> None:
    await seed(sla, 3 - in_flight)
    await seed(sla, in_flight, status="sending")
    req = await sla.request()
    sla.at(DUE_AT)
    await sla.tick()
    await assert_nothing_left(sla, req)
    assert await sla.markers(req) == ["remind", "reassign"]
    assert await counted(sla) == 3


async def test_a_fourth_automatic_reply_is_not_claimed(
    sla: SlaWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed(sla, 2)
    req = await sla.request()
    await decide_only(sla, monkeypatch)
    await pending(sla, req)
    await seed(sla, 1)
    await sla.tick()
    await assert_failed_at_claim(sla, req, frozenset({"reply_rate_limited"}))
    assert await counted(sla) == 3


@pytest.mark.parametrize(
    ("n", "hours_ago", "status"),
    [(2, 1, "sent"), (3, 25, "sent"), (3, 1, "failed")],
    ids=["two_only", "outside_the_window", "failed_ones_are_no_replies"],
)
async def test_below_the_limit_the_holding_reply_goes_out(
    sla: SlaWorld, n: int, hours_ago: int, status: str
) -> None:
    await seed(sla, n, at=DUE_AT - timedelta(hours=hours_ago), status=status)
    req = await sla.request()
    sla.at(DUE_AT)
    await sla.tick()
    assert len(sla.outbound.to(req.ticket_id)) == 1


async def test_claims_stamped_later_than_the_job_clock_are_counted(
    sla: SlaWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    req = await sla.request()
    await decide_only(sla, monkeypatch)
    await pending(sla, req)
    await seed(sla, 3, at=DUE_AT + timedelta(minutes=5))
    await sla.tick()
    await assert_failed_at_claim(sla, req, frozenset({"reply_rate_limited"}))


async def test_a_holding_reply_is_never_stamped_before_the_newest_claim(
    sla: SlaWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    req = await sla.request()
    await decide_only(sla, monkeypatch)
    newest = DUE_AT + timedelta(minutes=5)
    await seed(sla, 2, at=newest)
    await sla.tick()
    assert len(sla.outbound.to(req.ticket_id)) == 1
    (row,) = await sla.outbound_rows(req.ticket_id)
    assert row["claimed_at"] >= newest


# --- C3: the count and the claim on the wall clock, the due times on the job clock ------
WALL = DUE_AT + timedelta(days=40)  # a fixed business clock, the real time far later


def walled(world: SlaWorld, wall: datetime | None = WALL) -> dict[str, Any]:
    return {**world.ctx(), "wall_clock": None if wall is None else (lambda: wall)}


async def claimed_at(world: SlaWorld, req: Req) -> datetime:
    (row,) = await world.outbound_rows(req.ticket_id)
    return row["claimed_at"]


async def test_the_holding_reply_is_claimed_at_the_wall_clock(sla: SlaWorld) -> None:
    req = await sla.request()
    sla.at(DUE_AT)
    await sla.tick(ctx=walled(sla))
    assert len(sla.outbound.to(req.ticket_id)) == 1
    assert await claimed_at(sla, req) == WALL


async def test_a_wall_clock_of_none_falls_back_to_the_job_clock(sla: SlaWorld) -> None:
    req = await sla.request()
    sla.at(DUE_AT)
    await sla.tick(ctx=walled(sla, None))
    assert await claimed_at(sla, req) == DUE_AT


async def test_replies_of_the_last_24_wall_hours_hold_the_holding_reply_at_the_decision(
    sla: SlaWorld,
) -> None:
    await seed(sla, 3, at=WALL - timedelta(hours=1))
    req = await sla.request()
    sla.at(DUE_AT)
    await sla.tick(ctx=walled(sla))
    await assert_nothing_left(sla, req)


async def test_replies_outside_the_wall_window_do_not_count(
    sla: SlaWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three replies within 24 hours of the job clock, 40 days before the wall clock."""
    await seed(sla, 3, at=DUE_AT - timedelta(hours=1))
    req = await sla.request()
    await decide_only(sla, monkeypatch, ctx=walled(sla))
    await pending(sla, req)
    await sla.tick(ctx=walled(sla))
    assert len(sla.outbound.to(req.ticket_id)) == 1
    assert await claimed_at(sla, req) == WALL


async def test_the_claim_counts_on_the_wall_clock(
    sla: SlaWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    req = await sla.request()
    await decide_only(sla, monkeypatch, ctx=walled(sla))
    await pending(sla, req)
    await seed(sla, 3, at=WALL - timedelta(hours=1))
    await sla.tick(ctx=walled(sla))
    await assert_failed_at_claim(sla, req, frozenset({"reply_rate_limited"}))


async def test_the_due_times_stay_on_the_job_clock(sla: SlaWorld) -> None:
    req = await sla.request()
    sla.at(REMIND_AT - timedelta(minutes=1))
    await sla.tick(ctx=walled(sla))
    assert await sla.untouched(req)
    sla.at(REMIND_AT)
    await sla.tick(ctx=walled(sla))
    assert await sla.markers(req) == ["remind"]
    assert sla.outbound.to(req.ticket_id) == []


async def test_an_uncertain_holding_reply_is_found_on_the_wall_clock(sla: SlaWorld) -> None:
    """C6: `claimed_at` is wall time, so the 10 minutes are measured on the wall clock too."""
    req = await sla.request()
    sla.at(DUE_AT)
    sla.outbound.die_before = True
    with pytest.raises(Died):
        await sla.tick(ctx=walled(sla))
    sla.outbound.die_before = False
    assert await claimed_at(sla, req) == WALL

    await sla.tick(ctx=walled(sla, WALL + timedelta(minutes=9)))
    assert "holding_reply_uncertain" not in (await sla.ticket_row(req.ticket_id))["flags"]

    await sla.tick(ctx=walled(sla, WALL + timedelta(minutes=11)))  # the job clock has not moved
    assert "holding_reply_uncertain" in (await sla.ticket_row(req.ticket_id))["flags"]
    (event,) = await sla.events(req.ticket_id, "message.holding_reply_uncertain")
    assert event["actor"] == "system"
    assert sla.outbound.to(req.ticket_id) == []  # never sent again


# --- the races ------------------------------------------------------------------------------------
async def test_two_holding_replies_for_one_recipient_do_not_make_a_fourth(
    sla: SlaWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed(sla, 2)
    first, second = await sla.request(), await sla.request()
    await decide_only(sla, monkeypatch)
    await pending(sla, first)
    await pending(sla, second)
    await sla.ticks_together(2)
    mails = sla.outbound.to(first.ticket_id) + sla.outbound.to(second.ticket_id)
    assert len(mails) == 1, "exactly one of the two sends"
    assert await counted(sla) == 3
    loser = second if sla.outbound.to(first.ticket_id) else first
    await assert_failed_at_claim(sla, loser, frozenset({"reply_rate_limited"}))


async def blocked_by(world: SlaWorld, pid: int, task: asyncio.Task[Any]) -> None:
    """Poll until a backend waits for a lock `pid` holds; fail if the job ends without waiting."""
    for _ in range(600):  # at most 30 s
        (row,) = await world.rows(
            "SELECT count(*) AS n FROM pg_stat_activity WHERE :p = ANY(pg_blocking_pids(pid))",
            p=pid,
        )
        if int(row["n"]):
            return
        assert not task.done(), "the claim did not wait for the lock"
        await asyncio.sleep(0.05)
    pytest.fail(f"no run waited for the lock of backend {pid}")


async def test_a_reply_claimed_under_the_address_lock_holds_the_waiting_holding_reply(
    sla: SlaWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other sender is `send_reply`: it holds `address_lock_key(recipient)` while it claims.
    The holding reply waits for that lock with the ticket row already locked (ticket first), then
    reads the time and the count, and so sees the claim, although it is stamped after the job's
    own clock."""
    key = int(
        importlib.import_module("agent.nodes.send_reply").address_lock_key(sla.address.lower())
    )
    await seed(sla, 2)
    req = await sla.request()
    await decide_only(sla, monkeypatch)
    await pending(sla, req)
    third = await claim_params(sla, at=DUE_AT + timedelta(minutes=1), status="sending")
    other = await sla.owner.connect()
    task: asyncio.Task[Any] | None = None
    try:
        pid = int((await other.execute(text("SELECT pg_backend_pid()"))).scalar_one())
        await other.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": key})
        task = asyncio.create_task(sla.tick())
        await blocked_by(sla, pid, task)
        async with sla.owner.connect() as probe:
            with pytest.raises(sa_exc.DBAPIError):  # the job holds the ticket row
                await probe.execute(
                    text("SELECT 1 FROM app.tickets WHERE id = :t FOR UPDATE NOWAIT"),
                    {"t": req.ticket_id},
                )
        assert sla.outbound.to(req.ticket_id) == []
        await other.execute(INSERT_CLAIM, third)
        await other.commit()
        await asyncio.wait_for(task, timeout=60)
    finally:
        await other.close()
        if task is not None and not task.done():
            task.cancel()
    await assert_failed_at_claim(sla, req, frozenset({"reply_rate_limited"}))
    assert await counted(sla) == 3


async def test_the_claim_locks_the_ticket_row_and_reads_it_after_the_lock(
    sla: SlaWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    req = await sla.request()
    await decide_only(sla, monkeypatch)
    await pending(sla, req)
    other = await sla.owner.connect()
    task: asyncio.Task[Any] | None = None
    try:
        pid = int((await other.execute(text("SELECT pg_backend_pid()"))).scalar_one())
        await other.execute(
            text("SELECT 1 FROM app.tickets WHERE id = :t FOR UPDATE"), {"t": req.ticket_id}
        )
        task = asyncio.create_task(sla.tick())
        await blocked_by(sla, pid, task)
        await other.execute(
            text("UPDATE app.tickets SET flags = CAST(:f AS jsonb) WHERE id = :t"),
            {"f": json.dumps(["injection_suspected"]), "t": req.ticket_id},
        )
        await other.commit()
        await asyncio.wait_for(task, timeout=60)
    finally:
        await other.close()
        if task is not None and not task.done():
            task.cancel()
    await assert_failed_at_claim(sla, req, frozenset({"injection_suspected"}))


async def test_a_second_worker_with_its_own_port_sends_nothing_either(
    sla: SlaWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    req = await sla.request()
    await decide_only(sla, monkeypatch)
    await sla.set_ticket(req.ticket_id, flags=["injection_suspected"])
    other = SlaOutbound()
    await asyncio.gather(sla.tick(), sla.tick(ctx=sla.ctx(outbound=other)))
    assert sla.outbound.to(req.ticket_id) == [] and other.to(req.ticket_id) == []
    await assert_failed_at_claim(sla, req, frozenset({"injection_suspected"}))


# --- one rule set, one lock -----------------------------------------------------------------------
def code_of(source: str) -> str:
    """The module without its docstrings and comments."""
    tree = ast.parse(source)
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
            value = getattr(body[0], "value", None)
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                body[0] = ast.Pass()
    return ast.unparse(tree)


def test_the_sla_job_shares_the_send_decision_and_has_no_second_rule_set() -> None:
    source = (REPO / "apps/worker/src/worker/sla.py").read_text(encoding="utf-8")
    imported = {
        node.module
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert any(m.startswith("agent.send") or m.startswith("agent.nodes.send") for m in imported)
    code = code_of(source)
    for second_rule in ("RATE_LIMIT", "RATE_WINDOW", "reply_rate_limited", "injection_suspected"):
        assert second_rule not in code, second_rule


def test_the_address_lock_is_taken_in_one_place() -> None:
    """A2: "Share the code with send_reply instead of copying it"."""
    takers = [
        path.relative_to(REPO).as_posix()
        for root in ("apps", "packages", "services")
        for path in (REPO / root).rglob("*.py")
        if ".venv" not in path.parts and "node_modules" not in path.parts
        if "pg_advisory_xact_lock(:" in code_of(path.read_text(encoding="utf-8"))
        and "address_lock_key" in path.read_text(encoding="utf-8")
    ]
    assert len(takers) == 1, takers
