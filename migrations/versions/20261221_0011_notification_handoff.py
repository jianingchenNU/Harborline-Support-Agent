# ruff: noqa: S608 - the interpolated names are module constants, never input
"""app: the handoff notification kind (M6.5a).

* `notifications.kind` accepts `handoff` (owner ruling 1 of 2026-12-21: a draft that hands the
  ticket to a person notifies `pool:specialist` with kind `handoff`).

No new column, no new table and no grant. The upgrade updates or deletes no row.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-21
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

S = "app"
NOTIFICATION_KINDS_0010 = (
    "approval_reminder",
    "approval_reassigned",
    "escalation",
    "document_followup",
    "human_requested",
)
NOTIFICATION_KINDS = (*NOTIFICATION_KINDS_0010, "handoff")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.execute(f"ALTER TABLE {S}.notifications DROP CONSTRAINT ck_notifications_kind")
    op.execute(
        f"ALTER TABLE {S}.notifications ADD CONSTRAINT ck_notifications_kind"
        f" CHECK ({_in('kind', NOTIFICATION_KINDS)})"
    )


def downgrade() -> None:
    # 0010's constraint cannot hold the new kind, so its rows are discarded first (as 0010 does).
    op.execute(f"DELETE FROM {S}.notifications WHERE kind = 'handoff'")
    op.execute(f"ALTER TABLE {S}.notifications DROP CONSTRAINT ck_notifications_kind")
    op.execute(
        f"ALTER TABLE {S}.notifications ADD CONSTRAINT ck_notifications_kind"
        f" CHECK ({_in('kind', NOTIFICATION_KINDS_0010)})"
    )
