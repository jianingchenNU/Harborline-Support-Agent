# ruff: noqa: PT018, S608
"""M3.8: view `app.ticket_photo_evidence` on the dev Postgres, read as the runtime role `mcp_app`.

Needs `make up` + `make migrate` with revision 0003 applied. Rows are committed as the owner role
and removed again (fakes/evidence_pg); revision 0003 itself is exercised inside a rolled-back
transaction, so it works whether or not the dev database already has it.

Assumed interface of the migration module (file `migrations/versions/*_0003_*.py`): the constants
`ROLE = "mcp_app"` and `SCHEMA = "app"`, `require_role(connection, role)` (raises an error whose
message names the role when it does not exist) and `upgrade()` / `downgrade()` that call it with
`ROLE`. The view: `ticket_id, buyer_id, attachment_id, sha256` (changelog v1.1.5, owner decisions
photo evidence and item A).
"""

from __future__ import annotations

import importlib.util
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError, ProgrammingError

from fakes.evidence_pg import (
    VIEW,
    CommittedRows,
    committed_rows,
    mcp_app_engine,
    owner_engine,
    sha,
    uniq,
    view_rows,
)

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]


# --- the view: what counts -------------------------------------------------------------------
async def test_a_verified_damage_photo_of_the_ticket_buyer_is_counted() -> None:
    buyer = f"B-ev-{uniq()}"
    mcp = mcp_app_engine()
    try:
        async with committed_rows() as rows:
            ticket = await rows.ticket(buyer)
            digest = await rows.photo(ticket, buyer)
            (row,) = await view_rows(mcp, ticket)
            assert (row["ticket_id"], row["buyer_id"], row["sha256"]) == (ticket, buyer, digest)
    finally:
        await mcp.dispose()


async def _document(r: CommittedRows, t: uuid.UUID, b: str) -> None:
    await r.photo(t, b, summary={"category": "document", "description": "invoice"})


async def _other(r: CommittedRows, t: uuid.UUID, b: str) -> None:
    await r.photo(t, b, summary={"category": "other", "description": "a cat"})


async def _vision_failed(r: CommittedRows, t: uuid.UUID, b: str) -> None:
    await r.photo(t, b, summary=None)


async def _pdf(r: CommittedRows, t: uuid.UUID, b: str) -> None:
    await r.photo(t, b, mime="application/pdf")  # a damage-like summary on a PDF


async def _quarantined(r: CommittedRows, t: uuid.UUID, b: str) -> None:
    await r.photo(t, b, quarantined=True)


async def _unverified_message(r: CommittedRows, t: uuid.UUID, b: str) -> None:
    await r.photo(t, b, verified=False)  # a spoofed reply on the thread (item A)


async def _unverified_message_with_buyer(r: CommittedRows, t: uuid.UUID, b: str) -> None:
    # even if the message row carries the ticket's buyer, an unverified sender is no evidence
    await r.photo(t, b, verified=False, message_buyer=b)


async def _other_buyer_message(r: CommittedRows, t: uuid.UUID, b: str) -> None:
    await r.photo(t, b, verified=True, message_buyer=f"B-other-{uniq()}")  # cross-buyer (item A)


async def _message_without_buyer(r: CommittedRows, t: uuid.UUID, b: str) -> None:
    await r.photo(t, b, verified=True, message_buyer=None)


async def _outbound(r: CommittedRows, t: uuid.UUID, b: str) -> None:
    mid = await r.message(t, buyer_id=b, verified=True, direction="outbound")
    await r.attach(mid)


async def _uppercase_category(r: CommittedRows, t: uuid.UUID, b: str) -> None:
    await r.photo(t, b, summary={"category": "Damage", "description": "x"})


NOT_COUNTED: dict[str, Callable[[CommittedRows, uuid.UUID, str], Awaitable[None]]] = {
    "category_document": _document,
    "category_other": _other,
    "vision_summary_null": _vision_failed,
    "pdf_with_damage_summary": _pdf,
    "quarantined_image": _quarantined,
    "unverified_message": _unverified_message,
    "unverified_message_with_ticket_buyer": _unverified_message_with_buyer,
    "verified_message_of_another_buyer": _other_buyer_message,
    "verified_message_without_buyer": _message_without_buyer,
    "outbound_message": _outbound,
    "category_case_differs": _uppercase_category,
}


