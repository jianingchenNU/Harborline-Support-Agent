# ruff: noqa: E501, S603, S607, S608, PT018
"""M5.4a (plan §2, §2.8, §11.3): migration 0006, the roles and their exact grants, the guard
triggers. Needs `make up` (pg-bootstrap creates `app_api`) and `make migrate` (revision 0006).

Owner decisions that bind these tests:
- Mandate 2026-12-19: "Signing key readable by the API only; worker/agent can neither mint nor
  approve."
- Ruling C (2026-12-18): lg_checkpoints is accessible by app_worker only.
- Ruling R6 (2026-12-20): every compose service's role is the one the tests exercise (the
  engines come from `fakes.m54a_pg`, which goes through `deployed.checked_url`).

T-MIG-1, T-ROLE-1 (full privilege snapshot + explicit negatives), T-ROLE-3 (guard triggers,
fired as `app_worker`, `app_api` and `app`), T-ROLE-4 (default privileges).
"""

from __future__ import annotations

import json
import subprocess
import uuid
from typing import Any

import pytest
from sqlalchemy import text

from fakes import m54a_pg as pg
from fakes.m54a_pg import (
    APPROVE,
    APPROVED_ACTIONS,
    REPO,
    add_request,
    add_ticket_message,
    add_user,
    allowed,
    refused,
    rolled_back,
)
from fakes.migration_db import MigrationDb

pytestmark = pytest.mark.integration

ALL = "*"
PRIVS = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
NEW_TABLES = (
    "users",
    "personal_access_tokens",
    "approval_requests",
    "approval_request_closures",
    "approval_decisions",
    "approval_tokens",
    "approval_sla_actions",
    "notifications",
    "outbound_messages",
    "ticket_takeovers",
    "pat_audit",
    "case_files",
    "ticket_watchers",
)
NEW_VIEWS = ("approval_status", "approval_tokens_ready")
WORKER_REQUEST_COLUMNS = tuple(c.strip() for c in pg.WORKER_REQUEST_COLUMNS.split(","))

WORKER_TICKET_UPDATE_REQUIRED = {
    "status", "status_reason", "escalated_to", "updated_at", "priority", "primary_intent",
    "buyer_id", "contact_id", "language", "flags", "autonomy_snapshot", "sla_due_at",
}  # fmt: skip
# plan §2.8, table by table. A missing table/privilege means: no privilege at all.
API: dict[str, dict[str, Any]] = {
    "tickets": {
        "SELECT": ALL,
        "INSERT": ALL,
        "UPDATE": ("assignee_id", "status", "status_reason", "updated_at"),
    },
    "messages": {"SELECT": ALL, "INSERT": ALL},
    "attachments": {"SELECT": ALL},
    "ticket_events": {"SELECT": ALL, "INSERT": ALL},
    "users": {"SELECT": ALL},
    "personal_access_tokens": {"SELECT": ALL},
    "approval_requests": {
        "SELECT": ALL,
        "UPDATE": (
            "status",
            "revision",
            "approved_actions",
            "approvers_required",
            "decided_at",
            "requested_by_user_id",
            "assigned_to",
        ),
    },
    "approval_request_closures": {"SELECT": ALL},
    "approval_status": {"SELECT": ALL},
    "approval_decisions": {"SELECT": ALL, "INSERT": ALL},
    "approval_tokens": {
        "INSERT": ALL,
        "DELETE": ALL,
        "SELECT": ("approval_id", "action_index", "jti", "expires_at"),
    },
    "approval_sla_actions": {"SELECT": ALL},
    "notifications": {"SELECT": ALL, "UPDATE": ("read_at",)},
    "outbound_messages": {"SELECT": ALL},
    "ticket_takeovers": {"SELECT": ALL, "INSERT": ALL},
    "pat_audit": {"SELECT": ALL, "INSERT": ALL},
    "case_files": {"SELECT": ALL},
    "ticket_watchers": {"SELECT": ALL},
    # M6.1 (migration 0008, m6-plan): drafts are versioned rows; a version is superseded by a
    # status update; the api writes a human's approved text as a new version
    "reply_drafts": {"SELECT": ALL, "INSERT": ALL, "UPDATE": ("status",)},
    # M7.B3 (migration 0013): console sessions, reply decisions, the source of a KB citation
    "user_sessions": {
        "SELECT": ALL,
        "INSERT": ALL,
        "UPDATE": ("last_seen_at", "ended_at", "end_reason"),
    },
    "reply_decisions": {"SELECT": ALL, "INSERT": ALL},
    "draft_suggestions": {  # 0014
        "SELECT": ALL,
        "INSERT": ALL,
        "UPDATE": ("status", "reason", "finished_at"),
    },
    "kb_documents": {"SELECT": ("doc_id", "version", "title")},
    "kb_chunks": {"SELECT": ("chunk_id", "section_path")},
}
WORKER: dict[str, dict[str, Any]] = {
    "tickets": {"SELECT": ALL, "INSERT": ALL, "UPDATE": tuple(WORKER_TICKET_UPDATE_REQUIRED)},
    "messages": {"SELECT": ALL, "INSERT": ALL, "UPDATE": ALL},
    "attachments": {"SELECT": ALL, "INSERT": ALL, "UPDATE": ALL},
    "ticket_events": {"SELECT": ALL, "INSERT": ALL},
    "ticket_run_leases": {"SELECT": ALL, "INSERT": ALL, "UPDATE": ALL, "DELETE": ALL},
    "graph_node_effects": {"SELECT": ALL, "INSERT": ALL},
    "kb_documents": {"SELECT": ALL},
    "kb_chunks": {"SELECT": ALL},
    "users": {"SELECT": ("id", "roles", "active")},
    "approval_requests": {
        "SELECT": ALL,
        "INSERT": WORKER_REQUEST_COLUMNS,
        "UPDATE": ("assigned_to",),
    },
    "approval_request_closures": {"SELECT": ALL, "INSERT": ("approval_id", "status", "reason")},
    "approval_status": {"SELECT": ALL},
    "approval_decisions": {"SELECT": ALL},
    "approval_tokens_ready": {"SELECT": ALL},
    "approval_sla_actions": {"SELECT": ALL, "INSERT": ALL},
    "notifications": {"SELECT": ALL, "INSERT": ALL},
    "outbound_messages": {
        "SELECT": ALL,
        "INSERT": ALL,
        "UPDATE": ("status", "claimed_at", "sent_at"),
    },
    "ticket_takeovers": {"SELECT": ALL},
    "case_files": {"SELECT": ALL, "INSERT": ALL},
    "ticket_watchers": {"SELECT": ALL, "INSERT": ALL},
    "reply_drafts": {"SELECT": ALL, "INSERT": ALL, "UPDATE": ("status", "findings")},  # 0008, 0009
    "reply_decisions": {"SELECT": ALL},  # 0013
    "draft_suggestions": {  # 0014
        "SELECT": ALL,
        "UPDATE": (
            "status",
            "reason",
            "language",
            "body_text",
            "findings",
            "facts",
            "finished_at",
        ),
    },
}
MCP_APP: dict[str, dict[str, Any]] = {"ticket_photo_evidence": {"SELECT": ALL}}
SPECS = {"app_api": API, "app_worker": WORKER, "mcp_app": MCP_APP}
WORKER_TICKET_UPDATE_FORBIDDEN = {"id", "ticket_no", "created_at", "assignee_id"}


