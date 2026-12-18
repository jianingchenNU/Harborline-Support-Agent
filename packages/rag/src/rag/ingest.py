"""Ingest KB documents into `app.kb_documents` / `app.kb_chunks`.

Idempotent per (doc_id, version): a stored version with the same source hash whose chunks were
embedded by the same model is left alone. Everything is embedded before the first write, and
nothing is committed here, so an embedder failure leaves the caller's transaction clean.

CLI: `python -m rag.ingest --kb-dir kb` (`make kb-ingest`), one transaction.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.config import get_settings
from common.db import create_engine, make_session_factory, session_scope
from common.time import utcnow
from rag.chunking import Chunk, chunk_document
from rag.documents import KbDocument, KbDocumentError, check_batch, load_directory
from rag.embedding import EMBEDDING_DIM, Embedder, EmbedderUnavailable, TeiEmbedder
from rag.models import KbChunkRow, KbDocumentRow


@dataclass(frozen=True, slots=True)
class IngestReport:
    """Keys are `<doc_id>@<version>`."""

    indexed: tuple[str, ...]  # chunked, embedded and written in this run
    unchanged: tuple[str, ...]  # same source hash and embedding model: not touched
    status_updated: tuple[str, ...]  # stored versions set to `superseded` by a newer one
    chunks_written: int


async def _embed(embedder: Embedder, chunks: list[Chunk]) -> list[list[float]]:
    if not chunks:
        return []
    vectors = await embedder.embed([c.content for c in chunks])
    if len(vectors) != len(chunks) or any(len(v) != EMBEDDING_DIM for v in vectors):
        raise EmbedderUnavailable(
            f"embedder {embedder.model_id} did not return one {EMBEDDING_DIM}-dimensional"
            " vector per text"
        )
    return vectors


async def ingest_documents(
    session: AsyncSession, docs: Sequence[KbDocument], embedder: Embedder
) -> IngestReport:
    """Bring the stored state of `docs` up to date. Never commits."""
    batch = list(docs)
    check_batch(batch)
    if not batch:
        return IngestReport(indexed=(), unchanged=(), status_updated=(), chunks_written=0)

    rows = (
        await session.scalars(
            select(KbDocumentRow).where(KbDocumentRow.doc_id.in_({d.doc_id for d in batch}))
        )
    ).all()
    stored = {(r.doc_id, r.version): r for r in rows}
    models: dict[UUID, set[str]] = {}
    for document_id, model in await session.execute(
        select(KbChunkRow.document_id, KbChunkRow.embedding_model)
        .where(KbChunkRow.document_id.in_([r.id for r in rows]))
        .distinct()
    ):
        models.setdefault(document_id, set()).add(model)

    unchanged: list[str] = []
    changed: list[KbDocument] = []
    for doc in batch:
        row = stored.get((doc.doc_id, doc.version))
        if (
            row is not None
            and row.content_sha256 == doc.content_sha256
            and models.get(row.id, set()) == {embedder.model_id}
        ):
            unchanged.append(doc.key)
        else:
            changed.append(doc)

    # Embed everything first: a failure here happens before any write.
    chunks = {d.key: chunk_document(d) for d in changed}
    flat = [c for d in changed for c in chunks[d.key]]
    vectors = dict(zip((c.chunk_id for c in flat), await _embed(embedder, flat), strict=True))

    now = utcnow()
    # A newly published version ends every other stored published version of its doc_id
    # (before the new row is written: one published version per doc_id is a unique index).
    in_batch = {(d.doc_id, d.version) for d in changed}
    status_updated: list[str] = []
    for doc in changed:
        if doc.status != "published":
            continue
        for row in rows:
            if row.doc_id != doc.doc_id or row.status != "published":
                continue
            if (row.doc_id, row.version) in in_batch:
                continue  # rewritten below from its own source
            row.status = "superseded"
            if row.effective_to is None:
                row.effective_to = doc.effective_from
            row.updated_at = now
            status_updated.append(f"{row.doc_id}@{row.version}")
    await session.flush()

    # Versions that stop being published are written before the one that becomes published.
    for doc in sorted(changed, key=lambda d: d.status == "published"):
        row = stored.get((doc.doc_id, doc.version))
        if row is None:
            row = KbDocumentRow(doc_id=doc.doc_id, version=doc.version, created_at=now)
            session.add(row)
        else:
            await session.execute(delete(KbChunkRow).where(KbChunkRow.document_id == row.id))
        row.title = doc.title
        row.status = doc.status
        row.effective_from = doc.effective_from
        row.effective_to = doc.effective_to
        row.lang = doc.lang
        row.tags = list(doc.tags)
        row.content_sha256 = doc.content_sha256
        row.updated_at = now
        await session.flush()
        session.add_all(
            KbChunkRow(
                document_id=row.id,
                chunk_id=c.chunk_id,
                ordinal=c.ordinal,
                section_path=list(c.section_path),
                heading=c.heading,
                context_header=c.context_header,
                content=c.content,
                token_estimate=c.token_estimate,
                content_sha256=c.content_sha256,
                embedding=vectors[c.chunk_id],
                embedding_model=embedder.model_id,
            )
            for c in chunks[doc.key]
        )
        await session.flush()

    return IngestReport(
        indexed=tuple(d.key for d in changed),
        unchanged=tuple(unchanged),
        status_updated=tuple(status_updated),
        chunks_written=len(flat),
    )


async def _run(kb_dir: Path, tei_url: str, model: str, database_url: str) -> IngestReport:
    docs = load_directory(kb_dir)
    if not docs:
        raise KbDocumentError(f"no *.md documents under {kb_dir}")
    embedder = TeiEmbedder(tei_url, model)
    engine = create_engine(database_url)
    try:
        async with session_scope(make_session_factory(engine)) as session:
            return await ingest_documents(session, docs, embedder)
    finally:
        await engine.dispose()
        await embedder.aclose()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m rag.ingest",
        description="Chunk, embed (TEI) and store the KB documents; unchanged versions are"
        " skipped. One transaction: on any error nothing is written.",
    )
    parser.add_argument("--kb-dir", type=Path, default=Path("kb"), help="directory of *.md files")
    args = parser.parse_args(argv)
    settings = get_settings()
    if not settings.tei_embed_url:
        print(
            "kb-ingest: TEI_EMBED_URL is not set (run make env, then make up-rag)", file=sys.stderr
        )
        return 2
    try:
        report = asyncio.run(
            _run(
                args.kb_dir,
                settings.tei_embed_url,
                settings.embedding_model,
                settings.database_url.get_secret_value(),
            )
        )
    except KbDocumentError as exc:
        print(f"kb-ingest: invalid knowledge base: {exc}", file=sys.stderr)
        return 2
    except EmbedderUnavailable as exc:
        print(
            f"kb-ingest: the embedder at {settings.tei_embed_url} is unavailable, nothing was"
            f" written: {exc}",
            file=sys.stderr,
        )
        return 1
    print(f"model: {settings.embedding_model}")
    print(f"indexed ({len(report.indexed)}): {', '.join(report.indexed) or '-'}")
    print(f"unchanged ({len(report.unchanged)}): {', '.join(report.unchanged) or '-'}")
    print(
        f"status updated ({len(report.status_updated)}): {', '.join(report.status_updated) or '-'}"
    )
    print(f"chunks written: {report.chunks_written}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
