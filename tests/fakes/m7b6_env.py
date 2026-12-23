# ruff: noqa: S608 - table names are written here, never input
"""Environment of the M7.B6 tests: release and discard of a held reply, and the job that sends.

The API is the real app in-process as `app_api` (`fakes.m54b_env`), the rows are those of
`fakes.m7b5_env`, the job is called as arq calls it, on a recording mail port
(`fakes.m63_env.ProbingOutbound`: probes, crashes, a refusing server).

THE INTERFACE THESE TESTS FIX for the implementer:
- `POST /v1/tickets/{id}/drafts/{draft_id}/release|discard`, body `ReplyDecisionBody`;
- `api.inbound.JobEnqueuer.enqueue_release(draft_id: UUID)`; `ArqEnqueuer` implements it with
  `enqueue_job("release_reply", str(draft_id), _job_id=f"release:{draft_id}")`; it raises when
  the queue is unreachable (then 200 with `send_enqueued: false`);
- `worker.main.release_reply(ctx, draft_id: str) -> str`, in `WorkerSettings.functions`; the
  results of the job ids `release:...` are forgotten like those of `inbound:` and `resume:`;
- the job's ctx: `session_factory`, `outbound` (the one port of the process), `clock` (leases,
  `sent_at`, the outbound message row), `wall_clock` (`claimed_at` and the rate window; None:
  `clock`), `holder`, `reply_from` (set by `worker.main.start` from `settings.smtp_from`);
- the job raises `arq.worker.Retry` while another run holds the ticket's lease;
- events `reply.released` / `draft.discarded`, actor `user:<id>`, payload with `draft_id` and
  `reason` (the hold reason), ids besides at most; both are shown by the audit trail.
"""

from __future__ import annotations

import importlib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.nodes.send_reply import address_lock_key
from fakes.m7b5_env import add_message, held_ticket, insert
from fakes.m54b_env import Env, User
from fakes.m63_env import ProbingOutbound

REPLY_FROM = "support@harborline.example"
EVENT_RELEASED = "reply.released"
EVENT_DISCARDED = "draft.discarded"


def path(ticket: Any, draft: Any, decision: str) -> str:
    return f"/v1/tickets/{ticket}/drafts/{draft}/{decision}"


async def release(
    env: Env, who: User | None, ticket: Any, draft: Any, **body: Any
) -> httpx.Response:
    return await env.call(who, "POST", path(ticket, draft, "release"), body)


async def discard(
    env: Env, who: User | None, ticket: Any, draft: Any, **body: Any
) -> httpx.Response:
    return await env.call(who, "POST", path(ticket, draft, "discard"), body)


def answer(response: httpx.Response) -> tuple[int, dict[str, Any]]:
    return response.status_code, response.json()


def released(draft: Any, *, enqueued: bool = True) -> tuple[int, dict[str, Any]]:
    return 200, {"draft_id": str(draft), "status": "released", "send_enqueued": enqueued}


def discarded(draft: Any) -> tuple[int, dict[str, Any]]:
    return 200, {"draft_id": str(draft), "status": "discarded"}


def refused(code: str, **extra: Any) -> tuple[int, dict[str, Any]]:
    return 409, {"error": code, **extra}


# --- reads (owner) -------------------------------------------------------------------------------
async def query(env: Env, sql: str, **params: Any) -> list[dict[str, Any]]:
    async with env.owner.connect() as c:
        return [dict(r) for r in (await c.execute(text(sql), params)).mappings().all()]


async def decisions(env: Env, draft: Any) -> list[dict[str, Any]]:
    return await query(
        env, "SELECT * FROM app.reply_decisions WHERE draft_id = :d ORDER BY at", d=draft
    )


async def draft_row(env: Env, draft: Any) -> dict[str, Any]:
    (row,) = await query(env, "SELECT * FROM app.reply_drafts WHERE id = :d", d=draft)
    return row


async def events(env: Env, ticket: Any, type_: str | None = None) -> list[dict[str, Any]]:
    rows = await query(
        env, "SELECT * FROM app.ticket_events WHERE ticket_id = :t ORDER BY id", t=ticket
    )
    return [r for r in rows if type_ is None or r["type"] == type_]


async def mail_rows(env: Env, draft: Any) -> list[dict[str, Any]]:
    return await query(env, "SELECT * FROM app.outbound_messages WHERE draft_id = :d", d=draft)


async def ticket_of(env: Env, ticket: Any) -> dict[str, Any]:
    (row,) = await query(env, "SELECT * FROM app.tickets WHERE id = :t", t=ticket)
    return row


async def outbound_messages(env: Env, ticket: Any) -> list[dict[str, Any]]:
    sql = "SELECT * FROM app.messages WHERE ticket_id = :t AND direction = 'outbound'"
    return await query(env, sql, t=ticket)


async def address_of(env: Env, message: Any) -> str:
    (row,) = await query(env, "SELECT auth_results FROM app.messages WHERE id = :m", m=message)
    return str(row["auth_results"]["address"])


async def shown_held(env: Env, who: User, ticket: Any) -> dict[str, Any] | None:
    response = await env.call(who, "GET", f"/v1/tickets/{ticket}")
    assert response.status_code == 200, response.text
    return response.json()["held_reply"]


