# ruff: noqa: S608 - the interpolated names are module constants, never input
"""app: console sessions, decisions about held replies, the source of a citation (M7.B3).

* `app.user_sessions`: one row per sign-in to the console. Only the SHA-256 of the session id is
  stored, with the user and the access token it was opened with. The API reads, creates, touches
  and ends sessions; no other runtime role has any right here. A trigger holds two rules for every
  role, the owner included: an ended session never changes again, and who, with which token and for
  how long is fixed at the insert.
* `app.reply_decisions` (append-only, as `approval_decisions`): who released or discarded a held
  reply, with which access token and why it was held. A draft can be released again after the worker
  has held it once more; it is discarded at most once. The API writes, the worker reads.
* `reply_drafts.status` accepts `released` and `discarded`.
* The API reads the title of a KB document and the section of a passage, nothing else of the KB.

The upgrade updates or deletes no row. The downgrade drops the two new tables and gives the drafts
in a new status the one they would have had: `ready` (an approver's text: `approved`) when a mail
row exists that did not fail, else `held`. The record that a mail went out is never deleted.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-23
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

S = "app"
API = "app_api"
WORKER = "app_worker"
END_REASONS = (
    "signed_out",
    "idle_timeout",
    "expired",
    "token_revoked",
    "token_expired",
    "user_inactive",
)
DRAFT_STATUSES_0008 = ("ready", "held", "superseded", "approved")
DRAFT_STATUSES = (*DRAFT_STATUSES_0008, "released", "discarded")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _run(*statements: str) -> None:
    """One statement per call (asyncpg prepares one statement at a time)."""
    for statement in statements:
        op.execute(statement)


def _draft_statuses(values: Sequence[str]) -> None:
    _run(
        f"ALTER TABLE {S}.reply_drafts DROP CONSTRAINT ck_reply_drafts_status",
        f"ALTER TABLE {S}.reply_drafts ADD CONSTRAINT ck_reply_drafts_status"
        f" CHECK ({_in('status', values)})",
    )


def upgrade() -> None:
    _run(
        f"""
CREATE TABLE {S}.user_sessions (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    session_sha256 char(64) NOT NULL,
    user_id uuid NOT NULL,
    pat_id uuid NOT NULL,
    created_at timestamptz DEFAULT now() NOT NULL,
    last_seen_at timestamptz DEFAULT now() NOT NULL,
    expires_at timestamptz NOT NULL,
    ended_at timestamptz,
    end_reason text,
    CONSTRAINT pk_user_sessions PRIMARY KEY (id),
    CONSTRAINT uq_user_sessions_session_sha256 UNIQUE (session_sha256),
    CONSTRAINT fk_user_sessions_user_id_users FOREIGN KEY (user_id) REFERENCES {S}.users (id),
    CONSTRAINT fk_user_sessions_pat_id_personal_access_tokens FOREIGN KEY (pat_id)
        REFERENCES {S}.personal_access_tokens (id),
    CONSTRAINT ck_user_sessions_digest CHECK (session_sha256 ~ '^[0-9a-f]{{64}}$'),
    CONSTRAINT ck_user_sessions_end_reason CHECK ({_in("end_reason", END_REASONS)}),
    CONSTRAINT ck_user_sessions_ended CHECK ((ended_at IS NULL) = (end_reason IS NULL))
)""",
        f"""
CREATE FUNCTION {S}.user_sessions_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.ended_at IS NOT NULL THEN
        RAISE EXCEPTION 'app.user_sessions: an ended session never changes'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.id, NEW.session_sha256, NEW.user_id, NEW.pat_id, NEW.created_at, NEW.expires_at)
        IS DISTINCT FROM
       (OLD.id, OLD.session_sha256, OLD.user_id, OLD.pat_id, OLD.created_at, OLD.expires_at)
    THEN
        RAISE EXCEPTION 'app.user_sessions: only last_seen_at and the end of a session may change'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$$""",
        f"CREATE TRIGGER user_sessions_guard BEFORE UPDATE ON {S}.user_sessions"
        f" FOR EACH ROW EXECUTE FUNCTION {S}.user_sessions_guard()",
        f"""