async def _relations(conn: Any) -> dict[str, list[str]]:
    rows = (
        await conn.execute(
            text(
                "SELECT c.relname, a.attname FROM pg_class c"
                " JOIN pg_namespace n ON n.oid = c.relnamespace"
                " JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped"
                " WHERE n.nspname = 'app' AND c.relkind IN ('r', 'v', 'p') ORDER BY 1, a.attnum"
            )
        )
    ).all()
    out: dict[str, list[str]] = {}
    for rel, col in rows:
        out.setdefault(rel, []).append(col)
    return out


# --- T-MIG-1 ----------------------------------------------------------------------------------
def _alembic(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["uv", "run", "--frozen", "alembic", *args],
        cwd=REPO, capture_output=True, text=True, timeout=300, check=False,
    )  # fmt: skip


def test_t_mig_1_the_database_is_at_revision_0011_and_alembic_check_is_clean() -> None:
    """Head is 0011 (M6.5a: notifications kind `handoff`; no new column, table or grant). 0010 was (M6.3: one claim per reply draft, notifications kind `human_requested`; no new
    column or grant). 0009 was M6.2b: reply_drafts.findings; the worker may update `status` and `findings`.
    0008 was M6.1 (was 0007, M6.1: app.reply_drafts, outbound_messages kind 'reply' and
    draft_id). 0007 was m5b-plan §2.5 + agent decision, a replacement key after an invalidation
    (approval_decisions.replaces_decision_id; no new table)."""
    cur = _alembic("current")
    assert "0014 (head)" in cur.stdout + cur.stderr, cur.stdout + cur.stderr
    check = _alembic("check")
    assert check.returncode == 0, check.stdout + check.stderr


def test_t_mig_1_migration_0006_goes_down_and_up_again(migration_db: MigrationDb) -> None:
    """The original round trip (M5.4a), as it was before M6.5, run on its OWN database,
    `fakes.migration_db` (owner ruling 2026-12-21: a downgrade deletes real rows, so it
    never runs on the dev database): upgrade head, `alembic check` clean, downgrade to 0005
    (exit 0; `users` and `pat_audit` gone), upgrade head (exit 0; `users` back), check clean."""
    up0 = migration_db.alembic("upgrade", "head")
    assert up0.returncode == 0, up0.stdout + up0.stderr
    assert migration_db.alembic("check").returncode == 0
    try:
        down = migration_db.alembic("downgrade", "0005")
        assert down.returncode == 0, down.stdout + down.stderr
        gone = migration_db.scalar(
            "SELECT to_regclass('app.users') IS NULL AND to_regclass('app.pat_audit') IS NULL"
        )
        assert gone is True  # the original: (to_regclass users, pat_audit) == (None, None)
    finally:
        up = migration_db.alembic("upgrade", "head")
    assert up.returncode == 0, up.stdout + up.stderr
    assert migration_db.scalar("SELECT to_regclass('app.users') IS NOT NULL") is True
    check = migration_db.alembic("check")
    assert check.returncode == 0, check.stdout + check.stderr


