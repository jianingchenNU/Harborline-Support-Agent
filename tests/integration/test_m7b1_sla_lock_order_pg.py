# ruff: noqa: PT018, F811, S608
"""M7.B1: the lock order between the approval SLA step and the approver's decision or takeover
(real Postgres, the SLA cron's own database, `fakes.m56_env`; the API as `app_api` on the same
database).

Owner ruling 2026-12-22 (quoted): "The lock order between the SLA step and the approver's
decision or takeover is fixed test first as the first Tier 1 task of the M7 backend track, before
the console uses those clicks. Until then the SLA cron stays off."

m5b-plan §3.3: the ticket row is locked first, then the request row. The SLA step keeps that
order and judges status, due steps, flags and assignee on what it reads under both locks.

Nothing here depends on timing: another session holds a lock, and the test goes on only when
`pg_blocking_pids` shows that the party under test waits for that known backend.

- "the step waits for the ticket": the request row can still be locked by a third session;
- "the step waits for the request": it already holds the ticket row;
- forced overlap with the real API: the first party is stopped inside its transaction (the step
  by a table lock on `notifications`, the API by a row lock on the approver's `app.users` row,
  which its insert of the decision or takeover needs), then the second party arrives and waits for
  the first, then the gate opens.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from common.db import create_engine
from fakes import m54a_pg as pg
from fakes import migration_db as mdb
from fakes.m54b_env import BUYER, Env, SigningKeys, Spec, User, claim_facts, eur
from fakes.m54b_fixtures import signing_keys  # noqa: F401  (pytest fixture)
from fakes.m56_env import (
    CAL,
    DUE_AT,
    REMIND_AT,
    REQUESTED_AT,
    Req,
    SlaWorld,
    sla,  # noqa: F401  (pytest fixture)
)

pytestmark = pytest.mark.integration

LOCK_TICKET = "SELECT 1 FROM app.tickets WHERE id = :i FOR UPDATE"
LOCK_REQUEST = "SELECT 1 FROM app.approval_requests WHERE id = :i FOR UPDATE"
# conflicts with any row lock that keeps a second writer of the ticket out
PROBE_TICKET = "SELECT 1 FROM app.tickets WHERE id = :i FOR NO KEY UPDATE NOWAIT"
PROBE_REQUEST = "SELECT 1 FROM app.approval_requests WHERE id = :i FOR UPDATE NOWAIT"
WAIT_S = 60.0

STEPS = {"remind": REMIND_AT, "reassign": DUE_AT}


# --- locks held by another session ------------------------------------------------------------
@contextlib.asynccontextmanager
async def holding(world: SlaWorld, sql: str, **params: Any) -> AsyncIterator[AsyncConnection]:
    """A session that ran `sql` and keeps its transaction (and locks) until it commits or the
    block ends (rollback)."""
    async with world.owner.connect() as other:
        await other.execute(text(sql), params)
        yield other


async def pid_of(conn: AsyncConnection) -> int:
    return int((await conn.execute(text("SELECT pg_backend_pid()"))).scalar_one())


async def waiter_on(world: SlaWorld, pid: int, task: asyncio.Task[Any]) -> int:
    """The backend that waits for a lock of backend `pid`; fail if `task` ends without waiting."""
    for _ in range(600):  # at most 30 s
        rows = await world.rows(
            "SELECT pid FROM pg_stat_activity WHERE :p = ANY(pg_blocking_pids(pid))", p=pid
        )
        if rows:
            return int(rows[0]["pid"])
        if task.done():
            pytest.fail(f"it ended without waiting for backend {pid}: {task.result()!r}")
        await asyncio.sleep(0.05)
    pytest.fail(f"nothing waited for a lock of backend {pid}")


async def lockable(world: SlaWorld, probe: str, row_id: uuid.UUID) -> bool:
    """Whether a third session gets the row lock at once."""
    async with world.owner.connect() as third:
        try:
            await third.execute(text(probe), {"i": row_id})
        except DBAPIError as err:
            refused = str(err.orig)
        else:
            return True
    assert "could not obtain lock" in refused, refused
    return False


@contextlib.asynccontextmanager
async def running(*coros: Any) -> AsyncIterator[list[asyncio.Task[Any]]]:
    """The coroutines as tasks; whatever is still running when the block ends is cancelled."""
    tasks = [asyncio.create_task(c) for c in coros]
    try:
        yield tasks
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


# --- what a step leaves behind ----------------------------------------------------------------
async def traces(world: SlaWorld, req: Req) -> dict[str, Any]:
    sla_events = [
        e["type"]
        for e in await world.events(req.ticket_id)
        if e["type"].startswith(("approval.reminder", "approval.reassigned", "message.holding"))
    ]
    return {
        "markers": await world.markers(req),
        "notified": [(n["kind"], n["recipient"]) for n in await world.notifications(req)],
        "events": sla_events,
        "outbound": [r["status"] for r in await world.outbound_rows(req.ticket_id)],
        "mails": len(world.outbound.to(req.ticket_id)),
        "assigned_to": (await world.request_row(req))["assigned_to"],
    }


async def before_step(world: SlaWorld, step: str) -> Req:
    """A request whose next due step at `STEPS[step]` is `step` alone."""
    req = await world.request(assigned_to=f"user:{uuid.uuid4()}")
    if step == "reassign":
        world.at(REMIND_AT)
        await world.tick()
        assert await world.markers(req) == ["remind"]
    world.at(STEPS[step])
    return req


# --- the order itself --------------------------------------------------------------------------
@pytest.mark.parametrize("step", list(STEPS))
async def test_a_step_that_waits_for_the_ticket_does_not_hold_the_request(
    sla: SlaWorld, step: str
) -> None:
    req = await before_step(sla, step)
    before = await traces(sla, req)
    async with holding(sla, LOCK_TICKET, i=req.ticket_id) as other, running(sla.tick()) as tasks:
        await waiter_on(sla, await pid_of(other), tasks[0])
        assert await lockable(sla, PROBE_REQUEST, req.id), (
            "wrong lock order: the step holds the request row while it waits for the ticket"
        )
        assert await traces(sla, req) == before
        await other.commit()
        counts = await asyncio.wait_for(tasks[0], WAIT_S)
    assert counts["errors"] == 0
    assert (await sla.markers(req))[-1] == step  # nothing changed meanwhile: the step is done


@pytest.mark.parametrize("step", list(STEPS))
async def test_a_step_that_waits_for_the_request_already_holds_the_ticket(
    sla: SlaWorld, step: str
) -> None:
    req = await before_step(sla, step)
    async with holding(sla, LOCK_REQUEST, i=req.id) as other, running(sla.tick()) as tasks:
        await waiter_on(sla, await pid_of(other), tasks[0])
        assert not await lockable(sla, PROBE_TICKET, req.ticket_id), (
            "wrong lock order: the step waits for the request without holding the ticket"
        )
        await other.commit()
        counts = await asyncio.wait_for(tasks[0], WAIT_S)
    assert counts["errors"] == 0
    assert (await sla.markers(req))[-1] == step


# --- everything is judged as read under the locks ----------------------------------------------
CHANGES: dict[str, dict[str, Any]] = {
    "escalated": {"status": "escalated"},
    "flagged": {"flags": ["sanctions_hit"]},
    "taken_over": {"assignee_id": "a-human-took-it"},
    "closed": {"status": "closed"},
}


async def change_ticket(conn: AsyncConnection, ticket_id: uuid.UUID, **columns: Any) -> None:
    if "flags" in columns:
        await conn.execute(
            text("UPDATE app.tickets SET flags = CAST(:f AS jsonb) WHERE id = :i"),
            {"f": '["' + columns.pop("flags")[0] + '"]', "i": ticket_id},
        )
    for name, value in columns.items():
        await conn.execute(
            text(f"UPDATE app.tickets SET {name} = :v WHERE id = :i"),
            {"v": value, "i": ticket_id},
        )


@pytest.mark.parametrize("change", list(CHANGES))
@pytest.mark.parametrize("step", list(STEPS))
async def test_a_ticket_changed_while_the_step_waits_gets_no_step(
    sla: SlaWorld, step: str, change: str
) -> None:
    req = await before_step(sla, step)
    before = await traces(sla, req)
    async with holding(sla, LOCK_TICKET, i=req.ticket_id) as other, running(sla.tick()) as tasks:
        await waiter_on(sla, await pid_of(other), tasks[0])
        await change_ticket(other, req.ticket_id, **dict(CHANGES[change]))
        await other.commit()
        counts = await asyncio.wait_for(tasks[0], WAIT_S)
    assert counts["errors"] == 0
    assert await traces(sla, req) == before


async def test_an_injection_flag_set_while_the_step_waits_holds_only_the_mail(
    sla: SlaWorld,
) -> None:
    req = await before_step(sla, "reassign")
    async with holding(sla, LOCK_TICKET, i=req.ticket_id) as other, running(sla.tick()) as tasks:
        await waiter_on(sla, await pid_of(other), tasks[0])
        await change_ticket(other, req.ticket_id, flags=["injection_suspected"])
        await other.commit()
        counts = await asyncio.wait_for(tasks[0], WAIT_S)
    assert counts["errors"] == 0
    got = await traces(sla, req)
    assert got["markers"] == ["remind", "reassign"] and got["assigned_to"] == "pool:supervisor"
    assert got["outbound"] == [] and got["mails"] == 0


@pytest.mark.parametrize("step", list(STEPS))
async def test_a_request_decided_while_the_step_waits_for_its_row_gets_no_step(
    sla: SlaWorld, step: str
) -> None:
    req = await before_step(sla, step)
    before = await traces(sla, req)
    async with holding(sla, LOCK_REQUEST, i=req.id) as other, running(sla.tick()) as tasks:
        await waiter_on(sla, await pid_of(other), tasks[0])
        await other.execute(
            text(
                "UPDATE app.approval_requests SET status = 'rejected', decided_at = now()"
                " WHERE id = :i"
            ),
            {"i": req.id},
        )
        await other.commit()
        counts = await asyncio.wait_for(tasks[0], WAIT_S)
    assert counts["errors"] == 0
    assert await traces(sla, req) == before


async def test_the_reminder_goes_to_the_assignee_read_under_the_request_lock(
    sla: SlaWorld,
) -> None:
    req = await before_step(sla, "remind")
    new = f"user:{uuid.uuid4()}"
    async with holding(sla, LOCK_REQUEST, i=req.id) as other, running(sla.tick()) as tasks:
        await waiter_on(sla, await pid_of(other), tasks[0])
        await other.execute(
            text("UPDATE app.approval_requests SET assigned_to = :a WHERE id = :i"),
            {"a": new, "i": req.id},
        )
        await other.commit()
        counts = await asyncio.wait_for(tasks[0], WAIT_S)
    assert counts["errors"] == 0
    assert (await traces(sla, req))["notified"] == [("approval_reminder", new)]


# --- the real decision and takeover against a reminder and a reassignment -----------------------
@pytest.fixture
async def api(
    sla: SlaWorld, signing_keys: SigningKeys, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Env]:
    """The approval API as `app_api` on the database of the SLA world."""
    url = make_url(pg.api_dsn()).set(database=mdb.DATABASE).render_as_string(hide_password=False)
    owner_url = sla.owner.url.render_as_string(hide_password=False)
    with monkeypatch.context() as patch:
        patch.setattr(pg, "api_engine", lambda: create_engine(url))
        patch.setattr(pg, "owner_engine", lambda: create_engine(owner_url))
        env = Env(signing_keys)
    try:
        yield env
    finally:
        # no later test of this database finds these messages unprocessed (sweeper)
        for req in sla.requests:
            await env.owner_sql(
                "UPDATE app.messages SET processed_at = now() WHERE id = :m", m=req.message_id
            )
        await env.close()


async def decidable(world: SlaWorld, env: Env, approvers: Sequence[str] = ("supervisor",)) -> Req:
    """A request the API can decide (a real money action), on the SLA world's clock."""
    spec = Spec.money(claim_facts(eur("1150.00")), approvers=list(approvers))
    tid = await world.ticket()
    mid, rfc = await world.message(tid)
    params = pg.request_params(
        tid,
        mid,
        buyer_id=BUYER,
        actions=json.dumps(spec.actions),
        verdicts=json.dumps(spec.verdicts),
        policy_facts=json.dumps(spec.facts),
        approvers_required=spec.approvers,
        tier=spec.tier,
        sla_business_hours=4,
        requested_at=REQUESTED_AT,
        remind_at=CAL.add_business_hours(REQUESTED_AT, timedelta(hours=2)),
        due_at=CAL.add_business_hours(REQUESTED_AT, timedelta(hours=4)),
        assigned_to=f"pool:{approvers[0]}",
    )
    async with world.owner.begin() as c:
        await c.execute(text(pg.INSERT_REQUEST), params)
    req = Req(params["id"], tid, mid, rfc, f"pool:{approvers[0]}")
    world.requests.append(req)
    return req