CREATE TABLE {S}.reply_decisions (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    draft_id uuid NOT NULL,
    ticket_id uuid NOT NULL,
    user_id uuid NOT NULL,
    pat_id uuid NOT NULL,
    decision text NOT NULL,
    hold_reason text NOT NULL,
    comment text DEFAULT '' NOT NULL,
    at timestamptz DEFAULT now() NOT NULL,
    CONSTRAINT pk_reply_decisions PRIMARY KEY (id),
    CONSTRAINT fk_reply_decisions_draft_id_reply_drafts FOREIGN KEY (draft_id)
        REFERENCES {S}.reply_drafts (id),
    CONSTRAINT fk_reply_decisions_ticket_id_tickets FOREIGN KEY (ticket_id)
        REFERENCES {S}.tickets (id),
    CONSTRAINT fk_reply_decisions_user_id_users FOREIGN KEY (user_id) REFERENCES {S}.users (id),
    CONSTRAINT fk_reply_decisions_pat_id_personal_access_tokens FOREIGN KEY (pat_id)
        REFERENCES {S}.personal_access_tokens (id),
    CONSTRAINT ck_reply_decisions_decision CHECK ({_in("decision", ("release", "discard"))}),
    CONSTRAINT ck_reply_decisions_comment CHECK (char_length(comment) <= 1000)
)""",
        f"CREATE INDEX ix_app_reply_decisions_draft_id ON {S}.reply_decisions (draft_id)",
        f"CREATE UNIQUE INDEX uq_reply_decisions_discard ON {S}.reply_decisions (draft_id)"
        " WHERE decision = 'discard'",
        f"CREATE TRIGGER reply_decisions_no_update_delete BEFORE UPDATE OR DELETE"
        f" ON {S}.reply_decisions FOR EACH ROW EXECUTE FUNCTION {S}.m5b_append_only()",
        f"CREATE TRIGGER reply_decisions_no_truncate BEFORE TRUNCATE"
        f" ON {S}.reply_decisions FOR EACH STATEMENT EXECUTE FUNCTION {S}.m5b_append_only()",
    )
    _draft_statuses(DRAFT_STATUSES)
    _run(
        f"REVOKE ALL ON {S}.user_sessions, {S}.reply_decisions FROM PUBLIC, {API}, {WORKER}",
        f"GRANT SELECT, INSERT ON {S}.user_sessions, {S}.reply_decisions TO {API}",
        f"GRANT UPDATE (last_seen_at, ended_at, end_reason) ON {S}.user_sessions TO {API}",
        f"GRANT SELECT ON {S}.reply_decisions TO {WORKER}",
        f"GRANT SELECT (doc_id, version, title) ON {S}.kb_documents TO {API}",
        f"GRANT SELECT (chunk_id, section_path) ON {S}.kb_chunks TO {API}",
    )


def downgrade() -> None:
    _run(
        f"REVOKE SELECT (chunk_id, section_path) ON {S}.kb_chunks FROM {API}",
        f"REVOKE SELECT (doc_id, version, title) ON {S}.kb_documents FROM {API}",
        f"DROP TABLE {S}.reply_decisions",
        f"DROP TABLE {S}.user_sessions",
        f"DROP FUNCTION {S}.user_sessions_guard()",
        # what a sent reply has at 0012: the agent's stays `ready`, an approver's text `approved`
        f"UPDATE {S}.reply_drafts d SET status = CASE d.author WHEN 'agent' THEN 'ready'"
        f" ELSE 'approved' END WHERE d.status = 'released' AND EXISTS (SELECT 1"
        f" FROM {S}.outbound_messages o WHERE o.draft_id = d.id AND o.status <> 'failed')",
        f"UPDATE {S}.reply_drafts SET status = 'held' WHERE status IN ('released', 'discarded')",
    )
    _draft_statuses(DRAFT_STATUSES_0008)