# --- T-ROLE-1 ---------------------------------------------------------------------------------
async def test_t_role_1_every_new_table_and_view_exists_in_schema_app() -> None:
    async with rolled_back("owner") as c:
        rels = await _relations(c)
    assert set(NEW_TABLES + NEW_VIEWS) <= set(rels), set(NEW_TABLES + NEW_VIEWS) - set(rels)
    assert set(WORKER_REQUEST_COLUMNS) <= set(rels["approval_requests"])
    assert {"status", "revision", "approved_actions", "decided_at", "requested_by_user_id"} <= set(
        rels["approval_requests"]
    )
    assert "escalated_to" in rels["tickets"]
    assert "sweep_count" in rels["messages"]


@pytest.mark.parametrize("role", ["app_api", "app_worker", "mcp_app"])
async def test_t_role_1_full_privilege_snapshot(role: str) -> None:
    """Every relation of schema app, every column, every privilege equals the plan §2.8 table;
    an extra grant fails as well as a missing one."""
    spec = SPECS[role]
    problems: list[str] = []
    async with rolled_back("owner") as c:
        rels = await _relations(c)
        for rel, columns in rels.items():
            want = spec.get(rel, {})
            for priv in PRIVS:
                expected = want.get(priv)
                table_has = (
                    await c.execute(
                        text("SELECT has_table_privilege(:r, :t, :p)"),
                        {"r": role, "t": f"app.{rel}", "p": priv},
                    )
                ).scalar()
                if table_has != (expected == ALL):
                    problems.append(
                        f"{role} {priv} on {rel}: table-level {table_has}, expected {expected == ALL}"
                    )
                if priv not in ("SELECT", "INSERT", "UPDATE", "REFERENCES"):
                    continue
                for col in columns:
                    has = (
                        await c.execute(
                            text("SELECT has_column_privilege(:r, :t, :c, :p)"),
                            {"r": role, "t": f"app.{rel}", "c": col, "p": priv},
                        )
                    ).scalar()
                    want_col = expected == ALL or (expected is not None and col in expected)
                    if priv == "REFERENCES":
                        want_col = False
                    if has != want_col:
                        problems.append(
                            f"{role} {priv}({col}) on {rel}: {has}, expected {want_col}"
                        )
    assert not problems, problems


async def test_t_role_1_the_worker_can_update_the_tickets_columns_it_writes_but_not_the_assignee() -> (
    None
):
    async with rolled_back("owner") as c:
        rels = await _relations(c)
        allowed_cols = {
            col
            for col in rels["tickets"]
            if (
                await c.execute(
                    text("SELECT has_column_privilege('app_worker', 'app.tickets', :c, 'UPDATE')"),
                    {"c": col},
                )
            ).scalar()
        }
        table_update = (
            await c.execute(
                text("SELECT has_table_privilege('app_worker', 'app.tickets', 'UPDATE')")
            )
        ).scalar()
    assert not table_update, "the 0005 table-level UPDATE must be revoked first (PG1; N-R2-2)"
    assert allowed_cols >= WORKER_TICKET_UPDATE_REQUIRED, (
        WORKER_TICKET_UPDATE_REQUIRED - allowed_cols
    )
    assert not (WORKER_TICKET_UPDATE_FORBIDDEN & allowed_cols), (
        WORKER_TICKET_UPDATE_FORBIDDEN & allowed_cols
    )


async def test_t_role_1_sequences() -> None:
    async with rolled_back("owner") as c:
        for role in ("app_api", "app_worker"):
            for seq in ("ticket_no_seq", "ticket_events_id_seq"):
                for priv in ("USAGE", "SELECT"):
                    ok = (
                        await c.execute(
                            text("SELECT has_sequence_privilege(:r, :s, :p)"),
                            {"r": role, "s": f"app.{seq}", "p": priv},
                        )
                    ).scalar()
                    assert ok, (role, seq, priv)
                assert not (
                    await c.execute(
                        text("SELECT has_sequence_privilege(:r, :s, 'UPDATE')"),
                        {"r": role, "s": f"app.{seq}"},
                    )
                ).scalar()


async def test_t_role_1_explicit_negatives() -> None:
    """The mandate: the worker can neither mint nor approve; the API cannot read tokens."""
    async with rolled_back("owner") as c:

        async def col(role: str, table: str, column: str, priv: str) -> bool:
            return bool(
                (
                    await c.execute(
                        text("SELECT has_column_privilege(:r, :t, :c, :p)"),
                        {"r": role, "t": f"app.{table}", "c": column, "p": priv},
                    )
                ).scalar()
            )

        async def tbl(role: str, table: str, priv: str) -> bool:
            return bool(
                (
                    await c.execute(
                        text("SELECT has_table_privilege(:r, :t, :p)"),
                        {"r": role, "t": table, "p": priv},
                    )
                ).scalar()
            )

        for column in pg.API_ONLY_REQUEST_COLUMNS:
            assert not await col("app_worker", "approval_requests", column, "INSERT"), column
            assert not await col("app_worker", "approval_requests", column, "UPDATE"), column
        assert not await col("app_worker", "approval_requests", "approvers_required", "UPDATE")
        assert not await tbl("app_worker", "app.approval_decisions", "INSERT")
        assert not await tbl("app_worker", "app.approval_tokens", "SELECT")
        assert not await col("app_worker", "approval_tokens", "token", "SELECT")
        assert await tbl("app_worker", "app.approval_tokens_ready", "SELECT")
        for table in ("personal_access_tokens", "pat_audit"):
            for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                assert not await tbl("app_worker", f"app.{table}", priv), (table, priv)
        assert not await col("app_worker", "tickets", "assignee_id", "UPDATE")
        assert not await col("app_api", "approval_tokens", "token", "SELECT")
        assert not await col("app_api", "approval_tokens", "token", "UPDATE")
        for role in ("app_api", "mcp_app"):
            assert not (
                await c.execute(
                    text("SELECT has_schema_privilege(:r, 'lg_checkpoints', 'USAGE')"), {"r": role}
                )
            ).scalar(), f"{role} must have no access to lg_checkpoints (ruling C)"
        assert (
            await c.execute(
                text("SELECT has_schema_privilege('app_worker', 'lg_checkpoints', 'USAGE')")
            )
        ).scalar()
        owner = (
            await c.execute(
                text(
                    "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'lg_checkpoints'"
                )
            )
        ).scalar()
        assert owner == "app_worker"


