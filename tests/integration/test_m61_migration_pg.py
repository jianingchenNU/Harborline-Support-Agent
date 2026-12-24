# ruff: noqa: E501, PT018
# ruff: noqa: S603, S607, PT018
"""M6.1 migration 0008: `app.reply_drafts`, `outbound_messages.kind` 'reply' and `draft_id`.

Owner ruling (m6-plan "Migration 0008"): "`app.reply_drafts`, plus `outbound_messages.kind
'reply'` and `draft_id`, with grants." The task: "(ticket, run/message, version, language,
paragraphs json, citations, commitments, status, created_at tz-aware, author/edited_by),
grants as for the other app tables (alembic check clean; downgrade works)."

Needs `make up` and `make migrate`; until revision 0008 is applied these tests fail on the
missing table. The full privilege snapshot of the two runtime roles is in
tests/integration/test_m54a_roles_pg.py (reply_drafts added there, M6.1).
"""

from __future__ import annotations

import json
import subprocess
import uuid
from typing import Any

import pytest
from sqlalchemy import text

from fakes.m54a_pg import REPO, add_ticket_message, refused, rolled_back
from fakes.migration_db import MigrationDb

pytestmark = pytest.mark.integration
MIGRATION_DIR = REPO / "migrations" / "versions"
COLUMNS = {
    "id": "uuid",
    "ticket_id": "uuid",
    "message_id": "uuid",
    "version": "integer",
    "kind": "text",
    "language": "text",
    "subject": "text",
    "body_text": "text",
    "paragraphs": "jsonb",
    "citations": "jsonb",
    "commitments": "jsonb",
    "status": "text",
    "author": "text",
    "edited_by": "uuid",
    "findings": "jsonb",  # M6.2b, migration 0009
    "evidence_snapshot": "jsonb",  # M6 gate 3, migration 0012
    "facts": "jsonb",  # M8.0, migration 0014
    "created_at": "timestamp with time zone",
}


def _alembic(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["uv", "run", "--frozen", "alembic", *args],
        cwd=REPO, capture_output=True, text=True, timeout=300, check=False,
    )  # fmt: skip


def draft_params(ticket_id: uuid.UUID, message_id: uuid.UUID, **over: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "t": ticket_id,
        "m": message_id,
        "v": 1,
        "kind": "reply",
        "lang": "en",
        "subject": "[HL-#1] Re: x",
        "body": "Hello",
        "paragraphs": json.dumps([{"subtask": "order_status", "text": "x", "citations": []}]),
        "citations": json.dumps([]),
        "commitments": json.dumps([]),
        "status": "ready",
        "author": "agent",
    }
    values.update(over)
    return values


INSERT = (
    "INSERT INTO app.reply_drafts (id, ticket_id, message_id, version, kind, language, subject,"
    " body_text, paragraphs, citations, commitments, status, author)"
    " VALUES (:id, :t, :m, :v, :kind, :lang, :subject, :body, CAST(:paragraphs AS jsonb),"
    " CAST(:citations AS jsonb), CAST(:commitments AS jsonb), :status, :author)"
)


def test_the_migration_file_chains_onto_0007_and_has_a_downgrade() -> None:
    files = sorted(MIGRATION_DIR.glob("*_0008_*.py"))
    assert len(files) == 1, files
    src = files[0].read_text(encoding="utf-8")
    assert 'revision: str = "0008"' in src and '"0007"' in src
    assert "def downgrade" in src and "reply_drafts" in src and "draft_id" in src


async def test_the_table_has_the_columns_and_created_at_is_timezone_aware() -> None:
    async with rolled_back("owner") as c:
        rows = (
            await c.execute(
                text(
                    "SELECT column_name, data_type FROM information_schema.columns"
                    " WHERE table_schema = 'app' AND table_name = 'reply_drafts'"
                )
            )
        ).all()
    assert dict((r[0], r[1]) for r in rows) == COLUMNS


async def test_a_draft_row_is_stored_with_versions_unique_per_message() -> None:
    async with rolled_back("owner") as c:
        ticket_id, message_id = await add_ticket_message(c)
        await c.execute(text(INSERT), draft_params(ticket_id, message_id))
        await c.execute(text(INSERT), draft_params(ticket_id, message_id, v=2, status="held"))
        await refused(c, INSERT, **draft_params(ticket_id, message_id))  # (message, version) twice


@pytest.mark.parametrize(
    "over",
    [{"kind": "other"}, {"status": "sent"}, {"author": ""}, {"v": 0}],
)
async def test_the_check_constraints_refuse_a_wrong_value(over: dict[str, Any]) -> None:
    async with rolled_back("owner") as c:
        ticket_id, message_id = await add_ticket_message(c)
        # control: a valid row of the same message is accepted, so the refusal below is the check
        await c.execute(text(INSERT), draft_params(ticket_id, message_id, v=7))
        await refused(c, INSERT, **draft_params(ticket_id, message_id, **over))


@pytest.mark.parametrize("kind", ["reply", "clarifying_question", "decline"])
@pytest.mark.parametrize("status", ["ready", "held", "superseded", "approved"])
async def test_every_documented_kind_and_status_is_accepted(kind: str, status: str) -> None:
    async with rolled_back("owner") as c:
        ticket_id, message_id = await add_ticket_message(c)
        await c.execute(text(INSERT), draft_params(ticket_id, message_id, kind=kind, status=status))


