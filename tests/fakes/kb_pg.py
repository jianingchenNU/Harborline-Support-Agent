"""Shared helpers of the M4.3 integration tests: a rolled-back database transaction with empty
kb tables, synthetic documents built with `rag.documents.parse_document`, and ingestion with
`FakeEmbedder`. Needs `make up` + `make migrate` (revision 0004), like test_kb_ingest."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from common.config import Settings
from common.db import create_engine, session_scope
from fakes import deployed
from fakes.embedder import KB_DIR, REPO_ROOT, FakeEmbedder, rag_module

Factory = async_sessionmaker[AsyncSession]

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
V4_PREFIX = "claims-returns-policy:v4:"
V5_PREFIX = "claims-returns-policy:v5:"


@asynccontextmanager
async def open_factory() -> AsyncIterator[Factory]:
    """One connection-level transaction, rolled back at the end; the kb tables are emptied
    inside it first, so rows of a real `make kb-ingest` are neither seen nor touched."""
    settings = Settings(_env_file=REPO_ROOT / ".env")  # pyright: ignore[reportCallIssue]
    eng = create_engine(deployed.checked_url(settings.database_url, "owner", "DATABASE_URL"))
    conn = await eng.connect()
    trans = await conn.begin()
    try:
        fac = async_sessionmaker(
            bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        async with fac() as s:
            await s.execute(text("DELETE FROM app.kb_documents"))  # cascades; rolled back below
            await s.commit()
        yield fac
    finally:
        await trans.rollback()
        await conn.close()
        await eng.dispose()


def doc_text(
    doc_id: str,
    body: str,
    *,
    title: str = "Synthetic Guide",
    version: str = "v1",
    status: str = "published",
    effective_from: str = "2026-01-01",
    effective_to: str = "null",
) -> str:
    return (
        f"---\ndoc_id: {doc_id}\ntitle: {title}\nversion: {version}\nstatus: {status}\n"
        f"effective_from: {effective_from}\neffective_to: {effective_to}\nlang: en\n"
        f"tags: [synthetic]\n---\n# {title}\n\n{body}\n"
    )


def synthetic(doc_id: str, body: str, **kw: Any) -> Any:
    """A `KbDocument` with one `## Section` holding `body`."""
    return rag_module("documents").parse_document(
        doc_text(doc_id, f"## Section\n\n{body}", **kw), f"{doc_id}.md"
    )


def real_corpus() -> list[Any]:
    return rag_module("documents").load_directory(KB_DIR)


async def ingest(fac: Factory, docs: list[Any], embedder: Any | None = None) -> Any:
    async with session_scope(fac) as s:
        return await rag_module("ingest").ingest_documents(s, docs, embedder or FakeEmbedder())


async def all_chunk_ids(fac: Factory) -> list[str]:
    async with fac() as s:
        rows = await s.execute(text("SELECT chunk_id FROM app.kb_chunks ORDER BY chunk_id"))
        return [r[0] for r in rows.all()]


async def count(fac: Factory, sql: str, **params: Any) -> int:
    async with fac() as s:
        return int((await s.execute(text(sql), params)).scalar_one())


async def ids_where_content_like(
    fac: Factory, pattern: str, doc_id: str | None = None
) -> list[str]:
    async with fac() as s:
        rows = await s.execute(
            text(
                "SELECT c.chunk_id FROM app.kb_chunks c JOIN app.kb_documents d"
                " ON d.id = c.document_id WHERE c.content LIKE :p"
                " AND (CAST(:doc AS text) IS NULL OR d.doc_id = :doc) ORDER BY c.chunk_id"
            ),
            {"p": pattern, "doc": doc_id},
        )
        return [r[0] for r in rows.all()]