@pytest.mark.parametrize("case", sorted(NOT_COUNTED))
async def test_these_attachments_are_not_evidence(case: str) -> None:
    buyer = f"B-ev-{uniq()}"
    mcp = mcp_app_engine()
    try:
        async with committed_rows() as rows:
            ticket = await rows.ticket(buyer)
            await NOT_COUNTED[case](rows, ticket, buyer)
            assert await view_rows(mcp, ticket) == []
            # a genuine photo next to it is still the only row
            good = await rows.photo(ticket, buyer)
            assert [r["sha256"] for r in await view_rows(mcp, ticket)] == [good]
    finally:
        await mcp.dispose()


async def test_a_ticket_without_a_buyer_has_no_evidence() -> None:
    mcp = mcp_app_engine()
    try:
        async with committed_rows() as rows:
            ticket = await rows.ticket(None)
            await rows.photo(ticket, None)
            await rows.photo(ticket, None, message_buyer="B-ev-x")
            assert await view_rows(mcp, ticket) == []
    finally:
        await mcp.dispose()


async def test_a_photo_of_another_ticket_of_the_same_buyer_is_not_this_tickets() -> None:
    buyer = f"B-ev-{uniq()}"
    mcp = mcp_app_engine()
    try:
        async with committed_rows() as rows:
            one = await rows.ticket(buyer)
            two = await rows.ticket(buyer)
            digest = await rows.photo(one, buyer)
            assert [r["sha256"] for r in await view_rows(mcp, one)] == [digest]
            assert await view_rows(mcp, two) == []
    finally:
        await mcp.dispose()


async def test_the_same_photo_twice_is_two_view_rows_and_two_photos_are_two_digests() -> None:
    buyer = f"B-ev-{uniq()}"
    mcp = mcp_app_engine()
    try:
        async with committed_rows() as rows:
            ticket = await rows.ticket(buyer)
            same = sha("same")
            await rows.photo(ticket, buyer, digest=same)
            await rows.photo(ticket, buyer, digest=same)
            other = await rows.photo(ticket, buyer)
            got = await view_rows(mcp, ticket)
            assert len(got) == 3  # one row per attachment: counting distinct is the reader's job
            assert {r["sha256"] for r in got} == {same, other}
    finally:
        await mcp.dispose()


# --- privileges of mcp_app --------------------------------------------------------------------
async def test_mcp_app_can_select_the_view_without_any_table_grant() -> None:
    mcp = mcp_app_engine()
    try:
        async with mcp.connect() as c:
            assert (await c.execute(text(f"SELECT count(*) FROM {VIEW}"))).scalar_one() >= 0
            who = (await c.execute(text("SELECT current_user"))).scalar_one()
            assert who == "mcp_app"
    finally:
        await mcp.dispose()


@pytest.mark.parametrize(
    "table", ["tickets", "messages", "attachments", "ticket_events", "alembic_version"]
)
async def test_mcp_app_cannot_read_an_app_table(table: str) -> None:
    mcp = mcp_app_engine()
    try:
        async with mcp.connect() as c:
            with pytest.raises((DBAPIError, ProgrammingError)) as info:
                await c.execute(text(f"SELECT 1 FROM app.{table} LIMIT 1"))
            assert "permission denied" in str(info.value).lower()
    finally:
        await mcp.dispose()


