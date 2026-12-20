"""rag tables (migration 0004) and rag.ingest against the dev Postgres (pgvector).

Needs `make up` + `make migrate` (revision 0004 applied). Every test runs inside one connection
-level transaction that is rolled back at the end; the fixture first empties the kb tables
inside that transaction, so rows of a real `make kb-ingest` are neither seen nor touched.

Owner decisions: "The validity filter runs inside each search branch" (M4.3), so ingestion
stores status and effective dates for every document, including the superseded v4. Timestamps
are timezone-aware UTC in storage. "No LLM call anywhere in ingestion."
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from common.config import Settings
from common.db import create_engine, session_scope
from fakes import deployed
from fakes.embedder import (
    EMBEDDING_DIM,
    KB_DIR,
    REPO_ROOT,
    FailingEmbedder,
    FakeEmbedder,
    rag_module,
)

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def factory() -> AsyncIterator[Factory]:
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


async def scalar(fac: Factory, sql: str, **params: Any) -> Any:
    async with fac() as s:
        return (await s.execute(text(sql), params)).scalar_one()


def vec_literal(n: int = EMBEDDING_DIM) -> str:
    return "[" + ",".join(["0.01"] * n) + "]"


async def add_document(
    fac: Factory,
    *,
    doc_id: str = "demo",
    version: str = "v1",
    status: str = "published",
    sha: str = "a" * 64,
) -> uuid.UUID:
    doc_pk = uuid.uuid4()
    async with fac() as s:
        await s.execute(
            text(
                "INSERT INTO app.kb_documents (id, doc_id, version, title, status, effective_from,"
                " effective_to, lang, tags, content_sha256, created_at, updated_at)"
                " VALUES (:id, :doc_id, :version, 'Demo', :status, now(), NULL, 'en',"
                " ARRAY['a','b'], :sha, now(), now())"
            ),
            {"id": doc_pk, "doc_id": doc_id, "version": version, "status": status, "sha": sha},
        )
        await s.commit()
    return doc_pk


async def add_chunk(
    fac: Factory,
    document_id: uuid.UUID,
    *,
    chunk_id: str | None = None,
    ordinal: int = 0,
    content: str = "Customs code 6912.00 and claims",
    embedding: str | None = None,
) -> None:
    async with fac() as s:
        await s.execute(
            text(
                "INSERT INTO app.kb_chunks (id, document_id, chunk_id, ordinal, section_path,"
                " heading, context_header, content, token_estimate, content_sha256, embedding,"
                " embedding_model) VALUES (:id, :doc, :cid, :ord, ARRAY['Demo','Sec'], 'Sec',"
                " 'hdr', :content, 10, :sha, CAST(:emb AS vector), 'fake')"
            ),
            {
                "id": uuid.uuid4(),
                "doc": document_id,
                "cid": chunk_id or f"demo:v1:{ordinal:03d}:{uuid.uuid4().hex[:6]}",
                "ord": ordinal,
                "content": content,
                "sha": "b" * 64,
                "emb": embedding or vec_literal(),
            },
        )
        await s.commit()


# --- schema -------------------------------------------------------------------------------------


async def test_tables_and_vector_column(factory: Factory) -> None:
    n = await scalar(
        factory,
        "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'app'"
        " AND table_name IN ('kb_documents', 'kb_chunks')",
    )
    assert n == 2
    typ = await scalar(
        factory,
        "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a"
        " WHERE a.attrelid = 'app.kb_chunks'::regclass AND a.attname = 'embedding'",
    )
    assert typ == "vector(1024)"
    doc = await add_document(factory)
    await add_chunk(factory, doc)
    assert await scalar(factory, "SELECT vector_dims(embedding) FROM app.kb_chunks") == 1024


async def test_three_dimensional_vector_is_rejected(factory: Factory) -> None:
    doc = await add_document(factory)
    with pytest.raises(DBAPIError):
        await add_chunk(factory, doc, embedding="[1,2,3]")


async def test_tsv_is_generated_from_content(factory: Factory) -> None:
    doc = await add_document(factory)
    await add_chunk(factory, doc, content="Customs code 6912.00 and claims")
    q = "SELECT count(*) FROM app.kb_chunks WHERE tsv @@ to_tsquery('{cfg}', '{term}')"
    assert await scalar(factory, q.format(cfg="simple", term="6912.00")) == 1
    assert await scalar(factory, q.format(cfg="english", term="claim")) == 1  # stemmed
    assert await scalar(factory, q.format(cfg="simple", term="nonexistentword")) == 0


async def test_only_one_published_version_per_doc_id(factory: Factory) -> None:
    await add_document(factory, version="v1", status="published")
    await add_document(factory, version="v0", status="superseded")  # allowed
    with pytest.raises(IntegrityError):
        await add_document(factory, version="v2", status="published")
    await add_document(factory, doc_id="other", version="v1", status="published")  # other doc_id


async def test_status_check_and_uniqueness(factory: Factory) -> None:
    doc = await add_document(factory)
    await add_chunk(factory, doc, chunk_id="demo:v1:000", ordinal=0)
    for call in (
        lambda: add_document(factory, version="v9", status="archived"),  # check constraint
        lambda: add_document(factory, version="v1", status="superseded"),  # (doc_id, version)
        lambda: add_chunk(factory, doc, chunk_id="demo:v1:000", ordinal=1),  # chunk_id unique
        lambda: add_chunk(factory, doc, chunk_id="demo:v1:xxx", ordinal=0),  # (document, ordinal)
    ):
        with pytest.raises(IntegrityError):
            await call()


async def test_deleting_a_document_deletes_its_chunks(factory: Factory) -> None:
    doc = await add_document(factory)
    await add_chunk(factory, doc, ordinal=0)
    await add_chunk(factory, doc, ordinal=1)
    assert await scalar(factory, "SELECT count(*) FROM app.kb_chunks") == 2
    async with factory() as s:
        await s.execute(text("DELETE FROM app.kb_documents WHERE id = :i"), {"i": doc})
        await s.commit()
    assert await scalar(factory, "SELECT count(*) FROM app.kb_chunks") == 0


async def test_hnsw_cosine_and_gin_indexes_exist(factory: Factory) -> None:
    async with factory() as s:
        defs = [
            r[0]
            for r in (
                await s.execute(
                    text(
                        "SELECT indexdef FROM pg_indexes"
                        " WHERE schemaname = 'app' AND tablename = 'kb_chunks'"
                    )
                )
            ).all()
        ]
    hnsw = [d for d in defs if "USING hnsw" in d]
    gin = [d for d in defs if "USING gin" in d]
    assert len(hnsw) == 1
    assert "vector_cosine_ops" in hnsw[0]
    assert "embedding" in hnsw[0]
    assert len(gin) == 1
    assert "tsv" in gin[0]


# --- ingest -------------------------------------------------------------------------------------


def corpus() -> list[Any]:
    return rag_module("documents").load_directory(KB_DIR)


def expected_chunks(docs: list[Any]) -> list[Any]:
    chunking = rag_module("chunking")
    return [c for d in docs for c in chunking.chunk_document(d)]


async def ingest(fac: Factory, docs: list[Any], embedder: Any) -> Any:
    async with session_scope(fac) as s:
        return await rag_module("ingest").ingest_documents(s, docs, embedder)


async def counts(fac: Factory) -> tuple[int, int]:
    return (
        await scalar(fac, "SELECT count(*) FROM app.kb_documents"),
        await scalar(fac, "SELECT count(*) FROM app.kb_chunks"),
    )


async def chunk_ids(fac: Factory) -> list[str]:
    async with fac() as s:
        rows = await s.execute(text("SELECT chunk_id FROM app.kb_chunks ORDER BY chunk_id"))
        return [r[0] for r in rows.all()]


async def test_ingest_real_corpus(factory: Factory) -> None:
    docs = corpus()
    emb = FakeEmbedder()
    report = await ingest(factory, docs, emb)
    want = expected_chunks(docs)

    assert len(report.indexed) == 14
    assert "claims-returns-policy@v4" in report.indexed
    assert "claims-returns-policy@v5" in report.indexed
    assert report.unchanged == ()
    assert report.status_updated == ()
    assert report.chunks_written == len(want)
    assert 60 <= report.chunks_written <= 130
    assert isinstance(report.indexed, tuple)

    assert await counts(factory) == (14, len(want))
    assert (
        await scalar(factory, "SELECT count(*) FROM app.kb_documents WHERE status='published'")
        == 13
    )
    assert (
        await scalar(factory, "SELECT count(*) FROM app.kb_documents WHERE status='superseded'")
        == 1
    )
    assert await chunk_ids(factory) == sorted(c.chunk_id for c in want)
    assert sorted(emb.embedded_texts) == sorted(c.content for c in want)
    assert await scalar(factory, "SELECT count(DISTINCT embedding_model) FROM app.kb_chunks") == 1
    assert await scalar(factory, "SELECT min(embedding_model) FROM app.kb_chunks") == emb.model_id
    assert await scalar(factory, "SELECT min(vector_dims(embedding)) FROM app.kb_chunks") == 1024


async def test_documents_store_status_and_dates_in_utc(factory: Factory) -> None:
    await ingest(factory, corpus(), FakeEmbedder())
    async with factory() as s:
        rows = (
            await s.execute(
                text(
                    "SELECT doc_id, version, status, effective_from, effective_to, lang, tags,"
                    " content_sha256 FROM app.kb_documents ORDER BY doc_id, version"
                )
            )
        ).all()
    by_key = {(r.doc_id, r.version): r for r in rows}
    for r in rows:
        assert r.effective_from.utcoffset() == timedelta(0)
        assert len(r.content_sha256) == 64
    v4 = by_key[("claims-returns-policy", "v4")]
    assert v4.status == "superseded"
    assert v4.effective_to == datetime(2026, 10, 1, tzinfo=UTC)
    v5 = by_key[("claims-returns-policy", "v5")]
    assert v5.status == "published"
    assert v5.effective_from == datetime(2026, 10, 1, tzinfo=UTC)
    assert v5.effective_to is None
    inco = by_key[("incoterms-guide", "v3")]
    assert inco.effective_from == datetime(2026, 2, 1, tzinfo=UTC)
    assert inco.lang == "en"
    assert "incoterms" in inco.tags


async def test_superseded_document_chunks_are_stored(factory: Factory) -> None:
    await ingest(factory, corpus(), FakeEmbedder())
    n = await scalar(
        factory,
        "SELECT count(*) FROM app.kb_chunks c JOIN app.kb_documents d ON d.id = c.document_id"
        " WHERE d.doc_id = 'claims-returns-policy' AND d.version = 'v4'"
        " AND c.context_header LIKE '%to 2026-10-01%'",
    )
    assert n > 0


async def test_second_run_embeds_nothing(factory: Factory) -> None:
    docs = corpus()
    await ingest(factory, docs, FakeEmbedder())
    before = (await counts(factory), await chunk_ids(factory))
    emb = FakeEmbedder()
    report = await ingest(factory, docs, emb)
    assert emb.calls == [] or all(c == [] for c in emb.calls)
    assert report.indexed == ()
    assert len(report.unchanged) == 14
    assert report.chunks_written == 0
    assert (await counts(factory), await chunk_ids(factory)) == before


async def test_changed_content_replaces_the_chunks_of_that_document_only(
    factory: Factory,
) -> None:
    docs = corpus()
    await ingest(factory, docs, FakeEmbedder())
    target = next(d for d in docs if d.doc_id == "customs-faq")
    changed = dataclasses.replace(
        target,
        body=target.body + "\n## Brand new section\n\nA new answer about broker fees.\n",
        content_sha256="c" * 64,
    )
    docs2 = [changed if d is target else d for d in docs]
    emb = FakeEmbedder()
    report = await ingest(factory, docs2, emb)
    assert report.indexed == ("customs-faq@v2",)
    assert len(report.unchanged) == 13
    new_chunks = rag_module("chunking").chunk_document(changed)
    assert report.chunks_written == len(new_chunks)
    assert sorted(emb.embedded_texts) == sorted(c.content for c in new_chunks)
    assert await counts(factory) == (14, len(expected_chunks(docs)) + 1)
    assert (
        await scalar(
            factory,
            "SELECT count(*) FROM app.kb_chunks WHERE content LIKE '%broker fees%'",
        )
        == 1
    )
    stored = await scalar(
        factory, "SELECT content_sha256 FROM app.kb_documents WHERE doc_id = 'customs-faq'"
    )
    assert stored == "c" * 64


async def test_a_different_embedding_model_reindexes_everything(factory: Factory) -> None:
    docs = corpus()
    await ingest(factory, docs, FakeEmbedder())
    emb = FakeEmbedder(model_id="fake-embedder-v2")
    report = await ingest(factory, docs, emb)
    assert len(report.indexed) == 14
    assert report.unchanged == ()
    assert await counts(factory) == (14, len(expected_chunks(docs)))
    assert await scalar(factory, "SELECT count(DISTINCT embedding_model) FROM app.kb_chunks") == 1
    assert await scalar(factory, "SELECT min(embedding_model) FROM app.kb_chunks") == (
        "fake-embedder-v2"
    )


async def test_embedder_failure_leaves_the_database_unchanged(factory: Factory) -> None:
    docs = corpus()
    first = next(d for d in docs if d.doc_id == "incoterms-guide")
    second = next(d for d in docs if d.doc_id == "customs-faq")
    emb = FailingEmbedder(marker="(customs-faq v2)")
    with pytest.raises(rag_module("embedding").EmbedderUnavailable):
        await ingest(factory, [first, second], emb)
    assert await counts(factory) == (0, 0)


async def test_embedder_failure_keeps_the_previously_stored_version(factory: Factory) -> None:
    docs = corpus()
    first = next(d for d in docs if d.doc_id == "incoterms-guide")
    second = next(d for d in docs if d.doc_id == "customs-faq")
    await ingest(factory, [first], FakeEmbedder())
    before = (await counts(factory), await chunk_ids(factory))
    changed_first = dataclasses.replace(
        first, body=first.body + "\n## Extra\n\nExtra.\n", content_sha256="d" * 64
    )
    with pytest.raises(rag_module("embedding").EmbedderUnavailable):
        await ingest(factory, [changed_first, second], FailingEmbedder(marker="(customs-faq v2)"))
    assert (await counts(factory), await chunk_ids(factory)) == before
    stored = await scalar(
        factory, "SELECT content_sha256 FROM app.kb_documents WHERE doc_id = 'incoterms-guide'"
    )
    assert stored == first.content_sha256


async def test_publishing_v5_supersedes_a_stored_published_v4(factory: Factory) -> None:
    docs = corpus()
    v4 = next(d for d in docs if (d.doc_id, d.version) == ("claims-returns-policy", "v4"))
    v5 = next(d for d in docs if (d.doc_id, d.version) == ("claims-returns-policy", "v5"))
    live_v4 = dataclasses.replace(v4, status="published", effective_to=None)
    await ingest(factory, [live_v4], FakeEmbedder())
    assert (
        await scalar(factory, "SELECT status FROM app.kb_documents WHERE version = 'v4'")
        == "published"
    )

    report = await ingest(factory, [v5], FakeEmbedder())
    assert report.indexed == ("claims-returns-policy@v5",)
    assert report.status_updated == ("claims-returns-policy@v4",)
    async with factory() as s:
        row = (
            await s.execute(
                text("SELECT status, effective_to FROM app.kb_documents WHERE version = 'v4'")
            )
        ).one()
    assert row.status == "superseded"
    assert row.effective_to == v5.effective_from
    assert row.effective_to.tzinfo is not None
    assert (
        await scalar(factory, "SELECT count(*) FROM app.kb_documents WHERE status = 'published'")
        == 1
    )


async def test_supersede_keeps_an_effective_to_that_is_already_set(factory: Factory) -> None:
    docs = corpus()
    v4 = next(d for d in docs if (d.doc_id, d.version) == ("claims-returns-policy", "v4"))
    v5 = next(d for d in docs if (d.doc_id, d.version) == ("claims-returns-policy", "v5"))
    ends = datetime(2026, 9, 15, tzinfo=UTC)
    await ingest(
        factory, [dataclasses.replace(v4, status="published", effective_to=ends)], FakeEmbedder()
    )
    report = await ingest(factory, [v5], FakeEmbedder())
    assert report.status_updated == ("claims-returns-policy@v4",)
    assert (
        await scalar(factory, "SELECT effective_to FROM app.kb_documents WHERE version = 'v4'")
        == ends
    )


async def test_empty_batch(factory: Factory) -> None:
    emb = FakeEmbedder()
    report = await ingest(factory, [], emb)
    assert report.indexed == ()
    assert report.unchanged == ()
    assert report.status_updated == ()
    assert report.chunks_written == 0
    assert emb.embedded_texts == []
