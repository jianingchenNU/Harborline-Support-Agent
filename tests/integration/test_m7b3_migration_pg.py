# ruff: noqa: S608 - the interpolated names are module constants or catalog names, never input
"""M7.B3 migration 0013: console sessions, reply decisions, the draft statuses `released` and
`discarded`, the read grants for knowledge-base citations.

Sources: tasks.md M7.B3; rest-api.md "Console" and "Repeating a decision"; m7-plan §2 with the
owner approval of 2026-12-22 (sign-in with the access token, no password,
`approval_decisions.pat_id` stays NOT NULL). The full privilege snapshot of every role is in
`test_m54a_roles_pg.py`; here are
the statements the roles try, the constraints and the round trip.

The round trip and the lock test run on the migration database (`fakes.migration_db`) only.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from fakes import m54a_pg as pg
from fakes import migrations_txn as mig
from fakes.m54a_pg import allowed, refused, rolled_back
from fakes.migration_db import MigrationDb

pytestmark = pytest.mark.integration

REVISION = "0013"
BEFORE = "0012"
NEW_TABLES = ("user_sessions", "reply_decisions")
END_REASONS = (
    "signed_out",
    "idle_timeout",
    "expired",
    "token_revoked",
    "token_expired",
    "user_inactive",
)
NEW_STATUSES = ("released", "discarded")
ALL_STATUSES = ("ready", "held", "superseded", "approved", *NEW_STATUSES)
RUNTIME_ROLES = ("app_api", "app_worker", "mcp_app", "mcp", "logistics")

# column -> (data type, nullable, default)
SESSION_COLUMNS: dict[str, tuple[str, bool, str | None]] = {
    "id": ("uuid", False, "gen_random_uuid()"),
    "session_sha256": ("character(64)", False, None),
    "user_id": ("uuid", False, None),
    "pat_id": ("uuid", False, None),
    "created_at": ("timestamp with time zone", False, "now()"),
    "last_seen_at": ("timestamp with time zone", False, "now()"),
    "expires_at": ("timestamp with time zone", False, None),
    "ended_at": ("timestamp with time zone", True, None),
    "end_reason": ("text", True, None),
}
DECISION_COLUMNS: dict[str, tuple[str, bool, str | None]] = {
    "id": ("uuid", False, "gen_random_uuid()"),
    "draft_id": ("uuid", False, None),
    "ticket_id": ("uuid", False, None),
    "user_id": ("uuid", False, None),
    "pat_id": ("uuid", False, None),
    "decision": ("text", False, None),
    "hold_reason": ("text", False, None),
    "comment": ("text", False, "''::text"),
    "at": ("timestamp with time zone", False, "now()"),
}
COLUMNS = {"user_sessions": SESSION_COLUMNS, "reply_decisions": DECISION_COLUMNS}
CONSTRAINTS = {
    "user_sessions": {
        "pk_user_sessions",
        "uq_user_sessions_session_sha256",
        "fk_user_sessions_user_id_users",
        "fk_user_sessions_pat_id_personal_access_tokens",
        "ck_user_sessions_digest",
        "ck_user_sessions_end_reason",
        "ck_user_sessions_ended",
    },
    "reply_decisions": {
        "pk_reply_decisions",
        "fk_reply_decisions_draft_id_reply_drafts",
        "fk_reply_decisions_ticket_id_tickets",
        "fk_reply_decisions_user_id_users",
        "fk_reply_decisions_pat_id_personal_access_tokens",
        "ck_reply_decisions_decision",
        "ck_reply_decisions_comment",
    },
}
SESSION_UPDATABLE = ("last_seen_at", "ended_at", "end_reason")

INSERT_SESSION = (
    "INSERT INTO app.user_sessions (session_sha256, user_id, pat_id, expires_at)"
    " VALUES (:d, :u, :p, :e) RETURNING id"
)
INSERT_DECISION = (
    "INSERT INTO app.reply_decisions (draft_id, ticket_id, user_id, pat_id, decision,"
    " hold_reason) VALUES (:draft, :t, :u, :p, :decision, :reason) RETURNING id"
)
INSERT_DRAFT = (
    "INSERT INTO app.reply_drafts (id, ticket_id, message_id, version, kind, language, subject,"
    " body_text, paragraphs, status, author) VALUES (:id, :t, :m, :v, 'reply', 'en', 's', 'b',"
    " CAST('[]' AS jsonb), :status, :author)"
)


def session_digest() -> str:
    return hashlib.sha256(secrets.token_bytes(32)).hexdigest()


def session_args(who: dict[str, Any], **over: Any) -> dict[str, Any]:
    values = {
        "d": session_digest(),
        "u": who["user_id"],
        "p": who["pat_id"],
        "e": datetime.now(UTC) + timedelta(hours=8),
    }
    return values | over


def decision_args(who: dict[str, Any], draft_id: uuid.UUID, **over: Any) -> dict[str, Any]:
    values = {
        "draft": draft_id,
        "t": who["ticket_id"],
        "u": who["user_id"],
        "p": who["pat_id"],
        "decision": "release",
        "reason": "autonomy_review",
    }
    return values | over


async def add_draft(
    c: AsyncConnection,
    ticket_id: uuid.UUID,
    message_id: uuid.UUID,
    version: int,
    status: str = "held",
    author: str = "agent",
) -> uuid.UUID:
    draft_id = uuid.uuid4()
    await c.execute(
        text(INSERT_DRAFT),
        {
            "id": draft_id,
            "t": ticket_id,
            "m": message_id,
            "v": version,
            "status": status,
            "author": author,
        },
    )
    return draft_id


async def arrange(c: AsyncConnection, who: dict[str, Any], status: str = "held") -> uuid.UUID:
    """A new draft on a new message of the committed ticket (inside the caller's transaction)."""
    _, message_id = await pg.add_ticket_message(c)
    return await add_draft(c, who["ticket_id"], message_id, 1, status)


@pytest.fixture(scope="module")
def who() -> dict[str, Any]:
    """A committed ticket, user and access token (only the owner writes users and tokens)."""
    return pg.committed_fixture()


# --- shape -------------------------------------------------------------------------------------
@pytest.mark.parametrize("table", NEW_TABLES)
async def test_the_table_has_exactly_these_columns(table: str) -> None:
    sql = (
        "SELECT a.attname, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull,"
        " pg_get_expr(d.adbin, d.adrelid) FROM pg_attribute a"
        " LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum"
        " WHERE a.attrelid = to_regclass(:t) AND a.attnum > 0 AND NOT a.attisdropped"
    )
    async with rolled_back("owner") as c:
        rows = (await c.execute(text(sql), {"t": f"app.{table}"})).all()
    assert {r[0]: (r[1], r[2], r[3]) for r in rows} == COLUMNS[table]


@pytest.mark.parametrize("table", NEW_TABLES)
async def test_the_table_has_the_named_constraints(table: str) -> None:
    sql = "SELECT conname FROM pg_constraint WHERE conrelid = to_regclass(:t)"
    async with rolled_back("owner") as c:
        names = {r[0] for r in (await c.execute(text(sql), {"t": f"app.{table}"})).all()}
    assert CONSTRAINTS[table] <= names, CONSTRAINTS[table] - names


def test_the_models_describe_the_new_tables() -> None:
    from common.approvals import models

    for name, table in (("UserSession", "user_sessions"), ("ReplyDecision", "reply_decisions")):
        model = getattr(models, name, None)
        assert model is not None, f"common.approvals.models.{name} is missing"
        assert model.__table__.fullname == f"app.{table}"
        assert {col.name for col in model.__table__.columns} == set(COLUMNS[table])
    assert set(getattr(models, "SESSION_END_REASONS", ())) == set(END_REASONS)


# --- user_sessions -----------------------------------------------------------------------------
async def test_a_new_session_is_open_and_seen_now(who: dict[str, Any]) -> None:
    async with rolled_back("api") as c:
        sid = (await c.execute(text(INSERT_SESSION), session_args(who))).scalar_one()
        row = (
            await c.execute(
                text(
                    "SELECT created_at = now(), last_seen_at = now(), ended_at, end_reason"
                    " FROM app.user_sessions WHERE id = :id"
                ),
                {"id": sid},
            )
        ).one()
    assert tuple(row) == (True, True, None, None)


async def test_a_session_digest_is_unique(who: dict[str, Any]) -> None:
    async with rolled_back("api") as c:
        args = session_args(who)
        await c.execute(text(INSERT_SESSION), args)
        assert "uq_user_sessions_session_sha256" in await refused(c, INSERT_SESSION, **args)


@pytest.mark.parametrize("value", ["", "a" * 63, "A" * 64, "g" * 64, "hlpat_" + "x" * 43 + "=="])
async def test_a_session_digest_is_64_lower_case_hex(who: dict[str, Any], value: str) -> None:
    async with rolled_back("api") as c:
        await refused(c, INSERT_SESSION, **session_args(who, d=value))
        await allowed(c, INSERT_SESSION, **session_args(who))


@pytest.mark.parametrize("column", ["d", "u", "p", "e"])
async def test_a_session_needs_digest_user_token_and_expiry(
    who: dict[str, Any], column: str
) -> None:
    async with rolled_back("api") as c:
        await allowed(c, INSERT_SESSION, **session_args(who))
        message = await refused(c, INSERT_SESSION, **session_args(who, **{column: None}))
        assert "null value" in message.lower(), message


@pytest.mark.parametrize(
    ("column", "constraint"),
    [
        ("u", "fk_user_sessions_user_id_users"),
        ("p", "fk_user_sessions_pat_id_personal_access_tokens"),
    ],
)
async def test_a_session_names_an_existing_user_and_token(
    who: dict[str, Any], column: str, constraint: str
) -> None:
    async with rolled_back("api") as c:
        message = await refused(c, INSERT_SESSION, **session_args(who, **{column: uuid.uuid4()}))
        assert constraint in message


@pytest.mark.parametrize("reason", END_REASONS)
async def test_every_end_reason_is_accepted(who: dict[str, Any], reason: str) -> None:
    async with rolled_back("api") as c:
        sid = (await c.execute(text(INSERT_SESSION), session_args(who))).scalar_one()
        await allowed(
            c,
            "UPDATE app.user_sessions SET ended_at = now(), end_reason = :r WHERE id = :id",
            r=reason,
            id=sid,
        )


@pytest.mark.parametrize(
    ("assignment", "constraint"),
    [
        ("ended_at = now(), end_reason = 'other'", "ck_user_sessions_end_reason"),
        ("ended_at = now(), end_reason = ''", "ck_user_sessions_end_reason"),
        ("ended_at = now()", "ck_user_sessions_ended"),
        ("end_reason = 'signed_out'", "ck_user_sessions_ended"),
    ],
)
async def test_an_end_is_a_time_and_a_known_reason_together(
    who: dict[str, Any], assignment: str, constraint: str
) -> None:
    async with rolled_back("api") as c:
        sid = (await c.execute(text(INSERT_SESSION), session_args(who))).scalar_one()
        message = await refused(
            c, f"UPDATE app.user_sessions SET {assignment} WHERE id = :id", id=sid
        )
        assert constraint in message


async def test_the_api_reads_creates_touches_and_ends_sessions(who: dict[str, Any]) -> None:
    async with rolled_back("api") as c:
        sid = (await c.execute(text(INSERT_SESSION), session_args(who))).scalar_one()
        await allowed(c, "SELECT * FROM app.user_sessions WHERE id = :id", id=sid)
        await allowed(c, "UPDATE app.user_sessions SET last_seen_at = now() WHERE id = :id", id=sid)
        await allowed(
            c,
            "UPDATE app.user_sessions SET ended_at = now(), end_reason = 'signed_out'"
            " WHERE id = :id",
            id=sid,
        )


@pytest.mark.parametrize("column", [c for c in SESSION_COLUMNS if c not in SESSION_UPDATABLE])
async def test_the_api_updates_no_other_session_column(who: dict[str, Any], column: str) -> None:
    async with rolled_back("api") as c:
        sid = (await c.execute(text(INSERT_SESSION), session_args(who))).scalar_one()
        message = await refused(
            c, f"UPDATE app.user_sessions SET {column} = {column} WHERE id = :id", id=sid
        )
        assert "permission denied" in message.lower(), message


@pytest.mark.parametrize(
    "sql", ["DELETE FROM app.user_sessions", "TRUNCATE app.user_sessions"], ids=["delete", "trunc"]
)
async def test_the_api_never_removes_a_session(who: dict[str, Any], sql: str) -> None:
    async with rolled_back("api") as c:
        await c.execute(text(INSERT_SESSION), session_args(who))
        assert "permission denied" in (await refused(c, sql)).lower()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id FROM app.user_sessions",
        "INSERT INTO app.user_sessions (session_sha256, user_id, pat_id, expires_at)"
        " VALUES (repeat('a', 64), gen_random_uuid(), gen_random_uuid(), now())",
        "UPDATE app.user_sessions SET last_seen_at = now()",
        "DELETE FROM app.user_sessions",
        "TRUNCATE app.user_sessions",
    ],
    ids=["select", "insert", "update", "delete", "truncate"],
)
async def test_the_worker_has_nothing_on_sessions(sql: str) -> None:
    async with rolled_back("worker") as c:
        message = await refused(c, sql)
    assert "permission denied" in message.lower(), message