# --- arranging -----------------------------------------------------------------------------------
async def replies_to(
    env: Env, address: str, count: int = 3, *, claimed_at: datetime | None = None
) -> list[uuid.UUID]:
    """`count` automatic replies to `address`, on a ticket of their own."""
    ticket, message, _ = await held_ticket(env)
    return [
        await insert(
            env, "outbound_messages", ticket_id=ticket, message_id=message, draft_id=None,
            kind="reply", template_version="draft:1", to_addr=address, status="sent",
            claimed_at=claimed_at or datetime.now(UTC),
        )
        for _ in range(count)
    ]  # fmt: skip


async def age_replies(env: Env, ids: list[uuid.UUID]) -> None:
    for row_id in ids:
        await env.owner_sql(
            "UPDATE app.outbound_messages SET claimed_at = claimed_at - interval '25 hours'"
            " WHERE id = :i",
            i=row_id,
        )


async def set_message(env: Env, message: Any, **columns: Any) -> None:
    import json

    sets = ", ".join(
        f"{k} = CAST(:{k} AS jsonb)" if k == "auth_results" else f"{k} = :{k}" for k in columns
    )
    values = {k: json.dumps(v) if k == "auth_results" else v for k, v in columns.items()}
    await env.owner_sql(f"UPDATE app.messages SET {sets} WHERE id = :id", id=message, **values)


async def apply_fact(env: Env, fact: str, ticket: Any, message: Any, draft: Any) -> None:
    """One thing that changes after (or before) a decision; `none` changes nothing."""
    if fact == "none":
        return
    flags = {
        "injection_flag": "injection_suspected",
        "human_flag": "human_requested",
        "sanctions_flag": "sanctions_hit",
        "bec_flag": "bec_suspected",
        "signal_flag": "escalation_signal",
    }
    if fact in flags:
        await env.set_ticket(ticket, flags=[flags[fact]])
    elif fact == "assigned":
        await env.set_ticket(ticket, assignee_id="someone")
    elif fact == "in_progress":
        await env.set_ticket(ticket, status="in_progress", status_reason=None)
    elif fact == "escalated_status":
        await env.set_ticket(ticket, status="escalated", status_reason="legal_or_chargeback")
    elif fact == "handoff_reason":
        await env.set_ticket(ticket, status_reason="missing_data")
    elif fact == "unverified_sender":
        await set_message(env, message, sender_verified=False)
    elif fact == "other_buyer":
        await set_message(env, message, buyer_id="B-99999")
    elif fact == "no_address":
        await set_message(env, message, auth_results={"address": "a@b.example", "verified": False})
    elif fact == "rate_limit":
        await replies_to(env, await address_of(env, message))
    elif fact == "newer_message":
        await add_message(env, ticket, 30)
    elif fact == "unfinished_message":
        await add_message(env, ticket, 30, processed_at=None, sender_verified=False, buyer_id=None)
    elif fact in ("sending_row", "failed_row"):
        await insert(
            env, "outbound_messages", ticket_id=ticket, message_id=message, draft_id=draft,
            kind="reply", template_version="draft:1", to_addr="x@m7b6.example",
            status=fact.removesuffix("_row"), claimed_at=datetime.now(UTC),
        )  # fmt: skip
    else:  # pragma: no cover - a typo in a test
        raise AssertionError(fact)


# --- the worker -----------------------------------------------------------------------------------
class ReleaseWorker:
    """One worker process that runs `release_reply`."""

    def __init__(
        self,
        env: Env,
        *,
        outbound: Any = None,
        holder: str = "release-w1",
        wall_clock: Callable[[], datetime] | None = None,
        factory: Any = None,
    ) -> None:
        self.outbound = outbound if outbound is not None else ProbingOutbound()
        self.now = datetime.now(UTC)
        self.ctx: dict[str, Any] = {
            "session_factory": factory or async_sessionmaker(env.owner, expire_on_commit=False),
            "outbound": self.outbound,
            "clock": lambda: self.now,
            "wall_clock": wall_clock or (lambda: datetime.now(UTC)),
            "holder": holder,
            "reply_from": REPLY_FROM,
        }

    async def run(self, draft: Any) -> str:
        job = importlib.import_module("worker.main").release_reply
        return await job(self.ctx, str(draft))

    def later(self, minutes: int = 10) -> None:
        """Past the lease of a run that died."""
        self.now += timedelta(minutes=minutes)


# --- locks ----------------------------------------------------------------------------------------
async def lock_ticket(connection: Any, ticket: Any) -> None:
    """NO KEY UPDATE: blocks `FOR UPDATE` and an update of the row, not a foreign key check."""
    await connection.execute(
        text("SELECT 1 FROM app.tickets WHERE id = :t FOR NO KEY UPDATE"), {"t": ticket}
    )


async def lock_address(connection: Any, address: str) -> None:
    await connection.execute(
        text("SELECT pg_advisory_xact_lock(:k)"), {"k": address_lock_key(address)}
    )


async def waits_for(env: Env, connection: Any, task: Any) -> None:
    """Until somebody waits for a lock `connection` holds; fails when `task` ends without that."""
    import asyncio

    pid = (await connection.execute(text("SELECT pg_backend_pid()"))).scalar_one()
    for _ in range(400):
        rows = await query(
            env,
            "SELECT 1 FROM pg_locks l WHERE NOT l.granted AND :p = ANY(pg_blocking_pids(l.pid))",
            p=pid,
        )
        if rows:
            return
        assert not task.done(), f"it did not wait for the lock: {task.result()!r}"
        await asyncio.sleep(0.025)
    raise AssertionError("nobody waited for the lock")
