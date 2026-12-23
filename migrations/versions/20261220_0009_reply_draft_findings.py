"""app: the output guard's findings on a reply draft version (M6.2b).

`app.reply_drafts.findings jsonb not null default '[]'`: [{check, detail, source}] of the
`guard_output` pass that judged that version (source `code` | `guard`; [] when it was clean), or
the advisory findings of the Haiku check on an approver's text (change F, written with the row by
the api). The worker writes them after the pass, so `app_worker` gets UPDATE of `findings`; a
version's text still never changes. The upgrade updates or deletes no row.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-20
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE app.reply_drafts ADD COLUMN findings jsonb DEFAULT '[]'::jsonb NOT NULL"
    )
    op.execute("GRANT UPDATE (findings) ON app.reply_drafts TO app_worker")


def downgrade() -> None:
    op.execute("REVOKE UPDATE (findings) ON app.reply_drafts FROM app_worker")
    op.execute("ALTER TABLE app.reply_drafts DROP COLUMN findings")