async def test_no_role_but_the_api_has_any_right_on_sessions() -> None:
    """Every role of the server that is no superuser, not the owner and not built in; PUBLIC is
    part of each of them."""
    sql = (
        "SELECT rolname,"
        " has_any_column_privilege(rolname, 'app.user_sessions', 'SELECT, INSERT, UPDATE,"
        " REFERENCES') OR has_table_privilege(rolname, 'app.user_sessions', 'SELECT, INSERT,"
        " UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')"
        " FROM pg_roles WHERE NOT rolsuper AND rolname <> 'app' AND rolname !~ '^pg_'"
    )
    async with rolled_back("owner") as c:
        rights = {r[0]: r[1] for r in (await c.execute(text(sql))).all()}
    assert set(RUNTIME_ROLES) <= set(rights)
    assert [role for role, any_right in rights.items() if any_right] == ["app_api"]


REVIVE = "ended_at = NULL, end_reason = NULL"
ON_AN_ENDED_SESSION = {
    "revive": REVIVE,
    "another-reason": "end_reason = 'expired'",
    "another-time": "ended_at = ended_at + interval '1 second'",
    "touch": "last_seen_at = last_seen_at + interval '1 second'",
    "same-values": "last_seen_at = last_seen_at",
}
# new values that every constraint and foreign key accepts: only a guard refuses them
NEVER_CHANGES = {
    "session_sha256": "session_sha256 = repeat('b', 64)",
    "user_id": "user_id = :other_user",
    "pat_id": "pat_id = :other_pat",
    "created_at": "created_at = created_at - interval '1 second'",
    "expires_at": "expires_at = expires_at + interval '1 hour'",
}


