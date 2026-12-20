# ruff: noqa: S608
"""Committed ticket/message/attachment rows on the dev Postgres for the M3.8 photo-evidence tests.

The role `mcp_app` cannot see the uncommitted rows of a test transaction, so these tests commit
rows as the owner role (`DATABASE_URL`) and delete them again in `cleanup()`. Only rows that carry
no `app.ticket_events` are created (that table is append-only: its rows, and so their tickets,
could never be removed). Every buyer id and message id is unique per test run.

Also: the engine of the runtime role `mcp_app` (`MCP_DATABASE_URL`) and the schema of the view
under test. The view columns are the interface of the task: `ticket_id, buyer_id, attachment_id,
sha256`.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from common.config import Settings
from common.db import create_engine
from fakes import deployed

REPO_ROOT = Path(__file__).resolve().parents[2]
VIEW = "app.ticket_photo_evidence"
DAMAGE: dict[str, str] = {"category": "damage", "description": "crushed corner"}
_UNSET: Any = object()


def uniq() -> str:
    return uuid.uuid4().hex[:12]


def settings() -> Settings:
    return Settings(_env_file=REPO_ROOT / ".env")  # pyright: ignore[reportCallIssue]


def owner_engine() -> AsyncEngine:
    return create_engine(deployed.checked_url(settings().database_url, "owner", "DATABASE_URL"))


def mcp_app_engine() -> AsyncEngine:
    secret = settings().mcp_database_url
    if secret is None:
        pytest.fail("MCP_DATABASE_URL is not configured (.env; run `make up`, `make migrate`)")
    return create_engine(deployed.checked_url(secret, "commerce-mcp", "MCP_DATABASE_URL"))


def sha(label: str) -> str:
    """A 64-hex digest that is unique per label (the tests never hash real bytes)."""
    import hashlib

    return hashlib.sha256(f"{label}-{uniq()}".encode()).hexdigest()


class CommittedRows:
    """Creates committed rows as the owner role; `cleanup()` removes every row it created."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.tickets: list[uuid.UUID] = []

    async def ticket(self, buyer_id: str | None) -> uuid.UUID:
        async with self.engine.begin() as c:
            row = await c.execute(
                text("INSERT INTO app.tickets (buyer_id) VALUES (:b) RETURNING id"),
                {"b": buyer_id},
            )
            tid: uuid.UUID = row.scalar_one()
        self.tickets.append(tid)
        return tid

    async def message(
        self,
        ticket: uuid.UUID,
        *,
        buyer_id: str | None,
        verified: bool = True,
        direction: str = "inbound",
    ) -> uuid.UUID:
        async with self.engine.begin() as c:
            row = await c.execute(
                text(
                    "INSERT INTO app.messages (ticket_id, direction, message_id, from_addr,"
                    " sender_verified, buyer_id, received_at)"
                    " VALUES (:t, :d, :m, 'x@example.com', :v, :b, now()) RETURNING id"
                ),
                {
                    "t": ticket,
                    "d": direction,
                    "m": f"<ev-{uniq()}@test>",
                    "v": verified,
                    "b": buyer_id,
                },
            )
            mid: uuid.UUID = row.scalar_one()
        return mid

    async def attach(
        self,
        message: uuid.UUID,
        *,
        digest: str | None = None,
        mime: str = "image/jpeg",
        summary: Any = _UNSET,
        quarantined: bool = False,
    ) -> tuple[uuid.UUID, str]:
        """An attachment row; `summary` defaults to category damage, `None` = vision failed.
        Returns (attachment id, sha256)."""
        digest = digest or sha("photo")
        value = DAMAGE if summary is _UNSET else summary
        async with self.engine.begin() as c:
            row = await c.execute(
                text(
                    "INSERT INTO app.attachments (message_id, filename, mime, size, sha256,"
                    " vision_summary, quarantined)"
                    " VALUES (:m, 'p.jpg', :mime, 10, :s, CAST(:v AS jsonb), :q) RETURNING id"
                ),
                {
                    "m": message,
                    "mime": mime,
                    "s": digest,
                    "v": None if value is None else json.dumps(value),
                    "q": quarantined,
                },
            )
            aid: uuid.UUID = row.scalar_one()
        return aid, digest

    async def photo(
        self,
        ticket: uuid.UUID,
        buyer_id: str | None,
        *,
        verified: bool = True,
        message_buyer: str | None = _UNSET,
        digest: str | None = None,
        **attach: Any,
    ) -> str:
        """One message of `ticket` with one attachment; returns the sha256."""
        mbuyer = buyer_id if message_buyer is _UNSET else message_buyer
        mid = await self.message(ticket, buyer_id=mbuyer, verified=verified)
        _, digest = await self.attach(mid, digest=digest, **attach)
        return digest

    async def cleanup(self) -> None:
        if not self.tickets:
            return
        async with self.engine.begin() as c:
            params = {"ids": self.tickets}
            await c.execute(
                text(
                    "DELETE FROM app.attachments WHERE message_id IN"
                    " (SELECT id FROM app.messages WHERE ticket_id = ANY(:ids))"
                ),
                params,
            )
            await c.execute(text("DELETE FROM app.messages WHERE ticket_id = ANY(:ids)"), params)
            await c.execute(text("DELETE FROM app.tickets WHERE id = ANY(:ids)"), params)
        self.tickets.clear()


@asynccontextmanager
async def committed_rows() -> AsyncIterator[CommittedRows]:
    engine = owner_engine()
    rows = CommittedRows(engine)
    try:
        yield rows
    finally:
        try:
            await rows.cleanup()
        finally:
            await engine.dispose()


async def view_rows(engine: AsyncEngine, ticket: uuid.UUID | str) -> list[dict[str, Any]]:
    """The view's rows for a ticket, read through `engine` (use mcp_app_engine())."""
    async with engine.connect() as c:
        res = await c.execute(
            text(
                f"SELECT ticket_id, buyer_id, attachment_id, sha256 FROM {VIEW}"
                " WHERE ticket_id = :t"
            ),
            {"t": ticket},
        )
        return [dict(r) for r in res.mappings()]
