# ruff: noqa: S608 - the interpolated table name is a module constant, never input
"""app: a replacement key after an invalidated one; decisions stay append-only (M5.4b).

m5b-plan §3.3 (S10): at the last key the API re-checks every earlier key of the revision; a key
whose giver is no longer active, lost the role, or whose PAT was revoked or expired does not
count, and another user holding the role may give the key again. 0006's unique index on
(approval_id, revision, role_key) refused that second row. Agent decision (M5.4b): instead of
marking the invalidated row (decisions are append-only), the replacement row names the row it
replaces:

* `approval_decisions.replaces_decision_id uuid NULL` — set only on a key row (role_key not
  null) that replaces an invalidated key of the SAME request, revision and role (composite
  self-reference, so a replacement can never point at another request, revision or role);
* the role-key uniqueness holds for the first key of a role (`replaces_decision_id IS NULL`);
  every key row is replaced at most once (unique `replaces_decision_id`). Per (request, revision,
  role) the key rows therefore form one chain whose last row is the key that counts.

No grant changes: `app_api` holds table-level SELECT, INSERT on the table (0006), which covers
the new column; `app_worker` keeps SELECT. The upgrade updates or deletes no row.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-20
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

T = "app.approval_decisions"


def upgrade() -> None:
    op.execute(f"ALTER TABLE {T} ADD COLUMN replaces_decision_id uuid")
    op.execute(
        f"ALTER TABLE {T} ADD CONSTRAINT uq_approval_decisions_key_ref"
        " UNIQUE (id, approval_id, revision, role_key)"
    )
    op.execute(
        f"ALTER TABLE {T} ADD CONSTRAINT fk_approval_decisions_replaces_same_key"
        " FOREIGN KEY (replaces_decision_id, approval_id, revision, role_key)"
        f" REFERENCES {T} (id, approval_id, revision, role_key)"
    )
    op.execute(
        f"ALTER TABLE {T} ADD CONSTRAINT ck_approval_decisions_replaces"
        " CHECK (replaces_decision_id IS NULL"
        " OR (role_key IS NOT NULL AND replaces_decision_id <> id))"
    )
    op.execute("DROP INDEX app.uq_approval_decisions_role_key")
    op.execute(
        f"CREATE UNIQUE INDEX uq_approval_decisions_role_key ON {T} (approval_id, revision,"
        " role_key) WHERE role_key IS NOT NULL AND replaces_decision_id IS NULL"
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_approval_decisions_replaces ON {T} (replaces_decision_id)"
        " WHERE replaces_decision_id IS NOT NULL"
    )


def downgrade() -> None:
    # 0006's index cannot hold a replacement key, so the downgrade discards the replacement rows
    # (as 0006's own downgrade discards every decision). The append-only trigger is bypassed for
    # this one statement by the owner, inside the migration transaction.
    op.execute(f"ALTER TABLE {T} DISABLE TRIGGER approval_decisions_no_update_delete")
    op.execute(f"DELETE FROM {T} WHERE replaces_decision_id IS NOT NULL")
    op.execute(f"ALTER TABLE {T} ENABLE TRIGGER approval_decisions_no_update_delete")
    op.execute("DROP INDEX app.uq_approval_decisions_replaces")
    op.execute("DROP INDEX app.uq_approval_decisions_role_key")
    op.execute(
        f"CREATE UNIQUE INDEX uq_approval_decisions_role_key ON {T} (approval_id, revision,"
        " role_key) WHERE role_key IS NOT NULL"
    )
    op.execute(f"ALTER TABLE {T} DROP CONSTRAINT ck_approval_decisions_replaces")
    op.execute(f"ALTER TABLE {T} DROP CONSTRAINT fk_approval_decisions_replaces_same_key")
    op.execute(f"ALTER TABLE {T} DROP CONSTRAINT uq_approval_decisions_key_ref")
    op.execute(f"ALTER TABLE {T} DROP COLUMN replaces_decision_id")