async def session_row(c: AsyncConnection, sid: uuid.UUID) -> Any:
    sql = "SELECT to_jsonb(s)::text FROM app.user_sessions s WHERE id = :id"
    return (await c.execute(text(sql), {"id": sid})).scalar_one()


@pytest.mark.parametrize("role", ["api", "owner"])
@pytest.mark.parametrize("change", list(ON_AN_ENDED_SESSION))
async def test_an_ended_session_stays_ended(who: dict[str, Any], role: str, change: str) -> None:
    async with rolled_back(role) as c:
        sid = (await c.execute(text(INSERT_SESSION), session_args(who))).scalar_one()
        await allowed(
            c,
            "UPDATE app.user_sessions SET last_seen_at = now(), ended_at = now(),"
            " end_reason = 'signed_out' WHERE id = :id",
            id=sid,
        )
        before = await session_row(c, sid)
        message = await refused(
            c,
            f"UPDATE app.user_sessions SET {ON_AN_ENDED_SESSION[change]} WHERE id = :id",
            id=sid,
        )
        assert "ended" in message.lower(), message
        assert await session_row(c, sid) == before


@pytest.mark.parametrize("column", list(NEVER_CHANGES))
async def test_what_a_session_was_opened_with_never_changes(
    who: dict[str, Any], column: str
) -> None:
    """For the owner; `app_api` has no UPDATE of these columns at all."""
    async with rolled_back("owner") as c:
        other_user = await pg.add_user(c)
        other_pat, _ = await pg.add_pat(c, other_user)
        sid = (await c.execute(text(INSERT_SESSION), session_args(who))).scalar_one()
        await allowed(c, "UPDATE app.user_sessions SET last_seen_at = now() WHERE id = :id", id=sid)
        before = await session_row(c, sid)
        assignment = NEVER_CHANGES[column]
        values = {"other_user": other_user, "other_pat": other_pat}
        message = await refused(
            c,
            f"UPDATE app.user_sessions SET {assignment} WHERE id = :id",
            id=sid,
            **{k: v for k, v in values.items() if f":{k}" in assignment},
        )
        assert "permission denied" not in message.lower(), message
        assert await session_row(c, sid) == before


