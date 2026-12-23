"""M6.5a migration 0011 (owner ruling 1): the notification kind `handoff`.

`app.notifications.kind` accepts `handoff`, still refuses an unknown kind and keeps every older
kind; no new column, table or grant. Where the downgrade runs: ONLY inside a transaction that is
rolled back (`fakes.migrations_txn`); the downgrade deletes `handoff` rows and no test may alter the
dev database (owner rule 2026-12-21; no scratch database can be created by the dev role).
"""

from __future__ import annotations

import subprocess

import pytest
from sqlalchemy import text

from fakes import migrations_txn as mig
from fakes.m54a_pg import REPO, add_ticket_message, refused, rolled_back

pytestmark = pytest.mark.integration

OLDER_KINDS = (
    "approval_reminder",
    "approval_reassigned",
    "escalation",
    "document_followup",
    "human_requested",
)
INSERT = (
    "INSERT INTO app.notifications (recipient, kind, ticket_id) VALUES ('pool:specialist', :k, :t)"
)


def alembic(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["uv", "run", "--frozen", "alembic", *args],  # noqa: S607
        cwd=REPO, capture_output=True, text=True, timeout=300, check=False,
    )  # fmt: skip


def test_the_database_is_at_0011_and_alembic_check_is_clean() -> None:
    cur = alembic("current")
    assert "0013 (head)" in cur.stdout + cur.stderr, cur.stdout + cur.stderr
    check = alembic("check")
    assert check.returncode == 0, check.stdout + check.stderr


def test_the_revision_chains_onto_0010_and_is_the_head() -> None:
    assert mig.head() == "0013"
    assert str(mig.revisions()["0011"].down_revision) == "0010"


async def test_handoff_is_accepted_an_unknown_kind_is_refused_and_older_kinds_are_kept() -> None:
    async with rolled_back("worker") as c:
        ticket_id, _ = await add_ticket_message(c)
        for kind in (*OLDER_KINDS, "handoff"):
            await c.execute(text(INSERT), {"k": kind, "t": ticket_id})
        message = await refused(c, INSERT.replace(":k", "'not_a_kind'"), t=ticket_id)
        assert "ck_notifications_kind" in message


async def test_the_grants_are_unchanged() -> None:
    sql = (
        "SELECT grantee, privilege_type FROM information_schema.role_table_grants"
        " WHERE table_schema = 'app' AND table_name = 'notifications' ORDER BY 1, 2"
    )
    async with rolled_back("owner") as c:
        now = [tuple(r) for r in (await c.execute(text(sql))).all()]
        await c.execute(text("SET LOCAL lock_timeout = '5s'"))  # never wait on another session
        await mig.run_revision(c, "0011", "downgrade")
        before = [tuple(r) for r in (await c.execute(text(sql))).all()]
    assert now == before, "0011 adds no grant"


async def test_the_downgrade_runs_in_a_rolled_back_transaction_and_refuses_handoff_after_it() -> (
    None
):
    async with rolled_back("owner") as c:
        ticket_id, _ = await add_ticket_message(c)
        await c.execute(text(INSERT), {"k": "handoff", "t": ticket_id})
        await c.execute(text("SET LOCAL lock_timeout = '5s'"))
        await mig.run_revision(c, "0011", "downgrade")
        left = (
            await c.execute(text("SELECT count(*) FROM app.notifications WHERE kind = 'handoff'"))
        ).scalar()
        assert left == 0, "the downgrade discards the rows its constraint cannot hold"
        assert "ck_notifications_kind" in await refused(c, INSERT, k="handoff", t=ticket_id)
        await mig.run_revision(c, "0011", "upgrade")
        await c.execute(text(INSERT), {"k": "handoff", "t": ticket_id})
    # rolled back: the dev database still accepts the kind and holds nothing of this test
    async with rolled_back("worker") as c:
        ticket_id, _ = await add_ticket_message(c)
        await c.execute(text(INSERT), {"k": "handoff", "t": ticket_id})
