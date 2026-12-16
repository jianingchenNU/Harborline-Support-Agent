"""mcp: the runtime role `mcp_app` and its grants (M2 gate G12); idempotency_keys.buyer_id /
amount_minor / currency so a pending auto-approved write reserves its amount against the
buyer's 30-day auto-approval cap (G4).

`mcp` owns the schema and runs migrations; commerce-mcp connects as `mcp_app` (created by
infra/postgres/bootstrap.sql) with exactly what PgMcpStore needs:

* idempotency_keys: SELECT, INSERT, UPDATE (complete / re-arm a pending row; never DELETE);
* approval_token_uses, claim_evidence: SELECT, INSERT;
* write_audit: SELECT, INSERT (+ USAGE on its identity sequence). It is not the owner, so it
  can neither UPDATE/DELETE/TRUNCATE the audit nor ALTER TABLE ... DISABLE TRIGGER, DROP, or
  CREATE anything in the schema.

Revision ID: m0003
Revises: m0002
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "m0003"
down_revision: str | Sequence[str] | None = "m0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "mcp"
RUNTIME_ROLE = "mcp_app"


def upgrade() -> None:
    # The runtime role is created by infra/postgres/bootstrap.sql (`make up`), not here: say so
    # instead of failing later on the first GRANT with a bare "role does not exist".
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mcp_app') THEN
                RAISE EXCEPTION 'role mcp_app is missing: run make up (pg-bootstrap, '
                    'infra/postgres/bootstrap.sql) before make migrate';
            END IF;
        END
        $$;
        """
    )
    op.add_column(
        "idempotency_keys", sa.Column("buyer_id", sa.Text(), nullable=True), schema=SCHEMA
    )
    op.add_column(
        "idempotency_keys", sa.Column("amount_minor", sa.BigInteger(), nullable=True), schema=SCHEMA
    )
    op.add_column(
        "idempotency_keys", sa.Column("currency", sa.String(length=3), nullable=True), schema=SCHEMA
    )
    op.create_index(
        "ix_idempotency_keys_buyer_id_created_at",
        "idempotency_keys",
        ["buyer_id", "created_at"],
        schema=SCHEMA,
    )
    r = RUNTIME_ROLE
    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {SCHEMA} FROM {r}")
    op.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {SCHEMA} FROM {r}")
    op.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {r}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {SCHEMA}.idempotency_keys TO {r}")
    op.execute(f"GRANT SELECT, INSERT ON {SCHEMA}.approval_token_uses TO {r}")
    op.execute(f"GRANT SELECT, INSERT ON {SCHEMA}.claim_evidence TO {r}")
    op.execute(f"GRANT SELECT, INSERT ON {SCHEMA}.write_audit TO {r}")
    op.execute(f"GRANT USAGE ON SEQUENCE {SCHEMA}.write_audit_id_seq TO {r}")


def downgrade() -> None:
    r = RUNTIME_ROLE
    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {SCHEMA} FROM {r}")
    op.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {SCHEMA} FROM {r}")
    op.execute(f"REVOKE USAGE ON SCHEMA {SCHEMA} FROM {r}")
    op.drop_index("ix_idempotency_keys_buyer_id_created_at", "idempotency_keys", schema=SCHEMA)
    op.drop_column("idempotency_keys", "currency", schema=SCHEMA)
    op.drop_column("idempotency_keys", "amount_minor", schema=SCHEMA)
    op.drop_column("idempotency_keys", "buyer_id", schema=SCHEMA)