# --- reply_decisions ---------------------------------------------------------------------------
async def test_a_reply_decision_takes_its_defaults(who: dict[str, Any]) -> None:
    async with rolled_back("api") as c:
        draft = await arrange(c, who)
        did = (await c.execute(text(INSERT_DECISION), decision_args(who, draft))).scalar_one()
        row = (
            await c.execute(
                text("SELECT comment, at = now() FROM app.reply_decisions WHERE id = :id"),
                {"id": did},
            )
        ).one()
    assert tuple(row) == ("", True)


async def test_a_draft_takes_several_releases_and_one_discard(who: dict[str, Any]) -> None:
    async with rolled_back("api") as c:
        draft, other = await arrange(c, who), await arrange(c, who)
        for _ in range(3):
            await allowed(c, INSERT_DECISION, **decision_args(who, draft))
        await allowed(c, INSERT_DECISION, **decision_args(who, draft, decision="discard"))
        message = await refused(c, INSERT_DECISION, **decision_args(who, draft, decision="discard"))
        assert "uq_reply_decisions_discard" in message
        await allowed(c, INSERT_DECISION, **decision_args(who, other, decision="discard"))


@pytest.mark.parametrize("decision", ["approve", "released", "", "RELEASE"])
async def test_a_reply_decision_is_release_or_discard(who: dict[str, Any], decision: str) -> None:
    async with rolled_back("api") as c:
        draft = await arrange(c, who)
        message = await refused(c, INSERT_DECISION, **decision_args(who, draft, decision=decision))
        assert "ck_reply_decisions_decision" in message


@pytest.mark.parametrize("column", ["draft", "t", "u", "p", "decision", "reason"])
async def test_a_reply_decision_needs_every_fact(who: dict[str, Any], column: str) -> None:
    async with rolled_back("api") as c:
        draft = await arrange(c, who)
        await allowed(c, INSERT_DECISION, **decision_args(who, draft))
        message = await refused(c, INSERT_DECISION, **decision_args(who, draft, **{column: None}))
        assert "null value" in message.lower(), message