async def test_t_role_1_app_api_is_a_plain_runtime_role() -> None:
    async with rolled_back("owner") as c:
        row = (
            await c.execute(
                text(
                    "SELECT rolsuper, rolcreatedb, rolcreaterole, rolcanlogin, rolbypassrls"
                    " FROM pg_roles WHERE rolname = 'app_api'"
                )
            )
        ).one_or_none()
        assert row is not None, "role app_api is missing: pg-bootstrap must create it (make up)"
        assert tuple(row) == (False, False, False, True, False)
        assert not (
            await c.execute(text("SELECT has_schema_privilege('app_api', 'public', 'CREATE')"))
        ).scalar()
        assert not (
            await c.execute(text("SELECT has_schema_privilege('app_api', 'app', 'CREATE')"))
        ).scalar()
        owned = (
            await c.execute(
                text(
                    "SELECT count(*) FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner"
                    " WHERE r.rolname = 'app_api'"
                )
            )
        ).scalar()
        assert owned == 0


async def test_t_role_1_the_token_column_has_no_index_constraint_or_key() -> None:
    """R-4f: a unique violation's DETAIL would echo the token."""
    async with rolled_back("owner") as c:
        idx = (
            await c.execute(
                text(
                    "SELECT count(*) FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid"
                    " AND a.attnum = ANY (i.indkey) WHERE i.indrelid = 'app.approval_tokens'::regclass"
                    " AND a.attname = 'token'"
                )
            )
        ).scalar()
        con = (
            await c.execute(
                text(
                    "SELECT count(*) FROM pg_constraint k JOIN pg_attribute a ON a.attrelid = k.conrelid"
                    " AND a.attnum = ANY (k.conkey) WHERE k.conrelid = 'app.approval_tokens'::regclass"
                    " AND a.attname = 'token' AND k.contype <> 'n'"
                )
            )
        ).scalar()
        assert idx == 0, "no index (incl. primary key or unique) may cover approval_tokens.token"
        assert con == 0, (
            "no check, unique or foreign key constraint may cover approval_tokens.token"
        )


async def test_the_token_view_shows_only_approved_unexpired_unclosed_rows() -> None:
    async with rolled_back("owner") as c:
        ticket_id, message_id = await add_ticket_message(c)
        _, message_b = await add_ticket_message(c)
        _, message_c = await add_ticket_message(c)
        pending = await add_request(c, ticket_id, message_id)
        approved = await add_request(c, ticket_id, message_b)
        closed = await add_request(c, ticket_id, message_c)
        for rid in (approved, closed):
            await c.execute(text(APPROVE), {"id": rid, "aa": APPROVED_ACTIONS})
        await c.execute(
            text(
                "INSERT INTO app.approval_request_closures (approval_id, status, reason)"
                " VALUES (:id, 'voided', 'version_changed')"
            ),
            {"id": closed},
        )
        rows = {
            "pending": (pending, 0, "now() + interval '10 minutes'"),
            "ok": (approved, 0, "now() + interval '10 minutes'"),
            "expired": (approved, 1, "now() - interval '1 minute'"),
            "closed": (closed, 0, "now() + interval '10 minutes'"),
        }
        for name, (rid, idx, exp) in rows.items():
            await c.execute(
                text(
                    "INSERT INTO app.approval_tokens (approval_id, action_index, jti, token,"
                    f" expires_at, created_at) VALUES (:a, :i, :j, :t, {exp}, now())"
                ),
                {"a": rid, "i": idx, "j": uuid.uuid4(), "t": f"tok-{name}"},
            )
        seen = {
            r[0]
            for r in (await c.execute(text("SELECT token FROM app.approval_tokens_ready"))).all()
        }
    assert seen == {"tok-ok"}


# --- T-ROLE-3: grants as seen by running statements ---------------------------------------------
@pytest.mark.parametrize("column", pg.API_ONLY_REQUEST_COLUMNS)
async def test_t_role_3_worker_insert_naming_an_api_column_is_a_privilege_error(
    column: str,
) -> None:
    async with rolled_back("worker") as c:
        ticket_id, message_id = await add_ticket_message(c)
        params = pg.request_params(ticket_id, message_id)
        values = {
            "status": "'approved'", "revision": "1", "approved_actions": "'[]'::jsonb",
            "decided_at": "now()", "requested_by_user_id": "NULL",
        }  # fmt: skip
        sql = (
            f"INSERT INTO app.approval_requests ({pg.WORKER_REQUEST_COLUMNS}, {column}) VALUES (:id,"
            " :ticket_id, :message_id, :round, :thread_id, :checkpoint_ns, :node, :buyer_id,"
            " CAST(:actions AS jsonb), CAST(:verdicts AS jsonb), CAST(:policy_facts AS jsonb),"
            " :approvers_required, :tier, :sla_business_hours, :requested_at, :remind_at, :due_at,"
            f" :assigned_to, {values[column]})"
        )
        message = await refused(c, sql, **params)
        assert "permission denied" in message.lower() or "insufficient" in message.lower(), message


