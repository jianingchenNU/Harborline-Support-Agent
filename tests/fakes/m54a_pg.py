# ruff: noqa: S608
"""Postgres helpers of the M5.4a tests (migration 0006, roles and grants, users, PATs).

Every engine is built through `deployed.checked_url` (owner ruling R6). Three roles:
- `owner_engine()`  : schema owner `app` (migrations, scripts/users.py, test setup);
- `api_engine()`    : `app_api`, what compose `api` runs as; its host-side DSN is the setting
                      `api_database_url` (env `API_DATABASE_URL`, derived by scripts/dev_env.sh from
                      `APP_API_DB_PASSWORD`; plain asyncpg scheme like `DATABASE_URL`);
- `worker_engine()` : `app_worker` (the existing `CHECKPOINT_DATABASE_URL`, converted to asyncpg).

Rows are written inside a transaction that is rolled back wherever the role under test can see
them (the worker and the owner insert their own ticket, message and request). Where another
role must see a row (the api reads PATs and updates requests), `committed_fixture()` commits ONE
set of rows per test module under unique ids; append-only tables make them undeletable, which is
the only residue these tests leave in the dev database.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from common.config import Settings
from common.db import create_engine
from fakes import deployed

REPO = Path(__file__).resolve().parents[2]
WORKER_REQUEST_COLUMNS = (
    "id, ticket_id, message_id, round, thread_id, checkpoint_ns, node, buyer_id, actions, "
    "verdicts, policy_facts, approvers_required, tier, sla_business_hours, requested_at, "
    "remind_at, due_at, assigned_to"
)
API_ONLY_REQUEST_COLUMNS = (
    "status",
    "revision",
    "approved_actions",
    "decided_at",
    "requested_by_user_id",
)
NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)


def settings() -> Settings:
    return Settings(_env_file=REPO / ".env")  # pyright: ignore[reportCallIssue]


def owner_engine() -> AsyncEngine:
    return create_engine(deployed.checked_url(settings().database_url, "owner", "DATABASE_URL"))


def api_dsn() -> str:
    secret: Any = getattr(settings(), "api_database_url", None)
    if secret is None:
        pytest.fail(
            "API_DATABASE_URL is not configured (setting api_database_url: the host-side DSN of"
            " role app_api; derived by scripts/dev_env.sh from APP_API_DB_PASSWORD; make env/up)"
        )
    return deployed.checked_url(secret, "api", "DATABASE_URL")


def api_engine() -> AsyncEngine:
    return create_engine(api_dsn())


def worker_engine() -> AsyncEngine:
    secret: Any = getattr(settings(), "checkpoint_database_url", None)
    if secret is None:
        pytest.fail("CHECKPOINT_DATABASE_URL is not configured (make env, make up)")
    url = deployed.checked_url(secret, "worker", "CHECKPOINT_DATABASE_URL")
    return create_engine(url.replace("postgresql://", "postgresql+asyncpg://", 1))


ENGINES = {"owner": owner_engine, "api": api_engine, "worker": worker_engine}


@asynccontextmanager
async def rolled_back(role: str) -> AsyncIterator[AsyncConnection]:
    """A connection of `role` whose transaction is always rolled back."""
    engine = ENGINES[role]()
    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            try:
                yield conn
            finally:
                await trans.rollback()
    finally:
        await engine.dispose()


async def refused(conn: AsyncConnection, sql: str, **params: Any) -> str:
    """Run `sql` in a savepoint and require the database to refuse it; return the message."""
    try:
        async with conn.begin_nested():
            await conn.execute(text(sql), params)
    except DBAPIError as exc:
        return str(exc.orig)
    raise AssertionError(f"the database accepted: {sql}")


async def allowed(conn: AsyncConnection, sql: str, **params: Any) -> Any:
    async with conn.begin_nested():
        return await conn.execute(text(sql), params)


# --- row builders ----------------------------------------------------------------------------
async def add_ticket_message(conn: AsyncConnection) -> tuple[uuid.UUID, uuid.UUID]:
    ticket_id, message_id = uuid.uuid4(), uuid.uuid4()
    await conn.execute(
        text("INSERT INTO app.tickets (id, status) VALUES (:t, 'triaged')"), {"t": ticket_id}
    )
    await conn.execute(
        text(
            "INSERT INTO app.messages (id, ticket_id, direction, message_id, from_addr,"
            " received_at) VALUES (:m, :t, 'inbound', :mid, 'x@m54a.example', now())"
        ),
        {"m": message_id, "t": ticket_id, "mid": f"<{message_id}@m54a.example>"},
    )
    return ticket_id, message_id


def request_params(ticket_id: uuid.UUID, message_id: uuid.UUID, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "ticket_id": ticket_id,
        "message_id": message_id,
        "round": 0,
        "thread_id": f"t54a-{uuid.uuid4().hex[:12]}",
        "checkpoint_ns": "",
        "node": "await_approval",
        "buyer_id": "B-1",
        "actions": json.dumps([{"tool": "issue_credit_note", "sop_ordinal": 0}]),
        "verdicts": json.dumps([{"sop_ordinal": 0, "verdict": "approval"}]),
        "policy_facts": json.dumps([{"sop_ordinal": 0}]),
        "approvers_required": ["supervisor"],
        "tier": "R3",
        "sla_business_hours": 8,
        "requested_at": NOW,
        "remind_at": NOW + timedelta(hours=4),
        "due_at": NOW + timedelta(hours=8),
        "assigned_to": "pool:supervisor",
    }
    values.update(overrides)
    return values


INSERT_REQUEST = (
    f"INSERT INTO app.approval_requests ({WORKER_REQUEST_COLUMNS}) VALUES (:id, :ticket_id,"
    " :message_id, :round, :thread_id, :checkpoint_ns, :node, :buyer_id,"
    " CAST(:actions AS jsonb), CAST(:verdicts AS jsonb), CAST(:policy_facts AS jsonb),"
    " :approvers_required, :tier, :sla_business_hours, :requested_at, :remind_at, :due_at,"
    " :assigned_to)"
)


async def add_request(
    conn: AsyncConnection, ticket_id: uuid.UUID, message_id: uuid.UUID, **overrides: Any
) -> uuid.UUID:
    params = request_params(ticket_id, message_id, **overrides)
    await conn.execute(text(INSERT_REQUEST), params)
    return params["id"]


APPROVE = (
    "UPDATE app.approval_requests SET status = 'approved', decided_at = now(),"
    " approved_actions = CAST(:aa AS jsonb) WHERE id = :id"
)
APPROVED_ACTIONS = json.dumps([{"tool": "issue_credit_note", "sop_ordinal": 0}])


async def add_user(
    conn: AsyncConnection, roles: list[str] | None = None, *, active: bool = True
) -> uuid.UUID:
    user_id = uuid.uuid4()
    await conn.execute(
        text(
            "INSERT INTO app.users (id, email, name, roles, active)"
            " VALUES (:id, :email, 'T 54a', :roles, :active)"
        ),
        {
            "id": user_id,
            "email": f"u-{user_id.hex[:12]}@m54a.test",
            "roles": roles or ["supervisor"],
            "active": active,
        },
    )
    return user_id


def new_token() -> str:
    return "hlpat_" + secrets.token_urlsafe(32)


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


async def add_pat(
    conn: AsyncConnection,
    user_id: uuid.UUID,
    token: str | None = None,
    *,
    created_at: datetime | None = None,
    expires_at: datetime | None = None,
    revoked_at: datetime | None = None,
) -> tuple[uuid.UUID, str]:
    token = token or new_token()
    created = created_at or datetime.now(UTC)
    pat_id = uuid.uuid4()
    await conn.execute(
        text(
            "INSERT INTO app.personal_access_tokens (id, user_id, token_sha256, label,"
            " created_at, expires_at, revoked_at)"
            " VALUES (:id, :u, :d, 'm54a', :c, :e, :r)"
        ),
        {
            "id": pat_id,
            "u": user_id,
            "d": digest(token),
            "c": created,
            "e": expires_at or created + timedelta(days=30),
            "r": revoked_at,
        },
    )
    return pat_id, token


# --- one committed set per module ---------------------------------------------------------------
async def _commit_set() -> dict[str, Any]:
    engine = owner_engine()
    try:
        async with engine.begin() as conn:
            ticket_id, message_id = await add_ticket_message(conn)
            _, message_b = await add_ticket_message(conn)
            pending = await add_request(
                conn, ticket_id, message_id, approvers_required=["supervisor"]
            )
            approved = await add_request(
                conn, ticket_id, message_b, approvers_required=["supervisor", "finance"]
            )
            await conn.execute(text(APPROVE), {"id": approved, "aa": APPROVED_ACTIONS})
            user_id = await add_user(conn, ["supervisor"])
            pat_id, token = await add_pat(conn, user_id)
        return {
            "ticket_id": ticket_id,
            "message_id": message_id,
            "pending": pending,
            "approved": approved,
            "user_id": user_id,
            "pat_id": pat_id,
            "token": token,
        }
    finally:
        await engine.dispose()


def committed_fixture() -> dict[str, Any]:
    """A pending request, an approved request, a user and a PAT, committed by the owner."""
    return asyncio.run(_commit_set())
