"""app: knowledge-base tables kb_documents and kb_chunks (pgvector + full-text), M4.2b.

`kb_chunks.embedding` is `vector(1024)` (bge-m3) with an HNSW index for cosine distance;
`kb_chunks.tsv` is a stored generated column (stemmed English plus unstemmed `simple` lexemes,
so codes such as 6912.00 match exactly) with a GIN index. At most one `published` version per
doc_id (partial unique index); every version, superseded ones included, keeps its chunks.

The extension `vector` is created by the database init script (infra/postgres/init, as the
superuser; the same compose service in CI). The role `app` that runs this migration is not
allowed to create it, so the upgrade stops with a clear message when it is missing.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Connection

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "app"
EMBEDDING_DIM = 1024
TSV_EXPRESSION = "to_tsvector('english', content) || to_tsvector('simple', content)"


def require_extension(connection: Connection, name: str) -> None:
    found = connection.execute(
        sa.text("SELECT 1 FROM pg_extension WHERE extname = :name"), {"name": name}
    ).scalar()
    if found is None:
        raise RuntimeError(
            f"extension {name} is missing in this database: a superuser must run"
            f" CREATE EXTENSION {name} (infra/postgres/init/10-databases.sh does it on a new"
            f" volume) before the app migration {revision}"
        )


def upgrade() -> None:
    require_extension(op.get_bind(), "vector")
    op.create_table(
        "kb_documents",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("doc_id", sa.Text(), nullable=False),
        sa.Column("version", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("effective_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lang", sa.Text(), nullable=False),
        sa.Column("tags", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("content_sha256", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'superseded')", name=op.f("ck_kb_documents_status")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kb_documents")),
        sa.UniqueConstraint("doc_id", "version", name="uq_kb_documents_doc_id_version"),
        schema=SCHEMA,
    )
    op.create_index(
        "uq_kb_documents_published_doc_id",
        "kb_documents",
        ["doc_id"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("status = 'published'"),
    )
    op.create_table(
        "kb_chunks",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_id", sa.Text(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("section_path", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("heading", sa.Text(), nullable=False),
        sa.Column("context_header", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("token_estimate", sa.Integer(), nullable=False),
        sa.Column("content_sha256", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(EMBEDDING_DIM), nullable=False),
        sa.Column("embedding_model", sa.Text(), nullable=False),
        sa.Column(
            "tsv",
            postgresql.TSVECTOR(),
            sa.Computed(TSV_EXPRESSION, persisted=True),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            [f"{SCHEMA}.kb_documents.id"],
            name=op.f("fk_kb_chunks_document_id_kb_documents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kb_chunks")),
        sa.UniqueConstraint("chunk_id", name=op.f("uq_kb_chunks_chunk_id")),
        sa.UniqueConstraint("document_id", "ordinal", name="uq_kb_chunks_document_id_ordinal"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_kb_chunks_embedding_hnsw",
        "kb_chunks",
        ["embedding"],
        schema=SCHEMA,
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index(
        "ix_kb_chunks_tsv_gin", "kb_chunks", ["tsv"], schema=SCHEMA, postgresql_using="gin"
    )


def downgrade() -> None:
    op.drop_table("kb_chunks", schema=SCHEMA)
    op.drop_table("kb_documents", schema=SCHEMA)
