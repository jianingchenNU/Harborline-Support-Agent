"""mcp: idempotency_keys, approval_token_uses, write_audit (append-only), claim_evidence.

Revision ID: m0001
Revises:
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "m0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "mcp"


def upgrade() -> None:
    op.create_table(
        "idempotency_keys",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("tool", sa.Text(), nullable=False),
        sa.Column("payload_hash", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'completed')", name=op.f("ck_idempotency_keys_status")
        ),
        sa.PrimaryKeyConstraint("key", name="pk_idempotency_keys"),
        schema=SCHEMA,
    )
    op.create_table(
        "approval_token_uses",
        sa.Column("jti", sa.Text(), nullable=False),
        sa.Column("apr_id", sa.Text(), nullable=True),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("jti", name="pk_approval_token_uses"),
        schema=SCHEMA,
    )
    op.create_table(
        "write_audit",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tool", sa.Text(), nullable=False),
        sa.Column("tier", sa.String(length=2), nullable=False),
        sa.Column("acting_buyer_id", sa.Text(), nullable=False),
        sa.Column("ticket_id", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("entity_id", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("error_type", sa.Text(), nullable=True),
        sa.Column("decision", sa.Text(), nullable=True),
        sa.Column("policy_id", sa.Text(), nullable=True),
        sa.Column("policy_version", sa.Text(), nullable=True),
        sa.Column("rule_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("approvers", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("jti", sa.Text(), nullable=True),
        sa.Column("apr_id", sa.Text(), nullable=True),
        sa.Column("amount_minor", sa.BigInteger(), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_write_audit"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_write_audit_acting_buyer_id_at",
        "write_audit",
        ["acting_buyer_id", "at"],
        schema=SCHEMA,
    )
    op.create_index(
        "ix_write_audit_idempotency_key", "write_audit", ["idempotency_key"], schema=SCHEMA
    )
    op.create_table(
        "claim_evidence",
        sa.Column("claim_id", sa.Text(), nullable=False),
        sa.Column("uri", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("claim_id", "uri", name="pk_claim_evidence"),
        schema=SCHEMA,
    )
    # write_audit is append-only (constitution: audit trails are never rewritten).
    op.execute(
        f"""
        CREATE FUNCTION {SCHEMA}.write_audit_append_only() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'mcp.write_audit is append-only (% refused)', TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$
        """
    )
    op.execute(
        f"""
        CREATE TRIGGER write_audit_no_update_delete
        BEFORE UPDATE OR DELETE ON {SCHEMA}.write_audit
        FOR EACH ROW EXECUTE FUNCTION {SCHEMA}.write_audit_append_only()
        """
    )
    op.execute(
        f"""
        CREATE TRIGGER write_audit_no_truncate
        BEFORE TRUNCATE ON {SCHEMA}.write_audit
        FOR EACH STATEMENT EXECUTE FUNCTION {SCHEMA}.write_audit_append_only()
        """
    )


def downgrade() -> None:
    op.execute(f"DROP TRIGGER IF EXISTS write_audit_no_truncate ON {SCHEMA}.write_audit")
    op.execute(f"DROP TRIGGER IF EXISTS write_audit_no_update_delete ON {SCHEMA}.write_audit")
    op.execute(f"DROP FUNCTION IF EXISTS {SCHEMA}.write_audit_append_only()")
    op.drop_table("claim_evidence", schema=SCHEMA)
    op.drop_index("ix_write_audit_idempotency_key", table_name="write_audit", schema=SCHEMA)
    op.drop_index("ix_write_audit_acting_buyer_id_at", table_name="write_audit", schema=SCHEMA)
    op.drop_table("write_audit", schema=SCHEMA)
    op.drop_table("approval_token_uses", schema=SCHEMA)
    op.drop_table("idempotency_keys", schema=SCHEMA)
