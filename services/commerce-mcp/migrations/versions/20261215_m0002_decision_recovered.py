"""mcp: idempotency_keys.decision (the policy decision a write ran under) and
write_audit.recovered (the result was recovered from the ERP ledger).

A recovered write is audited with its original decision, so an auto-approved write that timed out
after the ERP committed still counts toward the 30-day auto-approved cap (fail closed).

Revision ID: m0002
Revises: m0001
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "m0002"
down_revision: str | Sequence[str] | None = "m0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "mcp"


def upgrade() -> None:
    op.add_column(
        "idempotency_keys", sa.Column("decision", sa.Text(), nullable=True), schema=SCHEMA
    )
    # ADD COLUMN with a default does not fire the append-only row trigger (no UPDATE runs).
    op.add_column(
        "write_audit",
        sa.Column("recovered", sa.Boolean(), server_default=sa.false(), nullable=False),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("write_audit", "recovered", schema=SCHEMA)
    op.drop_column("idempotency_keys", "decision", schema=SCHEMA)
