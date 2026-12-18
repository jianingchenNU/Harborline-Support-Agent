"""ORM models of the knowledge-base tables in schema `app` (plan §10; migration 0004)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from common.db import Base
from common.time import utcnow
from rag.documents import STATUSES
from rag.embedding import EMBEDDING_DIM

# Stemmed English plus unstemmed `simple` lexemes: codes and numbers (HS 6912.00, FOB) match
# exactly, ordinary words match by stem.
TSV_EXPRESSION = "to_tsvector('english', content) || to_tsvector('simple', content)"


class KbDocumentRow(Base):
    """One version of one document. At most one `published` version per doc_id."""

    __tablename__ = "kb_documents"
    __table_args__ = (
        CheckConstraint(f"status IN ({', '.join(repr(s) for s in STATUSES)})", name="status"),
        UniqueConstraint("doc_id", "version", name="uq_kb_documents_doc_id_version"),
        Index(
            "uq_kb_documents_published_doc_id",
            "doc_id",
            unique=True,
            postgresql_where=text("status = 'published'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(), primary_key=True, default=uuid4, server_default=text("gen_random_uuid()")
    )
    doc_id: Mapped[str] = mapped_column(Text())
    version: Mapped[str] = mapped_column(Text())
    title: Mapped[str] = mapped_column(Text())
    status: Mapped[str] = mapped_column(Text())
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lang: Mapped[str] = mapped_column(Text())
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text()))
    content_sha256: Mapped[str] = mapped_column(Text())  # of the source file
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class KbChunkRow(Base):
    __tablename__ = "kb_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "ordinal", name="uq_kb_chunks_document_id_ordinal"),
        Index(
            "ix_kb_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_kb_chunks_tsv_gin", "tsv", postgresql_using="gin"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(), primary_key=True, default=uuid4, server_default=text("gen_random_uuid()")
    )
    document_id: Mapped[UUID] = mapped_column(ForeignKey(KbDocumentRow.id, ondelete="CASCADE"))
    chunk_id: Mapped[str] = mapped_column(Text(), unique=True)
    ordinal: Mapped[int] = mapped_column(Integer())
    section_path: Mapped[list[str]] = mapped_column(ARRAY(Text()))
    heading: Mapped[str] = mapped_column(Text())
    context_header: Mapped[str] = mapped_column(Text())
    content: Mapped[str] = mapped_column(Text())  # context header + section text
    token_estimate: Mapped[int] = mapped_column(Integer())
    content_sha256: Mapped[str] = mapped_column(Text())
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM))
    embedding_model: Mapped[str] = mapped_column(Text())
    tsv: Mapped[str] = mapped_column(TSVECTOR(), Computed(TSV_EXPRESSION, persisted=True))


__all__ = ["TSV_EXPRESSION", "KbChunkRow", "KbDocumentRow"]
