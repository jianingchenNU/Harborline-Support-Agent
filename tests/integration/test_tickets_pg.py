# ruff: noqa: PT012
"""common.tickets against the dev Postgres: tables, triggers, constraints, set_status.

Needs `make up` + `make migrate` (revision 0002 applied)."""

from __future__ import annotations

import importlib
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from common.config import Settings
from common.db import create_engine
from common.errors import Conflict
from fakes import deployed

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]


def _models() -> Any:
    return importlib.import_module("common.tickets.models")


def _status() -> Any:
    return importlib.import_module("common.tickets.status")


def _events() -> Any:
    return importlib.import_module("common.tickets.events")


def _service() -> Any:
    return importlib.import_module("common.tickets.service")


def _u() -> str:
    return uuid.uuid4().hex[:12]


@pytest.fixture
async def factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Sessions bound to ONE connection-level transaction that is rolled back at the end.

    Every `commit()` of the code under test only releases a savepoint, so nothing survives the
    test (`app.ticket_events` is append-only, committed events could never be removed). A failing
    statement is undone by the session's own `rollback()` (rollback to its savepoint), so the
    outer transaction stays usable. No test here needs a real COMMIT."""
    settings = Settings(_env_file=REPO_ROOT / ".env")  # pyright: ignore[reportCallIssue]
    eng = create_engine(deployed.checked_url(settings.database_url, "owner", "DATABASE_URL"))
    conn = await eng.connect()
    trans = await conn.begin()
    try:
        yield async_sessionmaker(
            bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
    finally:
        await trans.rollback()
        await conn.close()
        await eng.dispose()


async def _ticket(factory: async_sessionmaker[AsyncSession], **kw: Any) -> Any:
    t = _models().Ticket(**kw)
    async with factory() as s:
        s.add(t)
        await s.commit()
    return t


def _message(ticket_id: uuid.UUID, message_id: str | None = None, **kw: Any) -> Any:
    return _models().Message(
        ticket_id=ticket_id,
        direction=kw.pop("direction", "inbound"),
        message_id=message_id or f"<{_u()}@test>",
        from_addr="a@example.com",
        to_addrs=["support@harborline.example"],
        subject="hello",
        received_at=datetime.now(UTC),
        **kw,
    )


async def test_ticket_defaults(factory: async_sessionmaker[AsyncSession]) -> None:
    t1 = await _ticket(factory)
    t2 = await _ticket(factory)
    async with factory() as s:
        row = await s.get(_models().Ticket, t1.id)
        assert row is not None
        assert row.status == "new"
        assert row.flags == []
        assert row.buyer_id is None
        assert isinstance(row.ticket_no, int)
        assert row.ref == f"HL-#{row.ticket_no}"
        assert row.created_at.tzinfo is not None
    assert t2.ticket_no > t1.ticket_no


async def test_message_defaults_and_unique_message_id(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    t = await _ticket(factory)
    mid = f"<{_u()}@test>"
    async with factory() as s:
        s.add(_message(t.id, mid))
        await s.commit()
    async with factory() as s:
        m = (
            await s.execute(
                text("SELECT sender_verified, processed_at FROM app.messages WHERE message_id=:m"),
                {"m": mid},
            )
        ).one()
        assert m.sender_verified is False
        assert m.processed_at is None
    async with factory() as s:
        s.add(_message(t.id, mid))
        with pytest.raises(IntegrityError):
            await s.commit()


async def test_attachment_defaults(factory: async_sessionmaker[AsyncSession]) -> None:
    t = await _ticket(factory)
    msg = _message(t.id)
    att = _models().Attachment(
        message_id=msg.id, filename="a.jpg", mime="image/jpeg", size=3, sha256="0" * 64
    )
    async with factory() as s:
        s.add(msg)
        await s.flush()
        s.add(att)
        await s.commit()
        assert att.quarantined is False


async def test_append_event_inserts(factory: async_sessionmaker[AsyncSession]) -> None:
    t = await _ticket(factory)
    async with factory() as s:
        ev = await _events().append_event(
            s, ticket_id=t.id, type="x.test", actor="system", payload={"k": 1}, trace_id="tr"
        )
        await s.commit()
        assert ev.id is not None
        assert ev.at.tzinfo is not None
    async with factory() as s:
        row = (
            await s.execute(
                text("SELECT payload, actor FROM app.ticket_events WHERE id=:i"), {"i": ev.id}
            )
        ).one()
        assert row.payload == {"k": 1}
        assert row.actor == "system"


async def _event_id(factory: async_sessionmaker[AsyncSession]) -> int:
    t = await _ticket(factory)
    async with factory() as s:
        ev = await _events().append_event(s, ticket_id=t.id, type="x.test", actor="system")
        await s.commit()
        return int(ev.id)


async def _fails(
    factory: async_sessionmaker[AsyncSession], sql: str, params: dict[str, Any], needle: str
) -> None:
    async with factory() as s:
        with pytest.raises(DBAPIError) as ei:
            await s.execute(text(sql), params)
            await s.commit()
        assert needle in str(ei.value)
        await s.rollback()


async def test_events_append_only(factory: async_sessionmaker[AsyncSession]) -> None:
    eid = await _event_id(factory)
    await _fails(
        factory, "UPDATE app.ticket_events SET actor='x' WHERE id=:i", {"i": eid}, "append-only"
    )
    await _fails(factory, "DELETE FROM app.ticket_events WHERE id=:i", {"i": eid}, "append-only")
    await _fails(factory, "TRUNCATE app.ticket_events", {}, "append-only")
    async with factory() as s:
        n = (
            await s.execute(text("SELECT count(*) FROM app.ticket_events WHERE id=:i"), {"i": eid})
        ).scalar_one()
        assert n == 1


async def test_buyer_id_immutable(factory: async_sessionmaker[AsyncSession]) -> None:
    t = await _ticket(factory)
    upd = "UPDATE app.tickets SET buyer_id=:b WHERE id=:i"
    async with factory() as s:
        await s.execute(text(upd), {"b": "B-10421", "i": t.id})
        await s.commit()
    await _fails(factory, upd, {"b": "B-20977", "i": t.id}, "buyer_id is immutable")
    await _fails(factory, upd, {"b": None, "i": t.id}, "buyer_id is immutable")
    async with factory() as s:
        await s.execute(
            text("UPDATE app.tickets SET priority='high', buyer_id='B-10421' WHERE id=:i"),
            {"i": t.id},
        )
        await s.commit()
    async with factory() as s:
        row = (
            await s.execute(
                text("SELECT buyer_id, priority FROM app.tickets WHERE id=:i"), {"i": t.id}
            )
        ).one()
        assert (row.buyer_id, row.priority) == ("B-10421", "high")


async def test_set_status_writes_event(factory: async_sessionmaker[AsyncSession]) -> None:
    ts = _status().TicketStatus
    t = await _ticket(factory)
    async with factory() as s:
        ticket: Any = await s.get(_models().Ticket, t.id)
        await _service().set_status(s, ticket, ts.TRIAGED, actor="agent")
        await _service().set_status(
            s, ticket, ts.HUMAN_REVIEW, reason="low_confidence", actor="agent"
        )
        await s.commit()
    async with factory() as s:
        row = (
            await s.execute(
                text("SELECT status, status_reason FROM app.tickets WHERE id=:i"), {"i": t.id}
            )
        ).one()
        assert (row.status, row.status_reason) == ("human_review", "low_confidence")
        evs = (
            await s.execute(
                text(
                    "SELECT payload FROM app.ticket_events WHERE ticket_id=:i "
                    "AND type='ticket.status_changed' ORDER BY id"
                ),
                {"i": t.id},
            )
        ).all()
        assert [e.payload for e in evs] == [
            {"from": "new", "to": "triaged", "reason": None},
            {"from": "triaged", "to": "human_review", "reason": "low_confidence"},
        ]


async def test_set_status_illegal_changes_nothing(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    ts = _status().TicketStatus
    t = await _ticket(factory)
    async with factory() as s:
        ticket: Any = await s.get(_models().Ticket, t.id)
        with pytest.raises(Conflict):
            await _service().set_status(s, ticket, ts.RESOLVED, actor="agent")
        assert ticket.status == "new"
        await s.commit()
    async with factory() as s:
        st = (
            await s.execute(text("SELECT status FROM app.tickets WHERE id=:i"), {"i": t.id})
        ).scalar_one()
        n = (
            await s.execute(
                text("SELECT count(*) FROM app.ticket_events WHERE ticket_id=:i"), {"i": t.id}
            )
        ).scalar_one()
        assert (st, n) == ("new", 0)


async def test_check_constraints(factory: async_sessionmaker[AsyncSession]) -> None:
    t = await _ticket(factory)
    m = _message(t.id)
    async with factory() as s:
        s.add(m)
        await s.commit()
    for sql, p in [
        ("UPDATE app.tickets SET status='bogus' WHERE id=:i", {"i": t.id}),
        ("UPDATE app.messages SET direction='sideways' WHERE id=:i", {"i": m.id}),
    ]:
        async with factory() as s:
            with pytest.raises(IntegrityError):
                await s.execute(text(sql), p)
                await s.commit()
            await s.rollback()


async def test_session_scope_commit_and_rollback(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    scope = importlib.import_module("common.db").session_scope
    mid = f"<{_u()}@test>"
    t = await _ticket(factory)
    async with scope(factory) as s:
        s.add(_message(t.id, mid))
    async with factory() as s:
        assert (
            await s.execute(
                text("SELECT count(*) FROM app.messages WHERE message_id=:m"), {"m": mid}
            )
        ).scalar_one() == 1
    mid2 = f"<{_u()}@test>"
    with pytest.raises(RuntimeError):
        async with scope(factory) as s:
            s.add(_message(t.id, mid2))
            await s.flush()
            raise RuntimeError("boom")
    async with factory() as s:
        assert (
            await s.execute(
                text("SELECT count(*) FROM app.messages WHERE message_id=:m"), {"m": mid2}
            )
        ).scalar_one() == 0


async def test_migration_shape(factory: async_sessionmaker[AsyncSession]) -> None:
    async with factory() as s:
        tabs = {
            r[0]
            for r in await s.execute(
                text("SELECT table_name FROM information_schema.tables WHERE table_schema='app'")
            )
        }
        assert {"tickets", "messages", "attachments", "ticket_events"} <= tabs
        seq = (
            await s.execute(
                text(
                    "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                    "WHERE n.nspname='app' AND c.relname='ticket_no_seq' AND c.relkind='S'"
                )
            )
        ).scalar_one()
        assert seq == 1
        ver = (await s.execute(text("SELECT version_num FROM app.alembic_version"))).scalar_one()
        assert ver >= "0002"
