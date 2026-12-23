# ruff: noqa: S608
"""Environment of the M5.6 tests: the approval SLA cron (m5b-plan §7, §11.3 T-SLA-1..3) on
COMMITTED rows of the dev Postgres. The cron runs as the worker role `app_worker` (what the arq
worker connects as); rows are arranged and read as the schema owner `app`. Nothing sleeps: time
is `SlaWorld.now`, handed to the job as `ctx["clock"]`.

Owner decisions these tests rest on (quoted):
- mandate: "no real money path, never unauthenticated" (the cron neither mints nor approves: the
  worker role has no INSERT on approval_decisions and no access to approval_tokens);
- ruling C: "no token in checkpoints or logs";
- D-NOMODEL: "no model call in M5b; templated reply only";
- constitution / FR-ESC-02: "the agent never acts on an escalated case";
- C-3: "after a takeover the agent executes nothing";
- owner autonomy rule: "a below-gate result is recorded, never a stop".

Interfaces these tests FIX for the implementer (m5b-plan §7 leaves them open):
- `worker.main.approval_sla_tick(ctx) -> Any`, ctx keys `session_factory` (worker role),
  `outbound` (an `agent.outbound.OutboundMail`) and `clock` (a callable returning an aware
  datetime); the return value is not inspected; the job raises nothing for one request that
  fails (the others are still handled) but lets a `BaseException` (a dying process) through;
- `WorkerSettings.cron_jobs` has an `arq.cron.cron` job for it: `name="approval_sla"`,
  `minute=set(range(60))`, `run_at_startup=True`, `unique=True`, `max_tries=1`, `timeout=50`;
- the template is the fixed template file `packages/agent/src/agent/templates/holding_reply.md`
  (version header, no amounts, no placeholders), loaded by
  `agent.templates.load_template("holding_reply")` -> object with `.name`, `.version`, `.text`;
  `outbound_messages.template_version` is its version;
  the email's `to` is the verified sender address (`messages.auth_results["address"]`),
  `in_reply_to` the RFC Message-ID of the approval's message, `ticket_id` the ticket;
- `outbound_messages.claimed_at` and `sent_at` come from the injected clock (plan §7.3 says
  `now()`; with injected time the 10-minute rule cannot be tested otherwise);
- event types: `approval.reminder_sent`, `approval.reassigned`, `message.holding_reply_sent`,
  `message.holding_reply_failed`, `message.holding_reply_uncertain` (actor `system`); the ticket
  flag `holding_reply_uncertain` in `tickets.flags`;
- `on_startup` copies the setting `approval_sla_cron_enabled` (env APPROVAL_SLA_CRON_ENABLED,
  default false) into `ctx["approval_sla_enabled"]`; `approval_sla_tick` returns at once, touching
  no table, when that key is False OR MISSING (the gate fails closed, M5b gate fix 5); the test
  contexts set it True explicitly;
- pure helpers `common.approvals.sla.missing_roles`, `reassignment_pools`, `due_steps`.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from common.time import BusinessCalendar
from fakes import m54a_pg as pg
from fakes.contacts import fresh_address
from fakes.outbound import RecordingOutboundMail

BUYER = "B-10421"
SENDER = "anna.berg@nordhavn.example"
SO = "SO-2026-01842"
CAL = BusinessCalendar()  # Asia/Shanghai, 09-18, Mon-Fri
# Wed 2026-12-16 10:00 CST = 02:00 UTC; 4 business hours: remind 12:00 CST, due 14:00 CST
REQUESTED_AT = datetime(2026, 12, 16, 2, 0, tzinfo=UTC)
REMIND_AT = CAL.add_business_hours(REQUESTED_AT, timedelta(hours=2))
DUE_AT = CAL.add_business_hours(REQUESTED_AT, timedelta(hours=4))
AMOUNT_MARK = "98765.43"  # a value the holding reply must never repeat
TEN_MINUTES = timedelta(minutes=10)


class Died(BaseException):
    """The worker process dying at a chosen moment (a BaseException: nothing may swallow it)."""


class SlaOutbound(RecordingOutboundMail):
    """The recording port; `die_before` / `die_after` kill the process around the send."""

    def __init__(self) -> None:
        super().__init__()
        self.die_before = False
        self.die_after = False

    async def send(self, email: Any) -> str:
        if self.die_before:
            raise Died("before the send")
        message_id = await super().send(email)
        if self.die_after:
            raise Died("after the send")
        return message_id

    def to(self, ticket_id: uuid.UUID) -> list[Any]:
        return [e for e in self.sent if e.ticket_id == ticket_id]


@dataclass
class Req:
    id: uuid.UUID
    ticket_id: uuid.UUID
    message_id: uuid.UUID
    rfc_id: str
    assigned_to: str


@dataclass
class SlaWorld:
    owner: AsyncEngine
    worker: AsyncEngine
    outbound: SlaOutbound = field(default_factory=SlaOutbound)
    now: datetime = REQUESTED_AT
    requests: list[Req] = field(default_factory=list[Req])
    # M6.3: this world's own verified address: holding replies go here, never to a shared one
    address: str = field(default_factory=fresh_address)
    # the advisory-lock connection of the migration database this world runs on
    lock: Any = field(default=None, repr=False)

    @classmethod
    def open(cls) -> SlaWorld:
        """The world runs on its OWN database, the migration database of its worker (owner rule
        2026-12-21): the SLA cron and the sweeper act on every due row of the database they run
        on, and the dev database holds rows of other tests and of the demo that no test may
        change. The database is at head, and held under the migration advisory lock."""
        from common.db import create_engine
        from fakes import migration_db as mdb

        db, lock = mdb.acquire()
        try:
            mdb.at_head(db)
        except BaseException:
            lock.close()
            raise
        return cls(create_engine(db.url), create_engine(mdb.worker_url()), lock=lock)

    async def close(self) -> None:
        async with self.owner.begin() as c:
            for r in self.requests:
                await c.execute(
                    text(
                        "UPDATE app.approval_requests SET status = 'rejected', decided_at = now()"
                        " WHERE id = :i AND status = 'awaiting_approval'"
                    ),
                    {"i": r.id},
                )
        await self.owner.dispose()
        await self.worker.dispose()
        if self.lock is not None:
            self.lock.close()

    # --- time and the job ---------------------------------------------------------------------
    def at(self, moment: datetime) -> None:
        self.now = moment

    def advance(self, delta: timedelta) -> None:
        self.now += delta

    def ctx(self, outbound: Any = None) -> dict[str, Any]:
        return {
            "session_factory": async_sessionmaker(self.worker, expire_on_commit=False),
            "outbound": outbound if outbound is not None else self.outbound,
            "clock": lambda: self.now,
            "approval_sla_enabled": True,  # the gate fails closed: tests switch it on explicitly
        }

    async def tick(self, *, ctx: dict[str, Any] | None = None) -> Any:
        job = getattr(importlib.import_module("worker.main"), "approval_sla_tick", None)
        if job is None:
            pytest.fail("worker.main.approval_sla_tick does not exist yet (M5.6)")
        return await job(ctx if ctx is not None else self.ctx())

    async def ticks_together(self, n: int) -> list[Any]:
        """`n` cron invocations at the same moment, overlapping (one context each)."""
        return list(await asyncio.gather(*(self.tick(ctx=self.ctx()) for _ in range(n))))

    # --- arranging (owner) ----------------------------------------------------------------------
    async def ticket(
        self,
        *,
        status: str = "awaiting_approval",
        buyer: str | None = BUYER,
        flags: Sequence[str] = (),
        assignee: str | None = None,
        status_reason: str | None = None,
    ) -> uuid.UUID:
        tid = uuid.uuid4()
        async with self.owner.begin() as c:
            await c.execute(
                text(
                    "INSERT INTO app.tickets (id, status, buyer_id, flags, assignee_id,"
                    " status_reason) VALUES (:id, :s, :b, CAST(:f AS jsonb), :a, :r)"
                ),
                {
                    "id": tid,
                    "s": status,
                    "b": buyer,
                    "f": json.dumps(list(flags)),
                    "a": assignee,
                    "r": status_reason,
                },
            )
        return tid

    async def message(
        self,
        ticket_id: uuid.UUID,
        *,
        verified: bool = True,
        buyer: str | None = BUYER,
        auto: bool = False,
        address: str | None = None,
    ) -> tuple[uuid.UUID, str]:
        mid, rfc = uuid.uuid4(), f"<{uuid.uuid4().hex}@m56.example>"
        headers = {"Auto-Submitted": "auto-replied"} if auto else {}
        async with self.owner.begin() as c:
            await c.execute(
                text(
                    "INSERT INTO app.messages (id, ticket_id, direction, message_id, from_addr,"
                    " received_at, sender_verified, buyer_id, auth_results, headers) VALUES"
                    " (:m, :t, 'inbound', :rfc, :frm, :at, :v, :b, CAST(:ar AS jsonb),"
                    " CAST(:h AS jsonb))"
                ),
                {
                    "m": mid,
                    "t": ticket_id,
                    "rfc": rfc,
                    # the From header is NOT where the reply goes: the verified address is
                    "frm": "Someone Else <display-name@m56.example>",
                    "at": REQUESTED_AT,
                    "v": verified,
                    "b": buyer if verified else None,
                    "ar": json.dumps({"address": address or self.address, "verified": verified}),
                    "h": json.dumps(headers),
                },
            )
        return mid, rfc

    async def request(
        self,
        *,
        approvers: Sequence[str] = ("supervisor",),
        tier: str = "R2",
        sla_hours: int = 4,
        assigned_to: str | None = None,
        ticket_id: uuid.UUID | None = None,
        round_: int = 0,
        **message_kw: Any,
    ) -> Req:
        """An approval request for an R2 `request_order_change` (plan T-SLA-1), requested Wed
        10:00 CST; `message_kw` shapes the buyer's message (verified, auto, buyer, address) and
        the ticket keywords (status, flags, assignee, status_reason, ticket_buyer) go through
        `ticket()` when `ticket_id` is not given."""
        ticket_kw = {k: message_kw.pop(k) for k in list(message_kw) if k in TICKET_KEYS}
        if "ticket_buyer" in message_kw:
            ticket_kw["buyer"] = message_kw.pop("ticket_buyer")
        tid = ticket_id or await self.ticket(**ticket_kw)
        mid, rfc = await self.message(tid, **message_kw)
        assigned = assigned_to or f"pool:{approvers[0]}"
        action = {
            "action_type": "request_order_change",
            "tier": "R2",
            "so_no": SO,
            "sop_ordinal": 0,
            "payload": {"so_no": SO, "change": f"new quantity {AMOUNT_MARK}"},
        }
        params = pg.request_params(
            tid,
            mid,
            round=round_,
            buyer_id=BUYER,
            actions=json.dumps([action]),
            verdicts=json.dumps([None]),
            policy_facts=json.dumps([{}]),
            approvers_required=list(approvers),
            tier=tier,
            sla_business_hours=sla_hours,
            requested_at=REQUESTED_AT,
            remind_at=CAL.add_business_hours(REQUESTED_AT, timedelta(hours=sla_hours / 2)),
            due_at=CAL.add_business_hours(REQUESTED_AT, timedelta(hours=sla_hours)),
            assigned_to=assigned,
        )
        async with self.owner.begin() as c:
            await c.execute(text(pg.INSERT_REQUEST), params)
        req = Req(params["id"], tid, mid, rfc, assigned)
        self.requests.append(req)
        return req

    async def user(self, roles: list[str]) -> uuid.UUID:
        async with self.owner.begin() as c:
            return await pg.add_user(c, roles)

    async def give_key(self, req: Req, role: str) -> None:
        """A decision row of `role` on revision 1 (an approval key already given)."""
        async with self.owner.begin() as c:
            uid = await pg.add_user(c, [role])
            pat_id, _ = await pg.add_pat(c, uid)
            await c.execute(
                text(
                    "INSERT INTO app.approval_decisions (approval_id, revision, user_id,"
                    " decision, role_key, pat_id) VALUES (:a, 1, :u, 'approve', :r, :p)"
                ),
                {"a": req.id, "u": uid, "r": role, "p": pat_id},
            )

    async def set_status(self, req: Req, status: str) -> None:
        """The API-owned status (decided, rejected, taken over)."""
        extra = ", decided_at = now()" if status != "awaiting_approval" else ""
        approved = ", approved_actions = '[]'::jsonb" if status == "approved" else ""
        async with self.owner.begin() as c:
            await c.execute(
                text(
                    f"UPDATE app.approval_requests SET status = :s{extra}{approved} WHERE id = :i"
                ),
                {"s": status, "i": req.id},
            )

    async def close_request(self, req: Req, status: str, reason: str) -> None:
        async with self.owner.begin() as c:
            await c.execute(
                text(
                    "INSERT INTO app.approval_request_closures (approval_id, status, reason)"
                    " VALUES (:i, :s, :r)"
                ),
                {"i": req.id, "s": status, "r": reason},
            )

    async def set_ticket(self, ticket_id: uuid.UUID, **columns: Any) -> None:
        sets = ", ".join(
            f"{k} = CAST(:{k} AS jsonb)" if k == "flags" else f"{k} = :{k}" for k in columns
        )
        values = {k: json.dumps(v) if k == "flags" else v for k, v in columns.items()}
        async with self.owner.begin() as c:
            await c.execute(
                text(f"UPDATE app.tickets SET {sets} WHERE id = :t"), {"t": ticket_id, **values}
            )

    # --- reading (owner) ------------------------------------------------------------------------
    async def rows(self, sql: str, **params: Any) -> list[dict[str, Any]]:
        async with self.owner.connect() as c:
            return [dict(r._mapping) for r in await c.execute(text(sql), params)]

    async def markers(self, req: Req) -> list[str]:
        got = await self.rows(
            "SELECT kind FROM app.approval_sla_actions WHERE approval_id = :i"
            " ORDER BY at, CASE kind WHEN 'remind' THEN 0 ELSE 1 END",
            i=req.id,
        )
        return [r["kind"] for r in got]

    async def notifications(self, req: Req, kind: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT recipient, kind, approval_id, ticket_id FROM app.notifications"
        sql += " WHERE approval_id = :i" + (" AND kind = :k" if kind else "")
        return await self.rows(sql + " ORDER BY recipient, kind", i=req.id, k=kind)

    async def events(self, ticket_id: uuid.UUID, prefix: str = "") -> list[dict[str, Any]]:
        return await self.rows(
            "SELECT type, actor, payload FROM app.ticket_events WHERE ticket_id = :t"
            " AND type LIKE :p ORDER BY id",
            t=ticket_id,
            p=f"{prefix}%",
        )

    async def request_row(self, req: Req) -> dict[str, Any]:
        (row,) = await self.rows("SELECT * FROM app.approval_requests WHERE id = :i", i=req.id)
        return row

    async def outbound_rows(self, ticket_id: uuid.UUID) -> list[dict[str, Any]]:
        return await self.rows(
            "SELECT * FROM app.outbound_messages WHERE ticket_id = :t ORDER BY created_at",
            t=ticket_id,
        )

    async def ticket_row(self, ticket_id: uuid.UUID) -> dict[str, Any]:
        (row,) = await self.rows("SELECT * FROM app.tickets WHERE id = :t", t=ticket_id)
        return row

    async def untouched(self, req: Req) -> bool:
        """True when the cron left nothing behind for the request: no marker, no notification,
        no event of the SLA kinds, no outbound row, no outbound email."""
        events = [
            e
            for e in await self.events(req.ticket_id)
            if e["type"].startswith(("approval.re", "message.holding_reply"))
        ]
        return (
            await self.markers(req) == []
            and await self.notifications(req) == []
            and events == []
            and await self.outbound_rows(req.ticket_id) == []
            and self.outbound.to(req.ticket_id) == []
            and (await self.request_row(req))["assigned_to"] == req.assigned_to
        )


TICKET_KEYS = frozenset({"status", "flags", "assignee", "status_reason"})


@pytest.fixture
async def sla() -> AsyncIterator[SlaWorld]:
    world = SlaWorld.open()
    try:
        yield world
    finally:
        await world.close()
