"""app: the evidence snapshot of a reply draft (M6 gate round 3, ruling R4).

`app.reply_drafts.evidence_snapshot jsonb` (nullable, no default): the `NumberEvidence` of the run
that wrote the draft (`common.number_evidence`, `to_json`), written by code in the same insert as
the draft and read by the decision API to judge an approver's text. It is never shown to a model
and never logged. NULL marks a draft written before this migration: the API then fails closed.

No grant is added: the table grants of 0008 (SELECT, INSERT to app_api and app_worker) cover the
column, and its UPDATE stays with nobody (only `status` and `findings` have column UPDATE grants).
The upgrade updates or deletes no row; older drafts keep NULL. The downgrade only drops the column.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "reply_drafts",
        sa.Column("evidence_snapshot", JSONB(), nullable=True),
        schema="app",
    )


def downgrade() -> None:
    op.drop_column("reply_drafts", "evidence_snapshot", schema="app")
