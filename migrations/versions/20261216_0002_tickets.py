"""app: tickets, messages, attachments, ticket_events (append-only), ticket_no sequence.

* `ticket_events` is append-only: triggers refuse UPDATE, DELETE and TRUNCATE.
* `tickets.buyer_id` is set once (NULL → value) and never changed afterwards (trigger): sender
  verification is per message, the ticket keeps the buyer of its first verified message
  (changelog v1.1.5).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateSequence, DropSequence

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "app"

STATUSES = (
    "new",
    "triaged",
    "in_progress",
    "awaiting_approval",
    "awaiting_customer",
    "resolved",
    "closed",
    "escalated",
    "human_review",
    "reopened",
)
DIRECTIONS = ("inbound", "outbound")

TICKET_NO_SEQ = sa.Sequence("ticket_no_seq", start=100001, schema=SCHEMA)


def _in_list(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _jsonb() -> postgresql.JSONB:
    return postgresql.JSONB(astext_type=sa.Text())


def _ts(name: str, *, nullable: bool = False, now: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.text("now()") if now else None,
        nullable=nullable,
    )


def upgrade() -> None:
    op.execute(CreateSequence(TICKET_NO_SEQ))
    op.create_table(
        "tickets",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "ticket_no",
            sa.BigInteger(),
            server_default=sa.text(f"nextval('{SCHEMA}.ticket_no_seq')"),
            nullable=False,
        ),
        sa.Column("status", sa.Text(), server_default="new", nullable=False),
        sa.Column("status_reason", sa.Text(), nullable=True),
        sa.Column("priority", sa.Text(), nullable=True),
        sa.Column("buyer_id", sa.Text(), nullable=True),
        sa.Column("contact_id", sa.Text(), nullable=True),
        sa.Column("language", sa.Text(), nullable=True),
        sa.Column("primary_intent", sa.Text(), nullable=True),
        sa.Column("assignee_id", sa.Text(), nullable=True),
        sa.Column("autonomy_snapshot", _jsonb(), nullable=True),
        sa.Column("flags", _jsonb(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
        _ts("sla_due_at", nullable=True),
        sa.CheckConstraint(_in_list("status", STATUSES), name=op.f("ck_tickets_status")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tickets")),
        sa.UniqueConstraint("ticket_no", name=op.f("uq_tickets_ticket_no")),
        schema=SCHEMA,
    )
    op.execute(f"ALTER SEQUENCE {SCHEMA}.ticket_no_seq OWNED BY {SCHEMA}.tickets.ticket_no")
    op.create_table(
        "messages",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("ticket_id", sa.Uuid(), nullable=False),
        sa.Column("direction", sa.Text(), nullable=False),
        sa.Column("channel", sa.Text(), server_default="email", nullable=False),
        sa.Column("message_id", sa.Text(), nullable=False),
        sa.Column("in_reply_to", sa.Text(), nullable=True),
        sa.Column("references", _jsonb(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("from_addr", sa.Text(), nullable=False),
        sa.Column("to_addrs", _jsonb(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("subject", sa.Text(), nullable=True),
        sa.Column("headers", _jsonb(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("body_text", sa.Text(), nullable=True),
        sa.Column("body_en", sa.Text(), nullable=True),
        sa.Column("language", sa.Text(), nullable=True),
        sa.Column("raw_uri", sa.Text(), nullable=True),
        sa.Column("raw_sha256", sa.Text(), nullable=True),
        sa.Column("auth_results", _jsonb(), nullable=True),
        sa.Column("sender_verified", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("contact_id", sa.Text(), nullable=True),
        sa.Column("buyer_id", sa.Text(), nullable=True),
        sa.Column("classification", _jsonb(), nullable=True),
        _ts("received_at"),
        _ts("processed_at", nullable=True),
        sa.CheckConstraint(_in_list("direction", DIRECTIONS), name=op.f("ck_messages_direction")),
        sa.ForeignKeyConstraint(
            ["ticket_id"], [f"{SCHEMA}.tickets.id"], name=op.f("fk_messages_ticket_id_tickets")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_messages")),
        sa.UniqueConstraint("message_id", name=op.f("uq_messages_message_id")),
        schema=SCHEMA,
    )
    op.create_index(op.f("ix_app_messages_ticket_id"), "messages", ["ticket_id"], schema=SCHEMA)
    op.create_index(op.f("ix_app_messages_in_reply_to"), "messages", ["in_reply_to"], schema=SCHEMA)
    op.create_table(
        "attachments",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("filename", sa.Text(), nullable=False),
        sa.Column("mime", sa.Text(), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("uri", sa.Text(), nullable=True),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("extracted_text", sa.Text(), nullable=True),
        sa.Column("vision_summary", _jsonb(), nullable=True),
        sa.Column("quarantined", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("quarantine_reason", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["message_id"],
            [f"{SCHEMA}.messages.id"],
            name=op.f("fk_attachments_message_id_messages"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attachments")),
        schema=SCHEMA,
    )
    op.create_index(
        op.f("ix_app_attachments_message_id"), "attachments", ["message_id"], schema=SCHEMA
    )
    op.create_table(
        "ticket_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("ticket_id", sa.Uuid(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("payload", _jsonb(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("policy_version", sa.Text(), nullable=True),
        sa.Column("trace_id", sa.Text(), nullable=True),
        _ts("at", now=True),
        sa.ForeignKeyConstraint(
            ["ticket_id"],
            [f"{SCHEMA}.tickets.id"],
            name=op.f("fk_ticket_events_ticket_id_tickets"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ticket_events")),
        schema=SCHEMA,
    )
    op.create_index(
        op.f("ix_app_ticket_events_ticket_id"), "ticket_events", ["ticket_id"], schema=SCHEMA
    )
    # ticket_events is append-only (constitution: audit trails are never rewritten).
    op.execute(
        f"""
        CREATE FUNCTION {SCHEMA}.ticket_events_append_only() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'app.ticket_events is append-only (% refused)', TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$
        """
    )
    op.execute(
        f"""
        CREATE TRIGGER ticket_events_no_update_delete
        BEFORE UPDATE OR DELETE ON {SCHEMA}.ticket_events
        FOR EACH ROW EXECUTE FUNCTION {SCHEMA}.ticket_events_append_only()
        """
    )
    op.execute(
        f"""
        CREATE TRIGGER ticket_events_no_truncate
        BEFORE TRUNCATE ON {SCHEMA}.ticket_events
        FOR EACH STATEMENT EXECUTE FUNCTION {SCHEMA}.ticket_events_append_only()
        """
    )
    # tickets.buyer_id: NULL → value once, then never changed (not to another buyer, not to NULL).
    op.execute(
        f"""
        CREATE FUNCTION {SCHEMA}.tickets_buyer_id_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'app.tickets.buyer_id is immutable once set (ticket %)', OLD.id
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$
        """
    )
    op.execute(
        f"""
        CREATE TRIGGER tickets_buyer_id_immutable
        BEFORE UPDATE ON {SCHEMA}.tickets
        FOR EACH ROW
        WHEN (OLD.buyer_id IS NOT NULL AND NEW.buyer_id IS DISTINCT FROM OLD.buyer_id)
        EXECUTE FUNCTION {SCHEMA}.tickets_buyer_id_immutable()
        """
    )


def downgrade() -> None:
    op.execute(f"DROP TRIGGER IF EXISTS tickets_buyer_id_immutable ON {SCHEMA}.tickets")
    op.execute(f"DROP FUNCTION IF EXISTS {SCHEMA}.tickets_buyer_id_immutable()")
    op.execute(f"DROP TRIGGER IF EXISTS ticket_events_no_truncate ON {SCHEMA}.ticket_events")
    op.execute(f"DROP TRIGGER IF EXISTS ticket_events_no_update_delete ON {SCHEMA}.ticket_events")
    op.execute(f"DROP FUNCTION IF EXISTS {SCHEMA}.ticket_events_append_only()")
    op.drop_index(op.f("ix_app_ticket_events_ticket_id"), table_name="ticket_events", schema=SCHEMA)
    op.drop_table("ticket_events", schema=SCHEMA)
    op.drop_index(op.f("ix_app_attachments_message_id"), table_name="attachments", schema=SCHEMA)
    op.drop_table("attachments", schema=SCHEMA)
    op.drop_index(op.f("ix_app_messages_in_reply_to"), table_name="messages", schema=SCHEMA)
    op.drop_index(op.f("ix_app_messages_ticket_id"), table_name="messages", schema=SCHEMA)
    op.drop_table("messages", schema=SCHEMA)
    op.drop_table("tickets", schema=SCHEMA)
    op.execute(DropSequence(TICKET_NO_SEQ, if_exists=True))