async def test_t_role_3_worker_insert_of_a_fresh_request_works_and_takes_the_defaults() -> None:
    async with rolled_back("worker") as c:
        ticket_id, message_id = await add_ticket_message(c)
        rid = await add_request(c, ticket_id, message_id)
        row = (
            await c.execute(
                text(
                    "SELECT status, revision, approved_actions, decided_at, requested_by_user_id"
                    " FROM app.approval_requests WHERE id = :id"
                ),
                {"id": rid},
            )
        ).one()
        assert tuple(row) == ("awaiting_approval", 1, None, None, None)


async def test_t_role_3_the_owner_cannot_insert_an_approved_row_either() -> None:
    """B2: the insert guard gives every inserter the same row shape."""
    async with rolled_back("owner") as c:
        ticket_id, message_id = await add_ticket_message(c)
        params = pg.request_params(ticket_id, message_id)
        base = pg.INSERT_REQUEST.replace(
            f"({pg.WORKER_REQUEST_COLUMNS})", f"({pg.WORKER_REQUEST_COLUMNS}, {{extra}})"
        ).replace(":assigned_to)", ":assigned_to, {value})")
        user = await add_user(c)
        for extra, value in (
            ("status, approved_actions, decided_at", "'approved', '[]'::jsonb, now()"),
            ("revision", "2"),
            ("approved_actions", "'[]'::jsonb"),
            ("decided_at", "now()"),
            ("requested_by_user_id", f"'{user}'"),
        ):
            await refused(c, base.format(extra=extra, value=value), **params)


async def test_t_role_3_api_cannot_insert_requests() -> None:
    async with rolled_back("api") as c:
        ticket_id, message_id = await add_ticket_message(c)
        message = await refused(c, pg.INSERT_REQUEST, **pg.request_params(ticket_id, message_id))
        assert "permission denied" in message.lower()


UPDATES = [
    ("status backwards", "approved", "UPDATE app.approval_requests SET status = 'awaiting_approval' WHERE id = :id"),
    ("rejected to approved", "rejected", "UPDATE app.approval_requests SET status = 'approved', approved_actions = '[]'::jsonb, decided_at = now() WHERE id = :id"),
    ("taken_over to approved", "taken_over", "UPDATE app.approval_requests SET status = 'approved', approved_actions = '[]'::jsonb, decided_at = now() WHERE id = :id"),
    ("approved without approved_actions", "pending", "UPDATE app.approval_requests SET status = 'approved', decided_at = now() WHERE id = :id"),
    ("approved without decided_at", "pending", "UPDATE app.approval_requests SET status = 'approved', approved_actions = '[]'::jsonb WHERE id = :id"),
    ("revision + 2", "pending", "UPDATE app.approval_requests SET revision = 3, approved_actions = '[]'::jsonb WHERE id = :id"),
    ("revision + 1 without approved_actions", "pending", "UPDATE app.approval_requests SET revision = 2 WHERE id = :id"),
    ("revision change after approved", "approved", "UPDATE app.approval_requests SET revision = 2, approved_actions = '[]'::jsonb WHERE id = :id"),
    ("approvers_required narrowed", "wide", "UPDATE app.approval_requests SET approvers_required = ARRAY['supervisor'] WHERE id = :id"),
    ("worker column tier", "pending", "UPDATE app.approval_requests SET tier = 'R1' WHERE id = :id"),
    ("worker column actions", "pending", "UPDATE app.approval_requests SET actions = '[]'::jsonb WHERE id = :id"),
    ("worker column thread_id", "pending", "UPDATE app.approval_requests SET thread_id = 'other' WHERE id = :id"),
    ("assigned_to after approved", "approved", "UPDATE app.approval_requests SET assigned_to = 'pool:finance' WHERE id = :id"),
    ("requested_by_user_id without takeover status", "approved", "UPDATE app.approval_requests SET requested_by_user_id = (SELECT id FROM app.users LIMIT 1) WHERE id = :id"),
]  # fmt: skip


async def _request_in_state(c: Any, state: str) -> uuid.UUID:
    ticket_id, message_id = await add_ticket_message(c)
    rid = await add_request(
        c, ticket_id, message_id,
        approvers_required=["supervisor", "finance"] if state == "wide" else ["supervisor"],
    )  # fmt: skip
    await add_user(c)
    if state in ("approved",):
        await c.execute(text(APPROVE), {"id": rid, "aa": APPROVED_ACTIONS})
    elif state == "rejected":
        await c.execute(
            text(
                "UPDATE app.approval_requests SET status = 'rejected', decided_at = now() WHERE id = :id"
            ),
            {"id": rid},
        )
    elif state == "taken_over":
        user = await add_user(c)
        await c.execute(
            text(
                "UPDATE app.approval_requests SET status = 'taken_over', decided_at = now(),"
                " requested_by_user_id = :u WHERE id = :id"
            ),
            {"id": rid, "u": user},
        )
    return rid