async def test_a_draft_needs_its_ticket_and_its_message() -> None:
    async with rolled_back("owner") as c:
        ticket_id, message_id = await add_ticket_message(c)
        await c.execute(text(INSERT), draft_params(ticket_id, message_id))  # control
        await refused(c, INSERT, **draft_params(uuid.uuid4(), message_id))
        await refused(c, INSERT, **draft_params(ticket_id, uuid.uuid4()))


async def test_outbound_messages_accept_the_reply_kind_with_a_draft_reference() -> None:
    async with rolled_back("owner") as c:
        ticket_id, message_id = await add_ticket_message(c)
        params = draft_params(ticket_id, message_id)
        await c.execute(text(INSERT), params)
        insert = (
            "INSERT INTO app.outbound_messages (ticket_id, message_id, kind, template_version,"
            " to_addr, draft_id) VALUES (:t, :m, :kind, 'v1', 'a@m61.example', :d)"
        )
        await c.execute(
            text(insert), {"t": ticket_id, "m": message_id, "kind": "reply", "d": params["id"]}
        )
        await refused(c, insert, t=ticket_id, m=message_id, kind="reply", d=uuid.uuid4())  # FK
        await refused(c, insert, t=ticket_id, m=message_id, kind="newsletter", d=params["id"])


async def test_the_holding_reply_rows_of_before_still_work() -> None:
    async with rolled_back("owner") as c:
        ticket_id, message_id = await add_ticket_message(c)
        sql = (
            "INSERT INTO app.outbound_messages (ticket_id, message_id, kind, template_version,"
            " to_addr) VALUES (:t, :m, 'holding_reply', 'v1', 'a@m61.example')"
        )
        await c.execute(text(sql), {"t": ticket_id, "m": message_id})
        await refused(c, sql, t=ticket_id, m=message_id)  # one holding reply per ticket, as before


async def test_the_runtime_roles_have_the_grants_of_the_other_app_tables() -> None:
    async with rolled_back("owner") as c:
        for role in ("app_worker", "app_api"):
            privs = {}
            for priv in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                privs[priv] = (
                    await c.execute(
                        text("SELECT has_table_privilege(:r, 'app.reply_drafts', :p)"),
                        {"r": role, "p": priv},
                    )
                ).scalar_one()
            assert privs["SELECT"] and privs["INSERT"], role
            assert not privs["DELETE"] and not privs["TRUNCATE"], role
            cols = {
                col: (
                    await c.execute(
                        text("SELECT has_column_privilege(:r, 'app.reply_drafts', :c, 'UPDATE')"),
                        {"r": role, "c": col},
                    )
                ).scalar_one()
                for col in COLUMNS
            }
            # M6.2b: the worker also writes `findings` (guard_output); the api updates status only
            allowed = {"status", "findings"} if role == "app_worker" else {"status"}
            assert {k for k, v in cols.items() if v} == allowed, (role, cols)  # a version's
            # text never changes; a new version is a new row


def test_alembic_check_is_clean_and_the_migration_goes_down_and_up_again(
    migration_db: MigrationDb,
) -> None:
    """The original round trip (M6.1), as it was before M6.5, run on its OWN database,
    `fakes.migration_db` (owner ruling 2026-12-21: the downgrade of 0008 deletes every
    outbound reply and drops reply_drafts, so it never runs on the dev database): `alembic check`
    (exit 0), downgrade to 0007 (exit 0), upgrade head (exit 0), head is 0011, check clean."""
    up0 = migration_db.alembic("upgrade", "head")
    assert up0.returncode == 0, up0.stdout + up0.stderr
    check = migration_db.alembic("check")
    assert check.returncode == 0, check.stdout + check.stderr
    try:
        down = migration_db.alembic("downgrade", "0007")
        assert down.returncode == 0, down.stdout + down.stderr
        assert migration_db.scalar("SELECT to_regclass('app.reply_drafts') IS NULL") is True
    finally:
        up = migration_db.alembic("upgrade", "head")
    assert up.returncode == 0, up.stdout + up.stderr
    cur = migration_db.alembic("current")
    assert "0014 (head)" in cur.stdout + cur.stderr  # M7.B3 added 0013 (sessions, reply decisions)
    again = migration_db.alembic("check")
    assert again.returncode == 0, again.stdout + again.stderr


async def test_notifications_accept_the_document_followup_kind_and_still_refuse_others() -> None:
    """features/05 "Document not yet issued": "a follow-up task is created for the documentation
    team" is a notification to `pool:documentation` of kind `document_followup`."""
    sql = "INSERT INTO app.notifications (recipient, kind, ticket_id) VALUES ('pool:documentation', :k, :t)"
    async with rolled_back("owner") as c:
        ticket_id, _ = await add_ticket_message(c)
        await c.execute(text(sql), {"k": "escalation", "t": ticket_id})  # control: 0006's kinds
        await c.execute(text(sql), {"k": "document_followup", "t": ticket_id})
        await refused(c, sql, k="bogus", t=ticket_id)