@pytest.mark.parametrize(
    ("column", "constraint"),
    [
        ("draft", "fk_reply_decisions_draft_id_reply_drafts"),
        ("t", "fk_reply_decisions_ticket_id_tickets"),
        ("u", "fk_reply_decisions_user_id_users"),
        ("p", "fk_reply_decisions_pat_id_personal_access_tokens"),
    ],
)
async def test_a_reply_decision_names_existing_rows(
    who: dict[str, Any], column: str, constraint: str
) -> None:
    async with rolled_back("api") as c:
        draft = await arrange(c, who)
        message = await refused(
            c, INSERT_DECISION, **decision_args(who, draft, **{column: uuid.uuid4()})
        )
        assert constraint in message


async def test_a_comment_has_at_most_1000_characters_and_no_nul(who: dict[str, Any]) -> None:
    sql = INSERT_DECISION.replace("hold_reason)", "hold_reason, comment)").replace(
        ":reason)", ":reason, :comment)"
    )
    async with rolled_back("api") as c:
        draft = await arrange(c, who)
        args = decision_args(who, draft)
        await allowed(c, sql, **args, comment="é" * 1000)
        assert "ck_reply_decisions_comment" in await refused(c, sql, **args, comment="x" * 1001)
        message = await refused(c, sql, **args, comment="a\x00b")
        assert "0x00" in message, message


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE app.reply_decisions SET comment = 'x'",
        "UPDATE app.reply_decisions SET decision = 'discard' WHERE id = :id",
        "DELETE FROM app.reply_decisions WHERE id = :id",
        "TRUNCATE app.reply_decisions",
    ],
    ids=["update-comment", "update-decision", "delete", "truncate"],
)
async def test_reply_decisions_are_append_only_for_every_role(
    who: dict[str, Any], sql: str
) -> None:
    for role, expected in (
        ("api", "permission denied"),
        ("worker", "permission denied"),
        ("owner", "append-only"),
    ):
        async with rolled_back(role) as c:
            did: Any = uuid.uuid4()
            if role != "worker":  # the worker cannot insert one to try on
                draft = await arrange(c, who)
                did = (
                    await c.execute(text(INSERT_DECISION), decision_args(who, draft))
                ).scalar_one()
            message = await refused(c, sql, **({"id": did} if ":id" in sql else {}))
            assert expected in message.lower(), (role, message)


async def test_the_worker_reads_reply_decisions_and_writes_none(who: dict[str, Any]) -> None:
    async with rolled_back("worker") as c:
        await allowed(c, "SELECT * FROM app.reply_decisions")
        message = await refused(c, INSERT_DECISION, **decision_args(who, uuid.uuid4()))
        assert "permission denied" in message.lower(), message


async def test_a_draft_with_a_decision_cannot_be_removed(who: dict[str, Any]) -> None:
    async with rolled_back("owner") as c:
        draft = await arrange(c, who)
        await c.execute(text(INSERT_DECISION), decision_args(who, draft))
        message = await refused(c, "DELETE FROM app.reply_drafts WHERE id = :id", id=draft)
        assert "fk_reply_decisions_draft_id_reply_drafts" in message


# --- draft statuses ----------------------------------------------------------------------------
@pytest.mark.parametrize("status", NEW_STATUSES)
async def test_the_api_sets_a_held_draft_to_the_new_status(
    who: dict[str, Any], status: str
) -> None:
    async with rolled_back("api") as c:
        draft = await arrange(c, who)
        await allowed(
            c, "UPDATE app.reply_drafts SET status = :s WHERE id = :id", s=status, id=draft
        )


async def test_the_worker_puts_a_released_draft_back_to_held(who: dict[str, Any]) -> None:
    async with rolled_back("worker") as c:
        draft = await arrange(c, who, status="released")
        result = await allowed(
            c,
            "UPDATE app.reply_drafts SET status = 'held' WHERE id = :id AND status = 'released'",
            id=draft,
        )
        assert result.rowcount == 1


async def test_an_unknown_draft_status_is_still_refused(who: dict[str, Any]) -> None:
    async with rolled_back("owner") as c:
        draft = await arrange(c, who)
        for status in ALL_STATUSES:
            await allowed(
                c, "UPDATE app.reply_drafts SET status = :s WHERE id = :id", s=status, id=draft
            )
        for status in ("sent", "release", "discard", ""):
            message = await refused(
                c, "UPDATE app.reply_drafts SET status = :s WHERE id = :id", s=status, id=draft
            )
            assert "ck_reply_drafts_status" in message


