"""app: fenced run lease, exactly-once node effects, runtime grants of the worker role (M5.1a).

* `ticket_run_leases` — one row per ticket (PK ticket_id): the run that holds the ticket
  (`holder`, `message_id`) and a fencing counter `fence` that grows on every takeover. Owner
  ruling B (2026-12-18): every node-effect transaction checks holder and fence and writes
  nothing when the lease was lost; the lease (5 min) outlasts the longest model call plus the
  tool timeout.
* `graph_node_effects` — the effect of a node, recorded once per (message_id, node, seq): a
  replayed node finds its effect instead of applying it twice.
* Role `app_worker` (created by pg-bootstrap, `make up`): the worker's runtime role. It owns
  nothing in `app` (no DDL, no TRUNCATE); it gets USAGE on the schema and DML on the tables it
  writes at runtime: SELECT/INSERT/UPDATE on tickets, messages, attachments; SELECT/INSERT on
  the append-only `ticket_events` and on `graph_node_effects`; SELECT/INSERT/UPDATE/DELETE on
  `ticket_run_leases`; SELECT on the KB tables. Default privileges of the migrating role give
  it SELECT/INSERT/UPDATE on tables (and USAGE/SELECT on sequences) created by later app
  migrations; a later migration revokes what a new table must not allow. The checkpoint schema
  `lg_checkpoints` belongs to `app_worker` and is not managed here (scripts/checkpoints_setup.py;
  owner ruling C: readable and writable by the worker role only).

Without the role the upgrade stops with a clear message.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Connection

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "app"
ROLE = "app_worker"

# Runtime grants of app_worker (identifiers are module constants, never input).
TABLE_GRANTS: tuple[tuple[str, str], ...] = (
    ("tickets", "SELECT, INSERT, UPDATE"),
    ("messages", "SELECT, INSERT, UPDATE"),
    ("attachments", "SELECT, INSERT, UPDATE"),
    ("ticket_events", "SELECT, INSERT"),
    ("ticket_run_leases", "SELECT, INSERT, UPDATE, DELETE"),
    ("graph_node_effects", "SELECT, INSERT"),
    ("kb_documents", "SELECT"),
    ("kb_chunks", "SELECT"),
)
SEQUENCES = ("ticket_no_seq", "ticket_events_id_seq")


def require_role(connection: Connection, role: str) -> None:
    """Raise when the database role does not exist (it is created by pg-bootstrap)."""
    found = connection.execute(
        sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role}
    ).scalar()
    if found is None:
        raise RuntimeError(
            f"role {role} is missing: run make up (pg-bootstrap creates it) before the app"
            f" migration {revision}, which grants it the worker's runtime privileges on {SCHEMA}"
        )


def upgrade() -> None:
    require_role(op.get_bind(), ROLE)
    op.create_table(
        "ticket_run_leases",
        sa.Column("ticket_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("holder", sa.Text(), nullable=False),
        sa.Column("fence", sa.BigInteger(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["ticket_id"],
            [f"{SCHEMA}.tickets.id"],
            name=op.f("fk_ticket_run_leases_ticket_id_tickets"),
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            [f"{SCHEMA}.messages.id"],
            name=op.f("fk_ticket_run_leases_message_id_messages"),
        ),
        sa.PrimaryKeyConstraint("ticket_id", name=op.f("pk_ticket_run_leases")),
        schema=SCHEMA,
    )
    op.create_table(
        "graph_node_effects",
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("node", sa.Text(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("update", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            [f"{SCHEMA}.messages.id"],
            name=op.f("fk_graph_node_effects_message_id_messages"),
        ),
        sa.PrimaryKeyConstraint("message_id", "node", "seq", name=op.f("pk_graph_node_effects")),
        schema=SCHEMA,
    )
    op.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {ROLE}")
    for table, privileges in TABLE_GRANTS:
        op.execute(f"GRANT {privileges} ON {SCHEMA}.{table} TO {ROLE}")
    for seq in SEQUENCES:
        op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {SCHEMA}.{seq} TO {ROLE}")
    # Tables and sequences created later by the migrating role (the owner of `app`).
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {SCHEMA}"
        f" GRANT SELECT, INSERT, UPDATE ON TABLES TO {ROLE}"
    )
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {SCHEMA} GRANT USAGE, SELECT ON SEQUENCES TO {ROLE}"
    )


def downgrade() -> None:
    require_role(op.get_bind(), ROLE)
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {SCHEMA}"  # noqa: S608 (module constants)
        f" REVOKE USAGE, SELECT ON SEQUENCES FROM {ROLE}"
    )
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {SCHEMA}"
        f" REVOKE SELECT, INSERT, UPDATE ON TABLES FROM {ROLE}"
    )
    op.drop_table("graph_node_effects", schema=SCHEMA)
    op.drop_table("ticket_run_leases", schema=SCHEMA)
    for seq in SEQUENCES:
        op.execute(f"REVOKE ALL ON SEQUENCE {SCHEMA}.{seq} FROM {ROLE}")
    for table, _ in TABLE_GRANTS:
        if table not in ("ticket_run_leases", "graph_node_effects"):
            op.execute(f"REVOKE ALL ON {SCHEMA}.{table} FROM {ROLE}")
    op.execute(f"REVOKE USAGE ON SCHEMA {SCHEMA} FROM {ROLE}")
