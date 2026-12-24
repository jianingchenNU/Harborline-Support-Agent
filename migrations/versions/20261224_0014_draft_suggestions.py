"""app: drafts on request, and the facts a draft was written from (M8.0, M8.0b).

* `reply_drafts.facts jsonb` (nullable): the facts the model check judges a text against,
  [{"id", "content"}], written with the draft. NULL on an older draft. No grant is added: the
  table grants of 0008 cover the column, and nobody may update it.
* `draft_suggestions`: a draft a person asked for on a ticket they have taken. The API inserts
  the request (`queued`), the worker's job writes the result (`ready` or `failed`). It is no
  version of the reply: a person's own reply is stored in `reply_drafts` as before.

The upgrade changes no row. The downgrade drops the table and the column.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

T = "app.draft_suggestions"


def upgrade() -> None:
    op.add_column("reply_drafts", sa.Column("facts", JSONB(), nullable=True), schema="app")
    op.execute(f"""
CREATE TABLE {T} (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticket_id uuid NOT NULL,
    message_id uuid NOT NULL,
    requested_by uuid NOT NULL,
    instruction text DEFAULT '' NOT NULL,
    status text DEFAULT 'queued' NOT NULL,
    reason text,
    language text,
    body_text text,
    findings jsonb DEFAULT '[]'::jsonb NOT NULL,
    facts jsonb,
    created_at timestamptz DEFAULT now() NOT NULL,
    finished_at timestamptz,
    CONSTRAINT pk_draft_suggestions PRIMARY KEY (id),
    CONSTRAINT fk_draft_suggestions_ticket_id_tickets FOREIGN KEY (ticket_id)
        REFERENCES app.tickets (id),
    CONSTRAINT fk_draft_suggestions_message_id_messages FOREIGN KEY (message_id)
        REFERENCES app.messages (id),
    CONSTRAINT fk_draft_suggestions_requested_by_users FOREIGN KEY (requested_by)
        REFERENCES app.users (id),
    CONSTRAINT ck_draft_suggestions_status CHECK (status IN ('queued', 'ready', 'failed')),
    CONSTRAINT ck_draft_suggestions_instruction CHECK (char_length(instruction) <= 500),
    CONSTRAINT ck_draft_suggestions_finished CHECK ((status = 'queued') = (finished_at IS NULL)),
    CONSTRAINT ck_draft_suggestions_ready
        CHECK (status <> 'ready' OR (body_text IS NOT NULL AND language IS NOT NULL)),
    CONSTRAINT ck_draft_suggestions_failed CHECK ((status = 'failed') = (reason IS NOT NULL))
)""")
    op.execute(f"CREATE INDEX ix_app_draft_suggestions_ticket_id ON {T} (ticket_id)")
    op.execute(  # one request at a time per ticket
        f"CREATE UNIQUE INDEX uq_draft_suggestions_queued ON {T} (ticket_id)"
        " WHERE status = 'queued'"
    )
    op.execute(f"REVOKE ALL ON {T} FROM PUBLIC, app_api, app_worker")
    op.execute(f"GRANT SELECT, INSERT ON {T} TO app_api")
    # the API ends a request whose job was lost
    op.execute(f"GRANT UPDATE (status, reason, finished_at) ON {T} TO app_api")
    op.execute(f"GRANT SELECT ON {T} TO app_worker")
    op.execute(
        "GRANT UPDATE (status, reason, language, body_text, findings, facts, finished_at)"
        f" ON {T} TO app_worker"
    )


def downgrade() -> None:
    op.execute(f"DROP TABLE {T}")
    op.drop_column("reply_drafts", "facts", schema="app")
