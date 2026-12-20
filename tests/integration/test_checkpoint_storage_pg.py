# ruff: noqa: E501, S603, S607, RUF043, PT018
"""M5.1a: checkpoint storage, worker role and migration 0005 on the dev Postgres.

Needs `make up` (pg-bootstrap creates role `app_worker` and schema `lg_checkpoints`) and
`make migrate` (revision 0005, then scripts/checkpoints_setup.py). `CHECKPOINT_DATABASE_URL`
in .env is the app_worker DSN (plain `postgresql://`; converted to asyncpg for these tests).

Owner ruling C (2026-12-18): "Checkpoints hold email text and tool results. Schema
lg_checkpoints is readable and writable by the worker role only; mcp_app has no access (test)."
Owner ruling B (lease with fencing): migration 0005 creates `app.ticket_run_leases(ticket_id uuid
PK FK tickets, message_id uuid not null, holder text not null, fence bigint not null,
expires_at timestamptz not null, acquired_at timestamptz not null)` and `app.graph_node_effects(
message_id uuid FK messages, node text, seq int, update jsonb not null, created_at timestamptz,
PK (message_id, node, seq))`.

Interface fixed for the implementer:
- migration file `migrations/versions/*_0005_*.py`, revision "0005", down_revision "0004";
- ORM `common.tickets.models.TicketRunLease` (`__tablename__ = "ticket_run_leases"`) and
  `common.tickets.models.GraphNodeEffect` (`__tablename__ = "graph_node_effects"`), schema `app`;
- `scripts/checkpoints_setup.py` with `async def setup(dsn: str) -> None` (psycopg DSN, runs
  AsyncPostgresSaver.setup() with autocommit and options=-csearch_path=lg_checkpoints) and
  `main() -> int`; exit code 0; run as `uv run --frozen python scripts/checkpoints_setup.py`
  reading CHECKPOINT_DATABASE_URL from the environment/.env.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import subprocess
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from common.config import Settings
from common.db import create_engine
from fakes import deployed

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
CHECKPOINT_TABLES = {
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
    "checkpoint_migrations",
}


def _settings() -> Settings:
    return Settings(_env_file=REPO / ".env")  # pyright: ignore[reportCallIssue]


def _worker_dsn() -> str:
    secret: Any = getattr(_settings(), "checkpoint_database_url", None)
    if secret is None:
        pytest.fail("CHECKPOINT_DATABASE_URL is not configured (.env; run `make env`, `make up`)")
    return str(secret.get_secret_value())


def worker_engine() -> AsyncEngine:
    dsn = _worker_dsn()
    assert dsn.startswith("postgresql://app_worker:"), "the checkpoint DSN must name app_worker"
    return create_engine(dsn.replace("postgresql://", "postgresql+asyncpg://", 1))


def app_engine() -> AsyncEngine:
    return create_engine(deployed.checked_url(_settings().database_url, "owner", "DATABASE_URL"))


def mcp_app_engine() -> AsyncEngine:
    secret = _settings().mcp_database_url
    if secret is None:
        pytest.fail("MCP_DATABASE_URL is not configured")
    return create_engine(deployed.checked_url(secret, "commerce-mcp", "MCP_DATABASE_URL"))


def _load_script() -> Any:
    path = REPO / "scripts" / "checkpoints_setup.py"
    assert path.is_file(), "scripts/checkpoints_setup.py is missing"
    spec = importlib.util.spec_from_file_location("checkpoints_setup", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@asynccontextmanager
async def rolled_back(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """A connection whose transaction is always rolled back (append-only rows leave no trace)."""
    async with engine.connect() as conn:
        trans = await conn.begin()
        try:
            yield conn
        finally:
            await trans.rollback()


async def _scalar(engine: AsyncEngine, sql: str, **params: object) -> Any:
    async with engine.connect() as c:
        return (await c.execute(text(sql), params)).scalar()


# --- checkpoint tables exist, in lg_checkpoints only -------------------------------------------
async def test_setup_creates_the_checkpoint_tables_in_lg_checkpoints_only() -> None:
    mod = _load_script()
    await mod.setup(_worker_dsn())
    eng = worker_engine()
    try:
        async with eng.connect() as c:
            rows = (
                await c.execute(
                    text(
                        "SELECT table_schema, table_name FROM information_schema.tables"
                        " WHERE table_name = ANY(:names)"
                    ),
                    {"names": sorted(CHECKPOINT_TABLES)},
                )
            ).all()
        assert {r[1] for r in rows} == CHECKPOINT_TABLES
        assert {r[0] for r in rows} == {"lg_checkpoints"}, "tables must not land in public/app"
    finally:
        await eng.dispose()


async def test_setup_is_idempotent_and_keeps_existing_rows() -> None:
    mod = _load_script()
    dsn = _worker_dsn()
    await mod.setup(dsn)
    eng = worker_engine()
    marker = f"t-{uuid.uuid4().hex[:12]}"
    try:
        async with eng.begin() as c:
            await c.execute(
                text(
                    "INSERT INTO lg_checkpoints.checkpoints"
                    " (thread_id, checkpoint_ns, checkpoint_id, checkpoint, metadata)"
                    " VALUES (:t, '', 'c1', '{}'::jsonb, '{}'::jsonb)"
                ),
                {"t": marker},
            )
        await mod.setup(dsn)
        await mod.setup(dsn)
        assert (
            await _scalar(
                eng,
                "SELECT count(*) FROM lg_checkpoints.checkpoints WHERE thread_id = :t",
                t=marker,
            )
            == 1
        )
    finally:
        async with eng.begin() as c:
            await c.execute(
                text("DELETE FROM lg_checkpoints.checkpoints WHERE thread_id = :t"), {"t": marker}
            )
        await eng.dispose()


def test_the_setup_script_runs_as_a_command_and_exits_zero() -> None:
    res = subprocess.run(
        ["uv", "run", "--frozen", "python", str(REPO / "scripts" / "checkpoints_setup.py")],
        cwd=REPO, env={**os.environ, "CHECKPOINT_DATABASE_URL": _worker_dsn()},
        capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip
    assert res.returncode == 0, res.stderr
    assert _worker_dsn() not in res.stdout + res.stderr


# --- who may touch lg_checkpoints (owner ruling C) -----------------------------------------------
async def test_app_worker_can_write_read_and_update_checkpoints() -> None:
    await _load_script().setup(_worker_dsn())
    eng = worker_engine()
    marker = f"t-{uuid.uuid4().hex[:12]}"
    try:
        async with eng.begin() as c:
            await c.execute(
                text(
                    "INSERT INTO lg_checkpoints.checkpoints"
                    " (thread_id, checkpoint_ns, checkpoint_id, checkpoint, metadata)"
                    " VALUES (:t, '', 'c1', '{}'::jsonb, '{}'::jsonb)"
                ),
                {"t": marker},
            )
            await c.execute(
                text(
                    "UPDATE lg_checkpoints.checkpoints SET metadata = '{\"k\": 1}'::jsonb"
                    " WHERE thread_id = :t"
                ),
                {"t": marker},
            )
            got = (
                await c.execute(
                    text("SELECT metadata FROM lg_checkpoints.checkpoints WHERE thread_id = :t"),
                    {"t": marker},
                )
            ).scalar_one()
            assert got == {"k": 1}
            await c.execute(
                text("DELETE FROM lg_checkpoints.checkpoints WHERE thread_id = :t"), {"t": marker}
            )
    finally:
        await eng.dispose()


@pytest.mark.parametrize("role_engine", [app_engine, mcp_app_engine], ids=["app", "mcp_app"])
async def test_other_roles_have_no_access_to_lg_checkpoints(
    role_engine: Any,
) -> None:
    await _load_script().setup(_worker_dsn())
    eng: AsyncEngine = role_engine()
    try:
        assert await _scalar(eng, "SELECT has_schema_privilege('lg_checkpoints', 'USAGE')") is False
        assert (
            await _scalar(eng, "SELECT has_schema_privilege('lg_checkpoints', 'CREATE')") is False
        )
        for stmt in (
            "SELECT * FROM lg_checkpoints.checkpoints",
            "SELECT * FROM lg_checkpoints.checkpoint_writes",
            "SELECT * FROM lg_checkpoints.checkpoint_blobs",
            "INSERT INTO lg_checkpoints.checkpoints (thread_id, checkpoint_ns, checkpoint_id,"
            " checkpoint, metadata) VALUES ('x', '', 'c', '{}', '{}')",
            "CREATE TABLE lg_checkpoints.evil (a int)",
        ):
            async with eng.connect() as c:
                with pytest.raises(DBAPIError, match="permission denied"):
                    await c.execute(text(stmt))
    finally:
        await eng.dispose()


async def test_public_has_no_access_to_lg_checkpoints() -> None:
    eng = worker_engine()
    try:
        acl = await _scalar(
            eng,
            "SELECT nspacl::text FROM pg_namespace WHERE nspname = 'lg_checkpoints'",
        )
        assert acl is not None
        # PUBLIC appears as an empty grantee ("=U/..."); it must not be in the ACL
        assert not any(item.startswith("=") for item in acl.strip("{}").split(","))
        assert (
            await _scalar(
                eng,
                "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'lg_checkpoints'",
            )
            == "app_worker"
        )
    finally:
        await eng.dispose()


# --- app_worker on schema app --------------------------------------------------------------------
async def _seed_ticket_and_message(c: AsyncConnection) -> tuple[uuid.UUID, uuid.UUID]:
    tid = (
        await c.execute(text("INSERT INTO app.tickets (buyer_id) VALUES (NULL) RETURNING id"))
    ).scalar_one()
    mid = (
        await c.execute(
            text(
                "INSERT INTO app.messages (ticket_id, direction, message_id, from_addr, received_at)"
                " VALUES (:t, 'inbound', :m, 'a@b.example', now()) RETURNING id"
            ),
            {"t": tid, "m": f"<{uuid.uuid4().hex}@t.example>"},
        )
    ).scalar_one()
    return tid, mid


async def test_app_worker_runtime_privileges_on_the_app_schema() -> None:
    eng = worker_engine()
    try:
        async with rolled_back(eng) as c:
            tid, mid = await _seed_ticket_and_message(c)
            await c.execute(
                text("UPDATE app.tickets SET status = status WHERE id = :t"), {"t": tid}
            )
            await c.execute(
                text("UPDATE app.messages SET language = 'en' WHERE id = :m"), {"m": mid}
            )
            await c.execute(
                text(
                    "INSERT INTO app.ticket_events (ticket_id, type, actor) VALUES (:t, 'x', 'agent')"
                ),
                {"t": tid},
            )
            assert (
                await c.execute(
                    text("SELECT count(*) FROM app.ticket_events WHERE ticket_id = :t"), {"t": tid}
                )
            ).scalar_one() == 1
            await c.execute(
                text(
                    "INSERT INTO app.ticket_run_leases"
                    " (ticket_id, message_id, holder, fence, expires_at, acquired_at)"
                    " VALUES (:t, :m, 'w1', 1, now() + interval '5 minutes', now())"
                ),
                {"t": tid, "m": mid},
            )
            await c.execute(
                text(
                    "UPDATE app.ticket_run_leases SET fence = fence + 1, holder = 'w2' WHERE ticket_id = :t"
                ),
                {"t": tid},
            )
            await c.execute(
                text(
                    "INSERT INTO app.graph_node_effects (message_id, node, seq, update)"
                    " VALUES (:m, 'classify', 0, '{\"a\": 1}'::jsonb)"
                ),
                {"m": mid},
            )
            n = (
                await c.execute(
                    text("SELECT count(*) FROM app.graph_node_effects WHERE message_id = :m"),
                    {"m": mid},
                )
            ).scalar_one()
            assert n == 1
    finally:
        await eng.dispose()


async def test_app_worker_cannot_rewrite_the_append_only_event_log() -> None:
    eng = worker_engine()
    try:
        async with rolled_back(eng) as c:
            tid, _ = await _seed_ticket_and_message(c)
            await c.execute(
                text(
                    "INSERT INTO app.ticket_events (ticket_id, type, actor) VALUES (:t, 'x', 'agent')"
                ),
                {"t": tid},
            )
            for stmt in (
                "UPDATE app.ticket_events SET type = 'y' WHERE ticket_id = :t",
                "DELETE FROM app.ticket_events WHERE ticket_id = :t",
            ):
                sp = await c.begin_nested()
                with pytest.raises(DBAPIError, match="append-only|permission denied"):
                    await c.execute(text(stmt), {"t": tid})
                await sp.rollback()
    finally:
        await eng.dispose()


@pytest.mark.parametrize(
    "stmt",
    [
        "DROP TABLE app.tickets CASCADE",
        "DROP TABLE app.ticket_run_leases",
        "ALTER TABLE app.messages ADD COLUMN evil int",
        "ALTER TABLE app.graph_node_effects DROP COLUMN update",
        "CREATE TABLE app.evil (a int)",
        "TRUNCATE app.ticket_events",
        "DROP SCHEMA app CASCADE",
    ],
)
async def test_app_worker_cannot_change_the_schema_or_drop_app_objects(stmt: str) -> None:
    eng = worker_engine()
    try:
        async with eng.connect() as c:
            with pytest.raises(DBAPIError, match="permission denied|must be owner|append-only"):
                await c.execute(text(stmt))
    finally:
        await eng.dispose()


async def test_app_worker_owns_nothing_in_app() -> None:
    eng = worker_engine()
    try:
        owned = await _scalar(
            eng,
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'app' AND pg_get_userbyid(c.relowner) = 'app_worker'",
        )
        assert owned == 0
        assert (
            await _scalar(
                eng, "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'app'"
            )
            != "app_worker"
        )
    finally:
        await eng.dispose()


async def test_tables_created_later_by_app_migrations_are_usable_by_app_worker() -> None:
    """Intent kept: whatever the worker's code uses in schema `app` is usable by `app_worker`.
    M5.4a (m5b-plan §2.8, T-ROLE-4) replaced default privileges by explicit per-migration
    grants: no pg_default_acl entry for app_worker, and every table and sequence the worker uses
    holds its explicit grant (the full snapshot is in test_m54a_roles_pg.py)."""
    eng = app_engine()
    try:
        acl = await _scalar(
            eng,
            "SELECT count(*) FROM pg_default_acl WHERE defaclacl::text LIKE '%app_worker=%'",
        )
        assert acl == 0
        async with eng.connect() as c:
            for table, privs in (
                ("tickets", ("SELECT", "INSERT")),
                ("messages", ("SELECT", "INSERT", "UPDATE")),
                ("ticket_events", ("SELECT", "INSERT")),
                ("ticket_run_leases", ("SELECT", "INSERT", "UPDATE", "DELETE")),
                ("graph_node_effects", ("SELECT", "INSERT")),
                ("approval_requests", ("SELECT", "INSERT")),
                ("approval_request_closures", ("SELECT", "INSERT")),
                ("approval_status", ("SELECT",)),
                ("approval_tokens_ready", ("SELECT",)),
            ):
                for priv in privs:
                    fn = "has_table_privilege" if priv == "DELETE" else "has_any_column_privilege"
                    ok = (
                        await c.execute(
                            text(f"SELECT {fn}('app_worker', :t, :p)"),
                            {"t": f"app.{table}", "p": priv},
                        )
                    ).scalar()
                    assert ok, (table, priv)
            for seq in ("ticket_no_seq", "ticket_events_id_seq"):
                assert (
                    await c.execute(
                        text("SELECT has_sequence_privilege('app_worker', :s, 'USAGE')"),
                        {"s": f"app.{seq}"},
                    )
                ).scalar(), seq
    finally:
        await eng.dispose()


# --- migration 0005 ------------------------------------------------------------------------------
def _migration() -> Any:
    files = sorted((REPO / "migrations" / "versions").glob("*_0005_*.py"))
    assert len(files) == 1, "migration 0005 is missing"
    spec = importlib.util.spec_from_file_location("m0005", files[0])
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_migration_0005_follows_0004() -> None:
    mod = _migration()
    assert (mod.revision, mod.down_revision) == ("0005", "0004")


async def _columns(table: str) -> dict[str, tuple[str, str]]:
    eng = app_engine()
    try:
        async with eng.connect() as c:
            rows = (
                await c.execute(
                    text(
                        "SELECT column_name, data_type, is_nullable FROM information_schema.columns"
                        " WHERE table_schema = 'app' AND table_name = :t"
                    ),
                    {"t": table},
                )
            ).all()
        return {r[0]: (r[1], r[2]) for r in rows}
    finally:
        await eng.dispose()


async def test_ticket_run_leases_columns() -> None:
    assert await _columns("ticket_run_leases") == {
        "ticket_id": ("uuid", "NO"),
        "message_id": ("uuid", "NO"),
        "holder": ("text", "NO"),
        "fence": ("bigint", "NO"),
        "expires_at": ("timestamp with time zone", "NO"),
        "acquired_at": ("timestamp with time zone", "NO"),
    }


async def test_graph_node_effects_columns() -> None:
    cols = await _columns("graph_node_effects")
    assert cols == {
        "message_id": ("uuid", "NO"),
        "node": ("text", "NO"),
        "seq": ("integer", "NO"),
        "update": ("jsonb", "NO"),
        "created_at": ("timestamp with time zone", "NO"),
    }


async def test_keys_and_foreign_keys() -> None:
    eng = app_engine()
    try:
        async with eng.connect() as c:
            pks = {
                r[0]: list(r[1])
                for r in (
                    await c.execute(
                        text(
                            "SELECT cl.relname, array_agg(a.attname::text ORDER BY k.ord)"
                            " FROM pg_constraint con JOIN pg_class cl ON cl.oid = con.conrelid"
                            " JOIN pg_namespace n ON n.oid = cl.relnamespace"
                            " CROSS JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)"
                            " JOIN pg_attribute a ON a.attrelid = cl.oid AND a.attnum = k.attnum"
                            " WHERE n.nspname = 'app' AND con.contype = 'p'"
                            " AND cl.relname IN ('ticket_run_leases', 'graph_node_effects')"
                            " GROUP BY cl.relname"
                        )
                    )
                ).all()
            }
            fks = {
                (r[0], r[1])
                for r in (
                    await c.execute(
                        text(
                            "SELECT cl.relname, ref.relname FROM pg_constraint con"
                            " JOIN pg_class cl ON cl.oid = con.conrelid"
                            " JOIN pg_class ref ON ref.oid = con.confrelid"
                            " JOIN pg_namespace n ON n.oid = cl.relnamespace"
                            " WHERE n.nspname = 'app' AND con.contype = 'f'"
                            " AND cl.relname IN ('ticket_run_leases', 'graph_node_effects')"
                        )
                    )
                ).all()
            }
        assert pks == {
            "ticket_run_leases": ["ticket_id"],
            "graph_node_effects": ["message_id", "node", "seq"],
        }
        assert {
            ("ticket_run_leases", "tickets"),
            ("graph_node_effects", "messages"),
        } <= fks
    finally:
        await eng.dispose()


async def test_graph_node_effects_refuses_a_duplicate_effect() -> None:
    eng = worker_engine()
    try:
        async with rolled_back(eng) as c:
            _, mid = await _seed_ticket_and_message(c)
            ins = text(
                "INSERT INTO app.graph_node_effects (message_id, node, seq, update)"
                " VALUES (:m, 'classify', 0, '{}'::jsonb)"
            )
            await c.execute(ins, {"m": mid})
            sp = await c.begin_nested()
            with pytest.raises(DBAPIError, match="duplicate key|unique"):
                await c.execute(ins, {"m": mid})
            await sp.rollback()
    finally:
        await eng.dispose()


async def test_graph_node_effects_refuses_an_unknown_message() -> None:
    eng = worker_engine()
    try:
        async with rolled_back(eng) as c:
            with pytest.raises(DBAPIError, match="foreign key"):
                await c.execute(
                    text(
                        "INSERT INTO app.graph_node_effects (message_id, node, seq, update)"
                        " VALUES (:m, 'classify', 0, '{}'::jsonb)"
                    ),
                    {"m": uuid.uuid4()},
                )
    finally:
        await eng.dispose()


async def test_one_lease_per_ticket() -> None:
    eng = worker_engine()
    try:
        async with rolled_back(eng) as c:
            tid, mid = await _seed_ticket_and_message(c)
            ins = text(
                "INSERT INTO app.ticket_run_leases"
                " (ticket_id, message_id, holder, fence, expires_at, acquired_at)"
                " VALUES (:t, :m, 'w', 1, now(), now())"
            )
            await c.execute(ins, {"t": tid, "m": mid})
            sp = await c.begin_nested()
            with pytest.raises(DBAPIError, match="duplicate key|unique"):
                await c.execute(ins, {"t": tid, "m": mid})
            await sp.rollback()
    finally:
        await eng.dispose()


def test_orm_models_mirror_the_tables() -> None:
    models = importlib.import_module("common.tickets.models")
    lease = models.TicketRunLease.__table__
    effect = models.GraphNodeEffect.__table__
    assert (lease.schema, lease.name) == ("app", "ticket_run_leases")
    assert (effect.schema, effect.name) == ("app", "graph_node_effects")
    assert [c.name for c in lease.primary_key.columns] == ["ticket_id"]
    assert [c.name for c in effect.primary_key.columns] == ["message_id", "node", "seq"]
    for table in (lease, effect):
        for col in table.columns:
            if col.type.__class__.__name__ == "DateTime":
                assert col.type.timezone is True, col.name  # type: ignore[attr-defined]


def test_alembic_check_is_clean_with_the_checkpoint_tables_present() -> None:
    res = subprocess.run(
        ["uv", "run", "--frozen", "alembic", "check"],
        cwd=REPO, capture_output=True, text=True, timeout=180, check=False,
    )  # fmt: skip
    assert res.returncode == 0, res.stdout + res.stderr