@pytest.mark.parametrize(("name", "state", "sql"), UPDATES, ids=[u[0] for u in UPDATES])
async def test_t_role_3_forbidden_updates_are_refused_for_the_owner(
    name: str, state: str, sql: str
) -> None:
    async with rolled_back("owner") as c:
        rid = await _request_in_state(c, state)
        await refused(c, sql, id=rid)


async def test_t_role_3_legal_updates_pass_as_the_owner() -> None:
    async with rolled_back("owner") as c:
        rid = await _request_in_state(c, "pending")
        await allowed(
            c, "UPDATE app.approval_requests SET assigned_to = 'user:x' WHERE id = :id", id=rid
        )
        await allowed(
            c,
            "UPDATE app.approval_requests SET approvers_required = ARRAY['supervisor', 'finance'] WHERE id = :id",
            id=rid,
        )
        await allowed(
            c,
            "UPDATE app.approval_requests SET revision = 2, approved_actions = '[]'::jsonb WHERE id = :id",
            id=rid,
        )
        await allowed(c, APPROVE, id=rid, aa=APPROVED_ACTIONS)
        row = (
            await c.execute(
                text("SELECT status, revision FROM app.approval_requests WHERE id = :id"),
                {"id": rid},
            )
        ).one()
        assert tuple(row) == ("approved", 2)


@pytest.mark.parametrize("target", ["rejected", "taken_over"])
async def test_t_role_3_legal_terminal_transitions_including_the_takeover_single_update(
    target: str,
) -> None:
    async with rolled_back("owner") as c:
        rid = await _request_in_state(c, "pending")
        user = await add_user(c)
        if (
            target == "taken_over"
        ):  # N-R2-5: status, requested_by_user_id and decided_at in ONE update
            await allowed(
                c,
                "UPDATE app.approval_requests SET status = 'taken_over', requested_by_user_id = :u,"
                " decided_at = now() WHERE id = :id",
                id=rid, u=user,
            )  # fmt: skip
        else:
            await allowed(
                c,
                "UPDATE app.approval_requests SET status = 'rejected', decided_at = now() WHERE id = :id",
                id=rid,
            )
        assert (
            await c.execute(
                text("SELECT status FROM app.approval_requests WHERE id = :id"), {"id": rid}
            )
        ).scalar() == target


@pytest.fixture(scope="module")
def committed() -> dict[str, Any]:
    return pg.committed_fixture()


async def test_t_role_3_api_may_decide_but_not_touch_worker_columns(
    committed: dict[str, Any],
) -> None:
    async with rolled_back("api") as c:
        await allowed(c, APPROVE, id=committed["pending"], aa=APPROVED_ACTIONS)
        message = await refused(
            c,
            "UPDATE app.approval_requests SET tier = 'R1' WHERE id = :id",
            id=committed["pending"],
        )
        assert "permission denied" in message.lower()
        await refused(
            c,
            "UPDATE app.approval_requests SET approvers_required = ARRAY['supervisor'] WHERE id = :id",
            id=committed["approved"],
        )  # narrowing is refused by the guard even for the role that may widen


async def test_t_role_3_worker_may_reassign_but_not_decide_or_widen(
    committed: dict[str, Any],
) -> None:
    async with rolled_back("worker") as c:
        await allowed(
            c, "UPDATE app.approval_requests SET assigned_to = 'pool:finance' WHERE id = :id",
            id=committed["pending"],
        )  # fmt: skip
        for sql in (
            APPROVE.replace(":aa", "'[]'"),
            "UPDATE app.approval_requests SET status = 'rejected' WHERE id = :id",
            "UPDATE app.approval_requests SET approvers_required = ARRAY['supervisor', 'finance'] WHERE id = :id",
            "UPDATE app.approval_requests SET revision = 2 WHERE id = :id",
        ):
            message = await refused(
                c, sql, id=committed["pending"], **({"aa": "[]"} if ":aa" in sql else {})
            )
            assert "permission denied" in message.lower(), sql


async def test_t_role_3_worker_cannot_update_the_ticket_assignee(committed: dict[str, Any]) -> None:
    async with rolled_back("worker") as c:
        message = await refused(
            c,
            "UPDATE app.tickets SET assignee_id = 'user:x' WHERE id = :id",
            id=committed["ticket_id"],
        )
        assert "permission denied" in message.lower()
        await allowed(
            c, "UPDATE app.tickets SET status_reason = 'm54a', updated_at = now() WHERE id = :id",
            id=committed["ticket_id"],
        )  # fmt: skip
    async with rolled_back("api") as c:
        await allowed(
            c, "UPDATE app.tickets SET assignee_id = 'user:x', updated_at = now() WHERE id = :id",
            id=committed["ticket_id"],
        )  # fmt: skip


# closures ---------------------------------------------------------------------------------------
CLOSE = (
    "INSERT INTO app.approval_request_closures (approval_id, status, reason) VALUES (:id, :s, :r)"
)


async def test_t_role_3_closure_trigger_owner_cases() -> None:
    async with rolled_back("owner") as c:
        pending = await _request_in_state(c, "pending")
        await refused(c, CLOSE, id=pending, s="voided", r="version_changed")  # not decided yet
        approved = await _request_in_state(c, "approved")
        await refused(c, CLOSE, id=approved, s="consumed", r="version_changed")
        await refused(c, CLOSE, id=approved, s="voided", r="not_a_reason")
        await allowed(c, CLOSE, id=approved, s="consumed", r="all_actions_executed")
        await refused(
            c, CLOSE, id=approved, s="voided", r="version_changed"
        )  # one closure per request
        for sql in (
            "UPDATE app.approval_request_closures SET reason = 'token_spent' WHERE approval_id = :id",
            "DELETE FROM app.approval_request_closures WHERE approval_id = :id",
            "TRUNCATE app.approval_request_closures",
        ):
            await refused(c, sql, id=approved)