# --- knowledge-base citations ------------------------------------------------------------------
async def test_the_api_reads_the_title_and_the_section_of_a_citation() -> None:
    async with rolled_back("api") as c:
        await allowed(
            c,
            "SELECT title FROM app.kb_documents WHERE doc_id = 'd' AND version = '1'",
        )
        await allowed(c, "SELECT section_path FROM app.kb_chunks WHERE chunk_id = 'd:1:000'")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM app.kb_documents",
        "SELECT id FROM app.kb_documents",
        "SELECT status FROM app.kb_documents",
        "SELECT content_sha256 FROM app.kb_documents",
        "SELECT * FROM app.kb_chunks",
        "SELECT content FROM app.kb_chunks",
        "SELECT document_id FROM app.kb_chunks",
        "SELECT embedding FROM app.kb_chunks",
        "UPDATE app.kb_documents SET title = 'x'",
        "DELETE FROM app.kb_documents",
        "UPDATE app.kb_chunks SET section_path = '{}'",
        "DELETE FROM app.kb_chunks",
    ],
)
async def test_the_api_has_nothing_else_on_the_knowledge_base(sql: str) -> None:
    async with rolled_back("api") as c:
        # the granted columns first: today's refusal of every statement must not pass this
        await allowed(c, "SELECT title FROM app.kb_documents WHERE doc_id = 'd'")
        message = await refused(c, sql)
    assert "permission denied" in message.lower(), message


# --- what the migration must not bring ---------------------------------------------------------
async def test_an_approval_key_still_needs_an_access_token_and_there_is_no_password() -> None:
    async with rolled_back("owner") as c:
        nullable = (
            await c.execute(
                text(
                    "SELECT is_nullable FROM information_schema.columns WHERE table_schema = 'app'"
                    " AND table_name = 'approval_decisions' AND column_name = 'pat_id'"
                )
            )
        ).scalar_one()
        found = (
            await c.execute(
                text(
                    "SELECT table_name, column_name FROM information_schema.columns"
                    " WHERE table_schema = 'app' AND (table_name ~* 'credential|password'"
                    " OR column_name ~* 'password|passwd|argon|session_id')"
                )
            )
        ).all()
    assert nullable == "NO"
    assert found == []


async def test_the_schema_has_no_new_sequence_and_no_default_privilege() -> None:
    async with rolled_back("owner") as c:
        sequences = {
            r[0]
            for r in (
                await c.execute(
                    text(
                        "SELECT relname FROM pg_class WHERE relkind = 'S'"
                        " AND relnamespace = 'app'::regnamespace"
                    )
                )
            ).all()
        }
        defaults = (
            await c.execute(
                text(
                    "SELECT count(*) FROM pg_default_acl d, aclexplode(d.defaclacl) a"
                    " LEFT JOIN pg_roles r ON r.oid = a.grantee"
                    " WHERE d.defaclnamespace = 'app'::regnamespace"
                    " AND (a.grantee = 0 OR r.rolname = ANY (:roles))"
                ),
                {"roles": list(RUNTIME_ROLES)},
            )
        ).scalar_one()
    assert sequences == {"ticket_no_seq", "ticket_events_id_seq"}
    assert defaults == 0


# --- migration database: round trip and locks --------------------------------------------------
@asynccontextmanager
async def on_migration_db(
    db: MigrationDb, *, commit: bool = True
) -> AsyncIterator[AsyncConnection]:
    engine = create_async_engine(db.url, hide_parameters=True)
    try:
        async with engine.connect() as c:
            trans = await c.begin()
            yield c
            await (trans.commit() if commit else trans.rollback())
    finally:
        await engine.dispose()


def run(db: MigrationDb, *args: str) -> str:
    done = db.alembic(*args)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout + done.stderr


def app_tables(db: MigrationDb) -> list[str]:
    with db.connect() as c:
        rows = c.execute(
            "SELECT relname FROM pg_class WHERE relkind = 'r'"
            " AND relnamespace = 'app'::regnamespace AND relname <> 'alembic_version'"
        ).fetchall()
    return sorted(r[0] for r in rows)


def snapshot(db: MigrationDb, tables: list[str]) -> dict[str, list[tuple[str, str]]]:
    """Every row with its content and `xmin` (a rewritten row gets a new one)."""
    with db.connect() as c:
        out: dict[str, list[tuple[str, str]]] = {}
        for t in tables:
            sql: Any = f"SELECT to_jsonb(x)::text, x.xmin::text FROM app.{t} x ORDER BY 1"
            out[t] = c.execute(sql).fetchall()
        return out


def files(db: MigrationDb, tables: list[str]) -> dict[str, int]:
    """The data file of each table (a rewrite of the table gives a new one)."""
    with db.connect() as c:
        return {
            t: c.execute("SELECT pg_relation_filenode(%s::regclass)", (f"app.{t}",)).fetchone()[0]  # type: ignore[index]
            for t in tables
        }


