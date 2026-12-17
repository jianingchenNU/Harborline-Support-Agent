"""app: read-only view ticket_photo_evidence for commerce-mcp (role mcp_app).

One row per attachment that counts as photo evidence of a ticket (contract:
specs/001-support-agent/contracts/mcp-tools.md "Photo evidence view"): an image, not quarantined,
whose vision category is exactly `damage`, on an inbound message whose own sender was verified for
the ticket's buyer. The view runs with its owner's rights (no `security_invoker`), so `mcp_app`
gets USAGE on schema `app` and SELECT on this view and on nothing else of the schema.

The role `mcp_app` is created by pg-bootstrap (`make up`), which therefore runs before this
migration; without the role the upgrade stops with a clear message.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "app"
VIEW = "ticket_photo_evidence"
ROLE = "mcp_app"


def require_role(connection: Connection, role: str) -> None:
    """Raise when the database role does not exist (it is created by pg-bootstrap)."""
    found = connection.execute(
        sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role}
    ).scalar()
    if found is None:
        raise RuntimeError(
            f"role {role} is missing: run make up (pg-bootstrap creates it) before the app"
            f" migration {revision}, which grants it SELECT on {SCHEMA}.{VIEW}"
        )


def _quoted(role: str) -> str:
    return '"' + role.replace('"', '""') + '"'


def upgrade() -> None:
    require_role(op.get_bind(), ROLE)
    role = _quoted(ROLE)
    # identifiers are module constants, never input (S608)
    op.execute(
        f"""
        CREATE VIEW {SCHEMA}.{VIEW} AS
        SELECT t.id AS ticket_id, t.buyer_id AS buyer_id, a.id AS attachment_id, a.sha256 AS sha256
        FROM {SCHEMA}.attachments a
        JOIN {SCHEMA}.messages m ON m.id = a.message_id
        JOIN {SCHEMA}.tickets t ON t.id = m.ticket_id
        WHERE t.buyer_id IS NOT NULL
          AND m.direction = 'inbound'
          AND m.sender_verified
          AND m.buyer_id = t.buyer_id
          AND NOT a.quarantined
          AND lower(a.mime) LIKE 'image/%'
          AND a.vision_summary ->> 'category' = 'damage'
        """  # noqa: S608
    )
    op.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {role}")
    op.execute(f"GRANT SELECT ON {SCHEMA}.{VIEW} TO {role}")


def downgrade() -> None:
    require_role(op.get_bind(), ROLE)
    role = _quoted(ROLE)
    op.execute(f"DROP VIEW IF EXISTS {SCHEMA}.{VIEW}")
    op.execute(f"REVOKE USAGE ON SCHEMA {SCHEMA} FROM {role}")