async def test_t_role_3_worker_closes_an_approved_request_only(committed: dict[str, Any]) -> None:
    async with rolled_back("worker") as c:
        await allowed(c, CLOSE, id=committed["approved"], s="voided", r="version_changed")
        await refused(c, CLOSE, id=committed["pending"], s="voided", r="version_changed")
        message = await refused(
            c,
            "INSERT INTO app.approval_request_closures (approval_id, status, reason, at)"
            " VALUES (:id, 'voided', 'version_changed', now())",
            id=committed["approved"],
        )
        assert "permission denied" in message.lower()
    async with rolled_back("api") as c:
        message = await refused(c, CLOSE, id=committed["approved"], s="voided", r="version_changed")
        assert "permission denied" in message.lower()


# decisions --------------------------------------------------------------------------------------
DECIDE = (
    "INSERT INTO app.approval_decisions (id, approval_id, revision, user_id, decision, role_key,"
    " pat_id, comment, at) VALUES (gen_random_uuid(), :a, 1, :u, :d, :k, :p, '', now())"
)


async def test_t_role_3_decisions_api_inserts_worker_cannot_and_nothing_updates(
    committed: dict[str, Any],
) -> None:
    args = {"a": committed["approved"], "u": committed["user_id"], "p": committed["pat_id"]}
    async with rolled_back("api") as c:
        await allowed(c, DECIDE, d="approve", k="supervisor", **args)
        await refused(
            c, DECIDE, d="approve", k="supervisor", **args
        )  # one key per role per revision
        await refused(c, DECIDE, d="approve", k="finance", **args)  # one key per user per revision
        await refused(c, DECIDE, d="maybe", k=None, **args)
        for sql in (
            "UPDATE app.approval_decisions SET comment = 'x'",
            "DELETE FROM app.approval_decisions",
            "TRUNCATE app.approval_decisions",
        ):
            await refused(c, sql)
    async with rolled_back("worker") as c:
        message = await refused(c, DECIDE, d="approve", k="supervisor", **args)
        assert "permission denied" in message.lower()
    async with rolled_back("owner") as c:
        await allowed(c, DECIDE, d="approve", k="supervisor", **args)
        for sql in (
            "UPDATE app.approval_decisions SET comment = 'x'",
            "DELETE FROM app.approval_decisions",
            "TRUNCATE app.approval_decisions",
        ):
            await refused(c, sql)


# tokens: who may read what -----------------------------------------------------------------------
async def test_t_role_3_api_writes_and_purges_token_rows_but_never_reads_the_token(
    committed: dict[str, Any],
) -> None:
    ins = (
        "INSERT INTO app.approval_tokens (approval_id, action_index, jti, token, expires_at, created_at)"
        " VALUES (:a, 0, :j, 'tok', now() + interval '15 minutes', now())"
    )
    async with rolled_back("api") as c:
        await allowed(c, ins, a=committed["approved"], j=uuid.uuid4())
        await allowed(
            c, "SELECT approval_id, action_index, jti, expires_at FROM app.approval_tokens"
        )
        for sql in (
            "SELECT token FROM app.approval_tokens",
            "SELECT * FROM app.approval_tokens",
            "DELETE FROM app.approval_tokens WHERE token = 'tok'",
        ):
            message = await refused(c, sql)
            assert "permission denied" in message.lower(), sql
        await allowed(c, "DELETE FROM app.approval_tokens WHERE expires_at < now()")
        await allowed(
            c, "DELETE FROM app.approval_tokens WHERE approval_id = :a", a=committed["approved"]
        )
    async with rolled_back("worker") as c:
        for sql in (
            "SELECT token FROM app.approval_tokens",
            "SELECT approval_id FROM app.approval_tokens",
        ):
            message = await refused(c, sql)
            assert "permission denied" in message.lower(), sql
        await allowed(c, "SELECT approval_id, action_index, token FROM app.approval_tokens_ready")
        message = await refused(c, ins, a=committed["approved"], j=uuid.uuid4())
        assert "permission denied" in message.lower()


async def test_t_role_3_the_worker_has_no_access_to_personal_access_tokens(
    committed: dict[str, Any],
) -> None:
    async with rolled_back("worker") as c:
        for sql in (
            "SELECT 1 FROM app.personal_access_tokens",
            "SELECT token_sha256 FROM app.personal_access_tokens",
            "SELECT 1 FROM app.pat_audit",
            "SELECT email FROM app.users",
        ):
            message = await refused(c, sql)
            assert "permission denied" in message.lower(), sql
        await allowed(c, "SELECT id, roles, active FROM app.users")
    async with rolled_back("api") as c:
        await allowed(
            c,
            "SELECT token_sha256 FROM app.personal_access_tokens WHERE id = :p",
            p=committed["pat_id"],
        )
        for sql in (
            "UPDATE app.personal_access_tokens SET revoked_at = now()",
            "DELETE FROM app.personal_access_tokens",
            "UPDATE app.users SET roles = ARRAY['admin']",
        ):
            message = await refused(c, sql)
            assert "permission denied" in message.lower(), sql