async def seed_older_rows(db: MigrationDb) -> dict[str, Any]:
    """Rows as the database before 0013 holds them, committed."""
    async with on_migration_db(db) as c:
        ticket_id, message_id = await pg.add_ticket_message(c)
        user_id = await pg.add_user(c, ["supervisor"])
        pat_id, _ = await pg.add_pat(c, user_id)
        drafts = {
            status: await add_draft(c, ticket_id, message_id, version, status)
            for version, status in enumerate(("superseded", "ready", "held", "approved"), start=1)
        }
        for kind, draft_id in (("reply", drafts["ready"]), ("holding_reply", None)):
            await c.execute(
                text(
                    "INSERT INTO app.outbound_messages (ticket_id, message_id, kind,"
                    " template_version, to_addr, status, draft_id)"
                    " VALUES (:t, :m, :k, 'v', 'x@m7b3.example', 'sent', :d)"
                ),
                {"t": ticket_id, "m": message_id, "k": kind, "d": draft_id},
            )
        request = await pg.add_request(c, ticket_id, message_id)
        await c.execute(
            text(
                "INSERT INTO app.approval_decisions (approval_id, revision, user_id, decision,"
                " role_key, pat_id) VALUES (:a, 1, :u, 'approve', 'supervisor', :p)"
            ),
            {"a": request, "u": user_id, "p": pat_id},
        )
        await c.execute(
            text(
                "INSERT INTO app.notifications (recipient, kind, ticket_id)"
                " VALUES ('pool:specialist', 'handoff', :t)"
            ),
            {"t": ticket_id},
        )
        await c.execute(
            text(
                "INSERT INTO app.ticket_events (ticket_id, type, actor, payload)"
                " VALUES (:t, 'draft.held', 'system', CAST('{}' AS jsonb))"
            ),
            {"t": ticket_id},
        )
        doc = f"m7b3-{uuid.uuid4().hex[:12]}"
        document = (
            await c.execute(
                text(
                    "INSERT INTO app.kb_documents (doc_id, version, title, status,"
                    " effective_from, lang, tags, content_sha256) VALUES (:d, '1', 'T', 'draft',"
                    " now(), 'en', '{}', 'x') RETURNING id"
                ),
                {"d": doc},
            )
        ).scalar_one()
        await c.execute(
            text(
                "INSERT INTO app.kb_chunks (document_id, chunk_id, ordinal, section_path,"
                " heading, context_header, content, token_estimate, content_sha256, embedding,"
                " embedding_model) VALUES (:id, :c, 0, '{a}', 'h', 'h', 'c', 1, 'x',"
                " array_fill(0.5, ARRAY[1024])::vector, 'm')"
            ),
            {"id": document, "c": f"{doc}:1:000"},
        )
    return {
        "ticket_id": ticket_id,
        "message_id": message_id,
        "user_id": user_id,
        "pat_id": pat_id,
    }


async def seed_new_rows(db: MigrationDb, who: dict[str, Any]) -> dict[str, str]:
    """Rows only 0013 can hold. Returns the status each draft of a new status has after the
    downgrade: a released one whose mail has a row that did not fail is `ready` (what an
    automatically sent reply has) or `approved` (an approver's text), every other one `held`."""
    after: dict[str, str] = {}
    async with on_migration_db(db) as c:
        t, m = who["ticket_id"], who["message_id"]
        approver = f"user:{who['user_id']}"
        for version, (status, author, outbound, expected) in enumerate(
            (
                ("released", "agent", "sent", "ready"),
                ("released", "agent", "sending", "ready"),
                ("released", "agent", "failed", "held"),
                ("released", "agent", None, "held"),
                ("released", approver, "sent", "approved"),
                ("discarded", "agent", None, "held"),
            ),
            start=5,
        ):
            draft = await add_draft(c, t, m, version, status, author)
            after[str(draft)] = expected
            decision = "discard" if status == "discarded" else "release"
            await c.execute(text(INSERT_DECISION), decision_args(who, draft, decision=decision))
            if outbound is not None:
                await c.execute(
                    text(
                        "INSERT INTO app.outbound_messages (ticket_id, message_id, kind,"
                        " template_version, to_addr, status, draft_id)"
                        " VALUES (:t, :m, 'reply', 'v', 'x@m7b3.example', :s, :d)"
                    ),
                    {"t": t, "m": m, "s": outbound, "d": draft},
                )
        await c.execute(text(INSERT_SESSION), session_args(who))
        await c.execute(
            text(
                "INSERT INTO app.user_sessions (session_sha256, user_id, pat_id, expires_at,"
                " ended_at, end_reason) VALUES (:d, :u, :p, :e, now(), 'signed_out')"
            ),
            session_args(who),
        )
    return after


def with_statuses(rows: list[tuple[str, str]], statuses: dict[str, str]) -> list[tuple[str, str]]:
    """Draft rows with these statuses; the `xmin` of a row named in `statuses` is not compared."""
    out: list[tuple[str, str]] = []
    for content, xmin in rows:
        row = json.loads(content)
        if row["id"] in statuses:
            row["status"], xmin = statuses[row["id"]], ""
        out.append((json.dumps(row, sort_keys=True), xmin))
    return sorted(out)


