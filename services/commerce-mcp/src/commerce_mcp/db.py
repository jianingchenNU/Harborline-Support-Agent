"""SQLAlchemy Core tables of schema `mcp` (own Alembic env: services/commerce-mcp/migrations).

Owned by role `mcp` (infra/postgres/bootstrap.sql), which runs the migrations; the runtime role
`mcp_app` gets only the grants of migration m0003 (plan §10). All timestamps are timestamptz (UTC).
`write_audit` is append-only: a trigger (in the migration) refuses UPDATE, DELETE and TRUNCATE.
"""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Identity,
    Index,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    false,
)
from sqlalchemy.dialects.postgresql import JSONB

from common.db import NAMING_CONVENTION

MCP_SCHEMA = "mcp"

metadata = MetaData(schema=MCP_SCHEMA, naming_convention=NAMING_CONVENTION)

idempotency_keys = Table(
    "idempotency_keys",
    metadata,
    Column("key", Text, primary_key=True),
    Column("tool", Text, nullable=False),
    Column("payload_hash", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("result", JSONB, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("completed_at", DateTime(timezone=True), nullable=True),
    Column("decision", Text, nullable=True),  # m0002
    # m0003 (M2 gate G4): an auto_approve row reserves its amount against the buyer's cap
    Column("buyer_id", Text, nullable=True),
    Column("amount_minor", BigInteger, nullable=True),
    Column("currency", String(3), nullable=True),
    # m0004 (round 2 R6): "failed" = the ERP refused definitively; the key may be retried
    CheckConstraint("status IN ('pending', 'completed', 'failed')", name="status"),
    Index("ix_idempotency_keys_buyer_id_created_at", "buyer_id", "created_at"),
)

approval_token_uses = Table(
    "approval_token_uses",
    metadata,
    Column("jti", Text, primary_key=True),
    Column("apr_id", Text, nullable=True),
    Column("idempotency_key", Text, nullable=False),
    Column("used_at", DateTime(timezone=True), nullable=False),
)

write_audit = Table(
    "write_audit",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("tool", Text, nullable=False),
    Column("tier", String(2), nullable=False),
    Column("acting_buyer_id", Text, nullable=False),
    Column("ticket_id", Text, nullable=False),
    Column("idempotency_key", Text, nullable=False),
    Column("entity_type", Text, nullable=False),
    Column("entity_id", Text, nullable=False),
    Column("outcome", Text, nullable=False),
    Column("error_type", Text, nullable=True),
    Column("decision", Text, nullable=True),
    Column("policy_id", Text, nullable=True),
    Column("policy_version", Text, nullable=True),
    Column("rule_ids", JSONB, nullable=False),
    Column("approvers", JSONB, nullable=False),
    Column("jti", Text, nullable=True),
    Column("apr_id", Text, nullable=True),
    Column("amount_minor", BigInteger, nullable=True),
    Column("currency", String(3), nullable=True),
    Column("recovered", Boolean, nullable=False, server_default=false()),  # m0002
    Column("reason_code", Text, nullable=True),  # m0004 (round 2 R2)
    Index("ix_write_audit_acting_buyer_id_at", "acting_buyer_id", "at"),
    Index("ix_write_audit_idempotency_key", "idempotency_key"),
)

claim_evidence = Table(
    "claim_evidence",
    metadata,
    Column("claim_id", Text, nullable=False),
    Column("uri", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint("claim_id", "uri", name="pk_claim_evidence"),
)

__all__ = [
    "MCP_SCHEMA",
    "approval_token_uses",
    "claim_evidence",
    "idempotency_keys",
    "metadata",
    "write_audit",
]
