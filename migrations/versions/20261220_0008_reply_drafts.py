# ruff: noqa: S608 - the interpolated names are module constants, never input
"""app: reply drafts; outbound rows of kind 'reply'; document follow-up notifications (M6.1).

m6-plan "Migration 0008" (owner ruling): "`app.reply_drafts`, plus `outbound_messages.kind
'reply'` and `draft_id`, with grants."

* `app.reply_drafts`: one row per version of the reply drafted for a message (unique
  (message_id, version), version >= 1); kind reply | clarifying_question | decline; status
  ready | held | superseded | approved; author `agent` or `user:<uuid>` (an approver's text,
  change F) with `edited_by`. A version's text never changes: both runtime roles hold SELECT,
  INSERT and UPDATE of `status` only; no DELETE, no TRUNCATE.
* `outbound_messages.kind` accepts 'reply' and gets `draft_id` (FK to the draft it sends; M6.3
  writes these rows). The unique holding reply per ticket is unchanged.
* `notifications.kind` accepts `document_followup` (features/05 "Document not yet issued": a
  follow-up task for the documentation team, recipient `pool:documentation`).

The upgrade updates or deletes no row.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-20
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

S = "app"
API = "app_api"
WORKER = "app_worker"
NOTIFICATION_KINDS_0006 = ("approval_reminder", "approval_reassigned", "escalation")
NOTIFICATION_KINDS = (*NOTIFICATION_KINDS_0006, "document_followup")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _run(sql: str) -> None:
    """One statement per call (asyncpg prepares one statement at a time); no statement here
    holds a `;` of its own."""
    for statement in sql.split(";\n"):
        if statement.strip():
            op.execute(statement.strip().removesuffix(";"))


def upgrade() -> None:
    _run(
        f"""
CREATE TABLE {S}.reply_drafts (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticket_id uuid NOT NULL,
    message_id uuid NOT NULL,
    version integer NOT NULL,
    kind text NOT NULL,
    language text NOT NULL,
    subject text NOT NULL,
    body_text text NOT NULL,
    paragraphs jsonb NOT NULL,
    citations jsonb DEFAULT '[]'::jsonb NOT NULL,
    commitments jsonb DEFAULT '[]'::jsonb NOT NULL,
    status text NOT NULL,
    author text NOT NULL,
    edited_by uuid,
    created_at timestamptz DEFAULT now() NOT NULL,
    CONSTRAINT pk_reply_drafts PRIMARY KEY (id),
    CONSTRAINT fk_reply_drafts_ticket_id_tickets FOREIGN KEY (ticket_id)
        REFERENCES {S}.tickets (id),
    CONSTRAINT fk_reply_drafts_message_id_messages FOREIGN KEY (message_id)
        REFERENCES {S}.messages (id),
    CONSTRAINT fk_reply_drafts_edited_by_users FOREIGN KEY (edited_by)
        REFERENCES {S}.users (id),
    CONSTRAINT uq_reply_drafts_version UNIQUE (message_id, version),
    CONSTRAINT ck_reply_drafts_version CHECK (version >= 1),
    CONSTRAINT ck_reply_drafts_kind
        CHECK ({_in("kind", ("reply", "clarifying_question", "decline"))}),
    CONSTRAINT ck_reply_drafts_status
        CHECK ({_in("status", ("ready", "held", "superseded", "approved"))}),
    CONSTRAINT ck_reply_drafts_author CHECK (
        author = 'agent' OR author ~ '^user:[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}$'
    )
);
CREATE INDEX ix_app_reply_drafts_ticket_id ON {S}.reply_drafts (ticket_id);
REVOKE ALL ON {S}.reply_drafts FROM PUBLIC;
GRANT SELECT, INSERT ON {S}.reply_drafts TO {API}, {WORKER};
GRANT UPDATE (status) ON {S}.reply_drafts TO {API}, {WORKER};
ALTER TABLE {S}.outbound_messages ADD COLUMN draft_id uuid;
ALTER TABLE {S}.outbound_messages ADD CONSTRAINT fk_outbound_messages_draft_id_reply_drafts
    FOREIGN KEY (draft_id) REFERENCES {S}.reply_drafts (id);
ALTER TABLE {S}.outbound_messages DROP CONSTRAINT ck_outbound_messages_kind;
ALTER TABLE {S}.outbound_messages ADD CONSTRAINT ck_outbound_messages_kind
    CHECK ({_in("kind", ("holding_reply", "reply"))});
ALTER TABLE {S}.notifications DROP CONSTRAINT ck_notifications_kind;
ALTER TABLE {S}.notifications ADD CONSTRAINT ck_notifications_kind
    CHECK ({_in("kind", NOTIFICATION_KINDS)});
"""
    )


def downgrade() -> None:
    # 0007's constraints cannot hold the new kinds, so their rows are discarded first (as 0006's
    # own downgrade discards its tables).
    _run(
        f"""
DELETE FROM {S}.notifications WHERE kind = 'document_followup';
ALTER TABLE {S}.notifications DROP CONSTRAINT ck_notifications_kind;
ALTER TABLE {S}.notifications ADD CONSTRAINT ck_notifications_kind
    CHECK ({_in("kind", NOTIFICATION_KINDS_0006)});
DELETE FROM {S}.outbound_messages WHERE kind = 'reply';
ALTER TABLE {S}.outbound_messages DROP CONSTRAINT ck_outbound_messages_kind;
ALTER TABLE {S}.outbound_messages ADD CONSTRAINT ck_outbound_messages_kind
    CHECK (kind = 'holding_reply');
ALTER TABLE {S}.outbound_messages DROP CONSTRAINT fk_outbound_messages_draft_id_reply_drafts;
ALTER TABLE {S}.outbound_messages DROP COLUMN draft_id;
DROP TABLE {S}.reply_drafts;
"""
    )
