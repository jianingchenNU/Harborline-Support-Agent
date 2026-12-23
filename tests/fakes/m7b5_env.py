# ruff: noqa: S608 - table and column names are written in the tests, never input
"""Rows for the read tests of the console (M7.B5), written by the owner under fresh ids."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy import text

from fakes.m54b_env import BUYER, Env, User

ROLES = ("specialist", "supervisor", "finance", "compliance", "admin")
T0 = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


async def columns(env: Env, table: str) -> dict[str, str]:
    """Column -> type of `app.<table>`, without the generated ones."""
    async with env.owner.connect() as c:
        rows = await c.execute(
            text(
                "SELECT column_name, udt_name FROM information_schema.columns WHERE"
                " table_schema = 'app' AND table_name = :t AND is_generated = 'NEVER'"
            ),
            {"t": table},
        )
        return {r.column_name: r.udt_name for r in rows}


async def insert(env: Env, table: str, **values: Any) -> Any:
    """One row of `app.<table>`; the value of a JSON column is sent as JSON. Returns the row's id
    (None for a table without one)."""
    types = await columns(env, table)
    cast = {k: types[k] for k in values if types[k] in ("jsonb", "vector")}
    marks = [f"CAST(:{k} AS {cast[k]})" if k in cast else f":{k}" for k in values]
    params = {k: json.dumps(v) if k in cast and v is not None else v for k, v in values.items()}
    names = ", ".join(f'"{k}"' for k in values)
    returning = " RETURNING id" if "id" in types else ""
    async with env.owner.begin() as c:
        result = await c.execute(
            text(f"INSERT INTO app.{table} ({names}) VALUES ({', '.join(marks)}){returning}"),
            params,
        )
        return result.scalar_one() if returning else None


_documents: list[uuid.UUID] = []  # written by `add_passage` in the present test


@pytest.fixture(autouse=True)
async def own_documents(env: Env) -> AsyncIterator[None]:
    """Removes the test's own KB documents: the replay of the KB suites refuses a knowledge base
    with a document that `kb/` does not have. Import it where `add_passage` is used."""
    _documents.clear()
    yield
    if _documents:
        await env.owner_sql("DELETE FROM app.kb_documents WHERE id = ANY(:ids)", ids=_documents)


async def add_passage(env: Env, doc_id: str, path: list[str], insert_: Any = insert) -> str:
    """Passage 1 of version v2 of a document, whose title is `path[0]`; returns its id."""
    document = await insert_(
        env, "kb_documents", doc_id=doc_id, version="v2", title=path[0], status="superseded",
        effective_from=T0, lang="en", tags=[], content_sha256="0",
    )  # fmt: skip
    _documents.append(document)
    chunk_id = f"{doc_id}:v2:001"
    await insert_(
        env, "kb_chunks", document_id=document, ordinal=1, chunk_id=chunk_id, section_path=path,
        heading=path[-1], context_header="", content="secret passage", token_estimate=1,
        content_sha256="0", embedding=[0.1] * 1024, embedding_model="m",
    )  # fmt: skip
    return chunk_id


async def add_ticket(env: Env, **values: Any) -> uuid.UUID:
    return await insert(
        env, "tickets", **{"status": "human_review", "status_reason": "autonomy_review",
                           "buyer_id": BUYER, **values},
    )  # fmt: skip


async def add_message(env: Env, ticket: uuid.UUID, minutes: int = 0, **values: Any) -> uuid.UUID:
    """A processed message of the ticket's verified buyer."""
    key = uuid.uuid4().hex[:12]
    address = f"anna-{key}@m7b5.example"
    row: dict[str, Any] = {
        "ticket_id": ticket,
        "direction": "inbound",
        "message_id": f"<{key}@m7b5.example>",
        "from_addr": address,
        "to_addrs": ["support@harborline.example"],
        "subject": "Broken cups",
        "body_text": "Twelve cups arrived broken.",
        "received_at": at(minutes),
        "processed_at": at(minutes + 1),
        "sender_verified": True,
        "buyer_id": BUYER,
        "auth_results": {"address": address, "verified": True, "reasons": []},
    }
    return await insert(env, "messages", **{**row, **values})


async def add_draft(
    env: Env, ticket: uuid.UUID, message: uuid.UUID, minutes: int = 2, **values: Any
) -> uuid.UUID:
    row: dict[str, Any] = {
        "ticket_id": ticket,
        "message_id": message,
        "version": 1,
        "kind": "reply",
        "language": "en",
        "subject": "Re: Broken cups",
        "body_text": "We are sorry about the cups.",
        "paragraphs": [],
        "status": "held",
        "author": "agent",
        "created_at": at(minutes),
    }
    return await insert(env, "reply_drafts", **{**row, **values})


async def add_event(
    env: Env,
    ticket: uuid.UUID,
    type_: str,
    payload: dict[str, Any],
    minutes: int = 3,
    **values: Any,
) -> int:
    row = {"actor": "system", "at": at(minutes), **values}
    return await insert(env, "ticket_events", ticket_id=ticket, type=type_, payload=payload, **row)


async def hold(
    env: Env, ticket: uuid.UUID, draft: uuid.UUID, reason: str | None, minutes: int = 3
) -> int:
    payload = {"draft_id": str(draft), "reason": reason}
    return await add_event(env, ticket, "draft.held", payload, minutes)


async def decide(
    env: Env, who: User, ticket: uuid.UUID, draft: uuid.UUID, decision: str, minutes: int
) -> None:
    await insert(
        env, "reply_decisions", draft_id=draft, ticket_id=ticket, user_id=who.id,
        pat_id=who.pat_id, decision=decision, hold_reason="autonomy_review", at=at(minutes),
    )  # fmt: skip


async def add_mail(
    env: Env, ticket: uuid.UUID, message: uuid.UUID, draft: uuid.UUID | None, status: str,
    to_addr: str = "x@m7b5.example",
) -> None:  # fmt: skip
    await insert(
        env, "outbound_messages", ticket_id=ticket, message_id=message, draft_id=draft,
        kind="reply", template_version="draft:1", to_addr=to_addr, status=status,
        claimed_at=datetime.now(UTC),
    )  # fmt: skip


async def held_ticket(env: Env, reason: str = "autonomy_review", **ticket: Any) -> tuple[Any, ...]:
    """(ticket, message, draft): the plain case that a specialist may release."""
    ticket_id = await add_ticket(env, **ticket)
    message = await add_message(env, ticket_id)
    draft = await add_draft(env, ticket_id, message)
    await hold(env, ticket_id, draft, reason)
    return ticket_id, message, draft


@contextmanager
def counted(env: Env) -> Iterator[list[str]]:
    """The statements the API sends while the block runs."""
    sent: list[str] = []

    def record(_c: Any, _cur: Any, statement: str, *_: Any) -> None:
        sent.append(statement)

    engine = env.api.sync_engine
    sa_event.listen(engine, "before_cursor_execute", record)
    try:
        yield sent
    finally:
        sa_event.remove(engine, "before_cursor_execute", record)