ACTIONS = {"approve": "approved", "reject": "rejected", "takeover": "taken_over"}


async def act(env: Env, who: User, req: Req, action: str) -> httpx.Response:
    if action == "takeover":
        return await env.takeover(who, req.ticket_id)
    return await env.decide(who, req.id, action)


async def ready(world: SlaWorld, env: Env, step: str, approvers: Sequence[str]) -> Req:
    req = await decidable(world, env, approvers)
    if step == "reassign":
        world.at(REMIND_AT)
        await world.tick()
        assert await world.markers(req) == ["remind"]
    world.at(STEPS[step])
    return req


@pytest.mark.parametrize("action", list(ACTIONS))
@pytest.mark.parametrize("step", list(STEPS))
async def test_the_approver_arriving_during_a_step_waits_and_both_succeed(
    sla: SlaWorld, api: Env, step: str, action: str
) -> None:
    """Serial outcome "the step, then the approver"."""
    sam = await api.user(["supervisor"])
    req = await ready(sla, api, step, ["supervisor"])
    async with (
        holding(sla, "LOCK TABLE app.notifications IN EXCLUSIVE MODE") as gate,
        running(sla.tick()) as tick,
    ):
        step_pid = await waiter_on(sla, await pid_of(gate), tick[0])
        async with running(act(api, sam, req, action)) as click:
            await waiter_on(sla, step_pid, click[0])
            await gate.commit()
            response, counts = await asyncio.wait_for(asyncio.gather(click[0], tick[0]), WAIT_S)
    assert response.status_code == 200, f"the approver's click failed: {response.text}"
    assert counts["errors"] == 0, "the SLA step was rolled back"
    assert (await api.row(req.id))["status"] == ACTIONS[action]
    got = await traces(sla, req)
    if step == "remind":
        assert got["markers"] == ["remind"]
        assert got["notified"] == [("approval_reminder", "pool:supervisor")]
        assert got["events"] == ["approval.reminder_sent"]
        assert got["outbound"] == [] and got["mails"] == 0
    else:
        assert got["markers"] == ["remind", "reassign"]
        assert ("approval_reassigned", "pool:supervisor") in got["notified"]
        assert got["events"].count("approval.reassigned") == 1
        # decided before the click; claimed before or after it: after a takeover it is held
        allowed = [(["sent"], 1)] + ([(["failed"], 0)] if action == "takeover" else [])
        assert (got["outbound"], got["mails"]) in allowed
    await sla.tick()
    assert await traces(sla, req) == got


