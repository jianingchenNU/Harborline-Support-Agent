# ruff: noqa: S608 - the interpolated names are module constants, never input
"""app: one claim per reply draft; the HUMAN latch's notification kind (M6.3).

* `uq_outbound_messages_reply_draft`: a partial unique index on `outbound_messages (draft_id)`
  WHERE kind = 'reply'. `send_reply` claims a draft by inserting its outbound row (status
  `sending`) and commits before the mail is handed to the SMTP adapter; a second claim of the
  same draft (another worker, a re-run) fails, whatever the first row's status.
* `notifications.kind` accepts `human_requested` (features/09 "Buyer asks for a human": the
  notification to `pool:specialist`).

No new column and no grant. The upgrade updates or deletes no row.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-21
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

S = "app"
NOTIFICATION_KINDS_0008 = (
    "approval_reminder",
    "approval_reassigned",
    "escalation",
    "document_followup",
)
NOTIFICATION_KINDS = (*NOTIFICATION_KINDS_0008, "human_requested")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.execute(
        f"CREATE UNIQUE INDEX uq_outbound_messages_reply_draft ON {S}.outbound_messages"
        " (draft_id) WHERE kind = 'reply'"
    )
    op.execute(f"ALTER TABLE {S}.notifications DROP CONSTRAINT ck_notifications_kind")
    op.execute(
        f"ALTER TABLE {S}.notifications ADD CONSTRAINT ck_notifications_kind"
        f" CHECK ({_in('kind', NOTIFICATION_KINDS)})"
    )


def downgrade() -> None:
    # 0009's constraint cannot hold the new kind, so its rows are discarded first.
    op.execute(f"DELETE FROM {S}.notifications WHERE kind = 'human_requested'")
    op.execute(f"ALTER TABLE {S}.notifications DROP CONSTRAINT ck_notifications_kind")
    op.execute(
        f"ALTER TABLE {S}.notifications ADD CONSTRAINT ck_notifications_kind"
        f" CHECK ({_in('kind', NOTIFICATION_KINDS_0008)})"
    )
    op.execute(f"DROP INDEX {S}.uq_outbound_messages_reply_draft")