@pytest.mark.parametrize(
    "statement",
    [
        f"INSERT INTO {VIEW} (ticket_id, buyer_id, attachment_id, sha256)"
        " VALUES (gen_random_uuid(), 'B-x', gen_random_uuid(), 'x')",
        f"UPDATE {VIEW} SET sha256 = 'x'",
        f"DELETE FROM {VIEW}",
    ],
    ids=["insert", "update", "delete"],
)
async def test_mcp_app_cannot_write_the_view(statement: str) -> None:
    """The property, not the wording: a database error (permission denied or not updatable), no
    write privilege, no trigger on the view, and the rows unchanged."""
    buyer = f"B-ev-{uniq()}"
    mcp = mcp_app_engine()
    try:
        async with committed_rows() as rows:
            ticket = await rows.ticket(buyer)
            await rows.photo(ticket, buyer)
            before = await view_rows(mcp, ticket)
            assert len(before) == 1
            async with mcp.connect() as c:
                with pytest.raises((DBAPIError, ProgrammingError)):
                    await c.execute(text(statement))
            assert await view_rows(mcp, ticket) == before
    finally:
        await mcp.dispose()


async def test_the_view_has_no_write_privilege_for_mcp_app_and_no_trigger() -> None:
    engine = owner_engine()
    try:
        async with engine.connect() as c:
            for priv in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                q = text("SELECT has_table_privilege('mcp_app', :v, :p)")
                assert (await c.execute(q, {"v": VIEW, "p": priv})).scalar_one() is False, priv
            triggers = (
                await c.execute(
                    text(
                        "SELECT tgname FROM pg_trigger WHERE tgrelid = CAST(:v AS regclass)"
                        " AND NOT tgisinternal"
                    ),
                    {"v": VIEW},
                )
            ).all()
            assert triggers == []  # a read-only view needs none
    finally:
        await engine.dispose()


_TABLE_PRIVS = "SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER"


async def test_mcp_app_has_no_privilege_on_any_other_object_of_schema_app() -> None:
    engine = owner_engine()
    try:
        async with engine.connect() as c:
            rels = (
                await c.execute(
                    text(
                        "SELECT format('%I.%I', n.nspname, c.relname) AS name,"
                        " c.relkind::text AS kind"
                        " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                        " WHERE n.nspname = 'app' AND c.relkind IN ('r','p','v','m','f','S')"
                    )
                )
            ).all()
            assert "app.ticket_photo_evidence" in {r.name for r in rels}
            for name, kind in rels:
                if kind == "S":
                    q = "SELECT has_sequence_privilege('mcp_app', :n, 'USAGE,SELECT,UPDATE')"
                    assert not (await c.execute(text(q), {"n": name})).scalar_one(), name
                    continue
                for priv in _TABLE_PRIVS.split(","):
                    q = "SELECT has_table_privilege('mcp_app', :n, :p)"
                    got = (await c.execute(text(q), {"n": name, "p": priv})).scalar_one()
                    expected = name == VIEW and priv == "SELECT"
                    assert got is expected, f"{name} {priv}: {got}"
            schema = text(
                "SELECT has_schema_privilege('mcp_app','app','USAGE'),"
                " has_schema_privilege('mcp_app','app','CREATE')"
            )
            assert tuple((await c.execute(schema)).one()) == (True, False)
            # the column-level view of the same: no column privilege on the base tables
            cols = (
                await c.execute(
                    text(
                        "SELECT table_name, privilege_type FROM information_schema."
                        "role_table_grants WHERE grantee = 'mcp_app' AND table_schema = 'app'"
                    )
                )
            ).all()
            assert {tuple(r) for r in cols} == {("ticket_photo_evidence", "SELECT")}
    finally:
        await engine.dispose()


async def test_the_view_runs_with_the_owners_rights_not_the_callers() -> None:
    engine = owner_engine()
    try:
        async with engine.connect() as c:
            opts = (
                await c.execute(
                    text(
                        "SELECT c.reloptions FROM pg_class c JOIN pg_namespace n"
                        " ON n.oid = c.relnamespace WHERE n.nspname = 'app'"
                        " AND c.relname = 'ticket_photo_evidence'"
                    )
                )
            ).scalar_one()
            assert not any("security_invoker" in o for o in (opts or []))
    finally:
        await engine.dispose()