# pat_audit --------------------------------------------------------------------------------------
AUDIT = (
    "INSERT INTO app.pat_audit (pat_id, user_id, action, actor, at)"
    " VALUES (:p, :u, :a, 'api', now())"
)
AUDIT_ONCE = (
    "INSERT INTO app.pat_audit (pat_id, user_id, action, actor, at) VALUES (:p, :u, 'expired_on_use',"
    " 'api', now()) ON CONFLICT (pat_id) WHERE action = 'expired_on_use' DO NOTHING"
)


async def test_t_role_3_pat_audit_api_may_only_insert_expired_on_use_once_per_pat(
    committed: dict[str, Any],
) -> None:
    args = {"p": committed["pat_id"], "u": committed["user_id"]}
    async with rolled_back("api") as c:
        for action in ("issued", "revoked"):
            await refused(c, AUDIT, a=action, **args)
        first = await allowed(c, AUDIT_ONCE, **args)
        second = await allowed(c, AUDIT_ONCE, **args)  # no row, no error
        assert (first.rowcount, second.rowcount) == (1, 0)
        for sql in (
            "UPDATE app.pat_audit SET actor = 'x'",
            "DELETE FROM app.pat_audit",
            "TRUNCATE app.pat_audit",
        ):
            await refused(c, sql)
    async with rolled_back("owner") as c:  # the CLI side
        await allowed(c, AUDIT, a="issued", **args)
        await allowed(c, AUDIT, a="revoked", **args)
        for sql in (
            "UPDATE app.pat_audit SET actor = 'x'",
            "DELETE FROM app.pat_audit",
            "TRUNCATE app.pat_audit",
        ):
            await refused(c, sql)


async def test_t_role_3_ticket_takeovers_are_append_only(committed: dict[str, Any]) -> None:
    ins = "INSERT INTO app.ticket_takeovers (id, ticket_id, user_id, at) VALUES (gen_random_uuid(), :t, :u, now())"
    args = {"t": committed["ticket_id"], "u": committed["user_id"]}
    async with rolled_back("api") as c:
        await allowed(c, ins, **args)
        for sql in (
            "UPDATE app.ticket_takeovers SET at = now()",
            "DELETE FROM app.ticket_takeovers",
            "TRUNCATE app.ticket_takeovers",
        ):
            await refused(c, sql)
    async with rolled_back("worker") as c:
        await allowed(c, "SELECT count(*) FROM app.ticket_takeovers")
        await refused(c, ins, **args)


# users and PAT constraints ---------------------------------------------------------------------------
async def test_users_and_pat_constraints() -> None:
    async with rolled_back("owner") as c:
        user = await add_user(c)
        for roles in ([], ["nobody"], ["supervisor", "ceo"]):
            await refused(
                c,
                "INSERT INTO app.users (id, email, name, roles) VALUES (gen_random_uuid(), :e, 'x', :r)",
                e=f"c-{uuid.uuid4().hex[:8]}@m54a.test", r=roles,
            )  # fmt: skip
        await refused(
            c,
            "INSERT INTO app.users (id, email, name, roles) VALUES (gen_random_uuid(), 'UPPER@m54a.test', 'x', ARRAY['admin'])",
        )
        _, token = await pg.add_pat(c, user)
        from datetime import UTC, datetime, timedelta

        now = datetime.now(UTC)
        await refused(  # expiry beyond 30 days
            c,
            "INSERT INTO app.personal_access_tokens (id, user_id, token_sha256, label, created_at, expires_at)"
            " VALUES (gen_random_uuid(), :u, :d, 'x', :c, :e)",
            u=user, d=pg.digest(pg.new_token()), c=now, e=now + timedelta(days=31),
        )  # fmt: skip
        await refused(  # the digest is unique
            c,
            "INSERT INTO app.personal_access_tokens (id, user_id, token_sha256, label, created_at, expires_at)"
            " VALUES (gen_random_uuid(), :u, :d, 'x', :c, :e)",
            u=user, d=pg.digest(token), c=now, e=now + timedelta(days=1),
        )  # fmt: skip
        stored = (
            await c.execute(
                text("SELECT token_sha256 FROM app.personal_access_tokens WHERE user_id = :u"),
                {"u": user},
            )
        ).scalar()
        assert stored == pg.digest(token) and token not in json.dumps(stored)


# --- T-ROLE-4 ---------------------------------------------------------------------------------
async def test_t_role_4_a_table_created_by_app_after_0006_grants_nothing_to_app_worker() -> None:
    async with rolled_back("owner") as c:
        await c.execute(text("CREATE TABLE app.t54a_scratch (id int)"))
        await c.execute(text("CREATE SEQUENCE app.t54a_scratch_seq"))
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert not (
                await c.execute(
                    text("SELECT has_table_privilege('app_worker', 'app.t54a_scratch', :p)"),
                    {"p": priv},
                )
            ).scalar(), priv
        assert not (
            await c.execute(
                text("SELECT has_sequence_privilege('app_worker', 'app.t54a_scratch_seq', 'USAGE')")
            )
        ).scalar()
        entries = (
            await c.execute(
                text(
                    "SELECT count(*) FROM pg_default_acl WHERE defaclacl::text LIKE '%app_worker=%'"
                )
            )
        ).scalar()
        assert entries == 0, "pg_default_acl must hold no entry for app_worker (R-4d)"