def kb_grants(db: MigrationDb) -> set[tuple[str, str]]:
    with db.connect() as c:
        rows = c.execute(
            "SELECT table_name, column_name FROM information_schema.columns"
            " WHERE table_schema = 'app' AND table_name IN ('kb_documents', 'kb_chunks')"
            " AND has_column_privilege('app_api', format('app.%I', table_name), column_name,"
            " 'SELECT')"
        ).fetchall()
    return {(r[0], r[1]) for r in rows}


def test_the_revision_chains_onto_0012() -> None:
    assert str(mig.revisions()[REVISION].down_revision) == BEFORE


async def test_up_down_up_keeps_every_row(migration_db: MigrationDb) -> None:
    assert REVISION in mig.revisions(), "there is no migration 0013"
    run(migration_db, "upgrade", "head")
    run(migration_db, "downgrade", BEFORE)
    tables: list[str] = []
    try:
        who = await seed_older_rows(migration_db)
        tables = app_tables(migration_db)
        assert not set(NEW_TABLES) & set(tables)
        older, older_files = snapshot(migration_db, tables), files(migration_db, tables)

        run(migration_db, "upgrade", REVISION)  # 0014 adds a column to an older table
        assert snapshot(migration_db, tables) == older, "the upgrade changed an existing row"
        assert files(migration_db, tables) == older_files, "the upgrade rewrote a table"
        assert app_tables(migration_db) == sorted([*tables, *NEW_TABLES])
        assert REVISION in run(migration_db, "current")

        after = await seed_new_rows(migration_db, who)
        newer = snapshot(migration_db, tables)

        run(migration_db, "downgrade", BEFORE)
        assert app_tables(migration_db) == tables
        # no row is lost (a sent mail keeps its record); only the new statuses are replaced
        down = snapshot(migration_db, tables)
        drafts, newer_drafts = down.pop("reply_drafts"), newer.pop("reply_drafts")
        assert down == newer
        assert with_statuses(drafts, after) == with_statuses(newer_drafts, after)
        with migration_db.connect() as c:
            found = c.execute(
                "SELECT id::text, status FROM app.reply_drafts WHERE id = ANY (%s::uuid[])",
                (list(after),),
            ).fetchall()
        assert dict(found) == after
        assert kb_grants(migration_db) == set()
        async with on_migration_db(migration_db, commit=False) as c:
            for draft_status in NEW_STATUSES:
                message = await refused(
                    c,
                    INSERT_DRAFT,
                    id=uuid.uuid4(),
                    t=who["ticket_id"],
                    m=who["message_id"],
                    v=21,
                    status=draft_status,
                    author="agent",
                )
                assert "ck_reply_drafts_status" in message
        downgraded = snapshot(migration_db, tables)
    finally:
        run(migration_db, "upgrade", REVISION)
        upgraded = snapshot(migration_db, tables)
        run(migration_db, "upgrade", "head")

    assert upgraded == downgraded, "the second upgrade changed a row"
    assert snapshot(migration_db, list(NEW_TABLES)) == {t: [] for t in NEW_TABLES}
    async with on_migration_db(migration_db, commit=False) as c:
        for version, draft_status in enumerate(NEW_STATUSES, start=21):
            await add_draft(c, who["ticket_id"], who["message_id"], version, draft_status)
    assert kb_grants(migration_db) == {
        ("kb_documents", "doc_id"),
        ("kb_documents", "version"),
        ("kb_documents", "title"),
        ("kb_chunks", "chunk_id"),
        ("kb_chunks", "section_path"),
    }
    run(migration_db, "check")


async def test_the_upgrade_locks_only_the_tables_it_changes_or_references(
    migration_db: MigrationDb,
) -> None:
    """Nothing that blocks writes on any other table: the draft status (`reply_drafts`) and the
    foreign keys of the new tables (tickets, users, tokens) are all it may hold."""
    assert REVISION in mig.revisions(), "there is no migration 0013"
    run(migration_db, "upgrade", "head")
    run(migration_db, "downgrade", BEFORE)
    try:
        older = set(app_tables(migration_db))
        async with on_migration_db(migration_db, commit=False) as c:
            await c.execute(text("SET LOCAL lock_timeout = '5s'"))
            await mig.run_revision(c, REVISION, "upgrade")
            rows = await c.execute(
                text(
                    "SELECT k.relname FROM pg_locks l JOIN pg_class k ON k.oid = l.relation"
                    " WHERE l.pid = pg_backend_pid() AND k.relkind = 'r'"
                    " AND k.relnamespace = 'app'::regnamespace AND l.mode IN ('ShareLock',"
                    " 'ShareRowExclusiveLock', 'ExclusiveLock', 'AccessExclusiveLock')"
                )
            )
            locked = {r[0] for r in rows} & older
    finally:
        run(migration_db, "upgrade", "head")
    assert "reply_drafts" in locked
    assert locked <= {"reply_drafts", "tickets", "users", "personal_access_tokens"}, locked