# --- revision 0003 ----------------------------------------------------------------------------
def _migration() -> Any:
    files = sorted((REPO_ROOT / "migrations" / "versions").glob("*_0003_*.py"))
    assert files, "migrations/versions/*_0003_*.py (app revision 0003) does not exist"
    spec = importlib.util.spec_from_file_location("app_rev_0003", files[0])
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_revision_0003_chains_after_0002() -> None:
    m = _migration()
    assert (m.revision, m.down_revision) == ("0003", "0002")
    assert m.ROLE == "mcp_app"


def _view_state(conn: Connection) -> tuple[bool, bool, bool]:
    """(view exists, mcp_app may SELECT it, mcp_app has USAGE on schema app)."""
    exists = conn.execute(text(f"SELECT to_regclass('{VIEW}') IS NOT NULL")).scalar_one()
    if not exists:
        return (
            False,
            False,
            bool(
                conn.execute(
                    text("SELECT has_schema_privilege('mcp_app','app','USAGE')")
                ).scalar_one()
            ),
        )
    can = conn.execute(
        text(f"SELECT has_table_privilege('mcp_app', '{VIEW}', 'SELECT')")
    ).scalar_one()
    usage = conn.execute(text("SELECT has_schema_privilege('mcp_app','app','USAGE')")).scalar_one()
    return True, bool(can), bool(usage)


def _upgrade_downgrade_upgrade(conn: Connection, module: Any) -> list[tuple[bool, ...]]:
    seen: list[tuple[bool, ...]] = []
    with conn.begin_nested():  # a savepoint: the whole sequence is rolled back
        conn.execute(text(f"DROP VIEW IF EXISTS {VIEW}"))
        conn.execute(text("REVOKE USAGE ON SCHEMA app FROM mcp_app"))
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            module.upgrade()
            seen.append(_view_state(conn))
            module.downgrade()
            seen.append(_view_state(conn))
            module.upgrade()
            seen.append(_view_state(conn))
    return seen


async def test_revision_0003_upgrade_downgrade_upgrade_in_a_rolled_back_transaction() -> None:
    module = _migration()
    engine = owner_engine()
    try:
        async with engine.connect() as c:
            trans = await c.begin()
            try:
                seen = await c.run_sync(lambda sync: _upgrade_downgrade_upgrade(sync, module))
            finally:
                await trans.rollback()
        assert seen[0] == (True, True, True)
        assert seen[1][0] is False  # downgrade drops the view
        assert seen[1][2] is False  # and revokes USAGE on the schema it had granted
        assert seen[2] == (True, True, True)
    finally:
        await engine.dispose()


def _upgrade_with_role(conn: Connection, module: Any, role: str) -> str:
    original = module.ROLE
    module.ROLE = role
    try:
        try:
            with conn.begin_nested():  # a failing upgrade rolls back to this savepoint
                ctx = MigrationContext.configure(conn)
                with Operations.context(ctx):
                    module.upgrade()
        except Exception as exc:  # the error type is the implementer's choice
            return str(exc)
        return ""
    finally:
        module.ROLE = original


async def test_upgrade_fails_with_a_clear_message_when_role_mcp_app_is_missing() -> None:
    module = _migration()
    missing = f"mcp_app_missing_{uniq()}"
    engine = owner_engine()
    try:
        async with engine.connect() as c:
            trans = await c.begin()
            try:
                message = await c.run_sync(lambda sync: _upgrade_with_role(sync, module, missing))
            finally:
                await trans.rollback()
        assert message, "upgrade() must fail when the runtime role does not exist"
        assert missing in message
    finally:
        await engine.dispose()


async def test_require_role_names_the_role_and_accepts_an_existing_one() -> None:
    module = _migration()
    engine = owner_engine()
    try:
        async with engine.connect() as c:

            def run(sync: Connection) -> str:
                module.require_role(sync, "mcp_app")  # exists: no error
                try:
                    module.require_role(sync, "no_such_role_xyz")
                except Exception as exc:
                    return str(exc)
                return ""

            message = await c.run_sync(run)
        assert "no_such_role_xyz" in message
    finally:
        await engine.dispose()