@pytest.mark.parametrize("action", list(ACTIONS))
@pytest.mark.parametrize("step", list(STEPS))
async def test_a_step_arriving_during_the_click_waits_and_does_nothing(
    sla: SlaWorld, api: Env, step: str, action: str
) -> None:
    """Serial outcome "the approver, then the step": no reminder, reassignment or holding reply
    after a takeover or a final decision."""
    sam = await api.user(["supervisor"])
    req = await ready(sla, api, step, ["supervisor"])
    before = await traces(sla, req)
    async with (
        holding(sla, "SELECT 1 FROM app.users WHERE id = :i FOR UPDATE", i=sam.id) as gate,
        running(act(api, sam, req, action)) as click,
    ):
        click_pid = await waiter_on(sla, await pid_of(gate), click[0])
        async with running(sla.tick()) as tick:
            await waiter_on(sla, click_pid, tick[0])
            await gate.commit()
            response, counts = await asyncio.wait_for(asyncio.gather(click[0], tick[0]), WAIT_S)
    assert response.status_code == 200, f"the approver's click failed: {response.text}"
    assert counts["errors"] == 0, "the SLA step was rolled back"
    assert (await api.row(req.id))["status"] == ACTIONS[action]
    assert await traces(sla, req) == before


async def test_a_reassignment_behind_a_first_key_goes_to_the_missing_role_only(
    sla: SlaWorld, api: Env
) -> None:
    """The request stays awaiting: the step acts, on what the decision it waited for wrote."""
    sam = await api.user(["supervisor"])
    req = await ready(sla, api, "reassign", ["finance", "supervisor"])
    async with (
        holding(sla, "SELECT 1 FROM app.users WHERE id = :i FOR UPDATE", i=sam.id) as gate,
        running(act(api, sam, req, "approve")) as click,
    ):
        click_pid = await waiter_on(sla, await pid_of(gate), click[0])
        async with running(sla.tick()) as tick:
            await waiter_on(sla, click_pid, tick[0])
            await gate.commit()
            response, counts = await asyncio.wait_for(asyncio.gather(click[0], tick[0]), WAIT_S)
    assert response.status_code == 200, response.text
    assert response.json()["keys_missing"] == ["finance"]
    assert counts["errors"] == 0
    got = await traces(sla, req)
    assert got["assigned_to"] == "pool:finance"
    assert [r for kind, r in got["notified"] if kind == "approval_reassigned"] == ["pool:finance"]
    assert got["outbound"] == ["sent"] and got["mails"] == 1
