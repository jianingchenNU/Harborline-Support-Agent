"""mcp: idempotency_keys.status gains "failed" and write_audit gains reason_code (M2 gate
round 2).

* "failed" (R6): the ERP refused the write definitively (ValidationError, PolicyRejected,
  NotFound, Conflict; never a timeout). The row stops reserving the buyer's 30-day auto cap and
  the same idempotency key may be retried with the same payload (a spent token stays spent).
* reason_code (R2): the request's reason code, so a deposit settlement on a cancelled order
  ("cancellation_settlement") is separable in the audit. ADD COLUMN without a default runs no
  UPDATE, so the append-only trigger does not fire.

No new grant: `mcp_app` already has SELECT/INSERT/UPDATE on idempotency_keys and SELECT/INSERT on
write_audit (table-level grants cover the new column).

Revision ID: m0004
Revises: m0003
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "m0004"
down_revision: str | Sequence[str] | None = "m0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "mcp"


def upgrade() -> None:
    op.drop_constraint("ck_idempotency_keys_status", "idempotency_keys", schema=SCHEMA)
    op.create_check_constraint(
        op.f("ck_idempotency_keys_status"),
        "idempotency_keys",
        "status IN ('pending', 'completed', 'failed')",
        schema=SCHEMA,
    )
    op.add_column("write_audit", sa.Column("reason_code", sa.Text(), nullable=True), schema=SCHEMA)


def downgrade() -> None:
    op.drop_column("write_audit", "reason_code", schema=SCHEMA)
    op.execute("UPDATE mcp.idempotency_keys SET status = 'pending' WHERE status = 'failed'")
    op.drop_constraint("ck_idempotency_keys_status", "idempotency_keys", schema=SCHEMA)
    op.create_check_constraint(
        op.f("ck_idempotency_keys_status"),
        "idempotency_keys",
        "status IN ('pending', 'completed')",
        schema=SCHEMA,
    )
