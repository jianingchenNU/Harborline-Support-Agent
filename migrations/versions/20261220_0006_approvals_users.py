# ruff: noqa: S608 - every interpolated identifier is a module constant, never input
"""app: approvals, approver users and personal access tokens, runtime role `app_api` (M5.4a).

m5b-plan §2 (data model) and §2.8 (roles and exact grants):

* `users`, `personal_access_tokens` (`hlpat_` tokens stored as SHA-256 only, ≤ 30 days),
  `pat_audit` (append-only; `app_api` may insert only `expired_on_use`, once per PAT).
* `approval_requests` (worker columns by column-level INSERT; insert and update guards owned by
  `app` give every inserter the same fresh row shape and allow only the legal transitions),
  `approval_request_closures` (worker INSERT only, append-only), `approval_decisions` (API,
  append-only), `approval_tokens` (no index, constraint or key on `token`; the API never reads
  the column), views `approval_status` and `approval_tokens_ready` (owner view, security_barrier:
  the worker's only read path to tokens).
* `approval_sla_actions`, `notifications`, `outbound_messages`, `ticket_takeovers`
  (append-only), `case_files`, `ticket_watchers`; `tickets.escalated_to`, `messages.sweep_count`.
* Roles: `app_api` (created by pg-bootstrap, `make up`) becomes the api's runtime role; the 0005
  default privileges of `app_worker` are revoked first, so nothing is granted by default any more
  and every grant below is explicit (PG1: table-level privileges are revoked before column
  grants). The worker loses UPDATE of `tickets.assignee_id` (N-R2-2).

Without `app_api` or `app_worker` the upgrade stops with a clear message.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

S = "app"
API = "app_api"
WORKER = "app_worker"

USER_ROLES = "ARRAY['specialist', 'supervisor', 'finance', 'compliance', 'admin']::text[]"
APPROVER_ROLES = "ARRAY['supervisor', 'finance']::text[]"
CLOSURE_REASONS = (
    "version_changed", "verdict_changed", "approvers_changed", "policy_rejects",
    "amount_above_eligible", "ticket_not_actionable", "erp_unavailable", "token_expired",
    "token_spent", "execution_conflict", "all_actions_executed", "execution_refused",
    "execution_unconfirmed",
)  # fmt: skip
WORKER_REQUEST_COLUMNS = (
    "id", "ticket_id", "message_id", "round", "thread_id", "checkpoint_ns", "node", "buyer_id",
    "actions", "verdicts", "policy_facts", "approvers_required", "tier", "sla_business_hours",
    "requested_at", "remind_at", "due_at", "assigned_to",
)  # fmt: skip
# Every tickets column the worker writes (the agent nodes and the ticket service); never
# id, ticket_no, created_at or assignee_id (N-R2-2).
WORKER_TICKET_UPDATE = (
    "status", "status_reason", "priority", "buyer_id", "contact_id", "language",
    "primary_intent", "autonomy_snapshot", "flags", "updated_at", "sla_due_at", "escalated_to",
)  # fmt: skip
# Worker columns that never change after the insert (assigned_to: reassignment while awaiting;
# approvers_required: may only grow, checked separately).
IMMUTABLE_REQUEST_COLUMNS = tuple(
    c for c in WORKER_REQUEST_COLUMNS if c not in ("assigned_to", "approvers_required")
)
API_TICKET_UPDATE = ("assignee_id", "status", "status_reason", "updated_at")
API_REQUEST_UPDATE = (
    "status", "revision", "approved_actions", "approvers_required", "decided_at",
    "requested_by_user_id", "assigned_to",
)  # fmt: skip
SEQUENCES = ("ticket_no_seq", "ticket_events_id_seq")
NEW_TABLES = (  # creation order (dropped in reverse)
    "users", "personal_access_tokens", "pat_audit", "approval_requests",
    "approval_request_closures", "approval_decisions", "approval_tokens", "approval_sla_actions",
    "notifications", "outbound_messages", "ticket_takeovers", "case_files", "ticket_watchers",
)  # fmt: skip
APPEND_ONLY = ("pat_audit", "approval_request_closures", "approval_decisions", "ticket_takeovers")

# (privileges, object) for app_api; column lists in parentheses. Identifiers are constants.
API_GRANTS: tuple[tuple[str, str], ...] = (
    (f"SELECT, INSERT, UPDATE ({', '.join(API_TICKET_UPDATE)})", "tickets"),
    ("SELECT, INSERT", "messages"),
    ("SELECT", "attachments"),
    ("SELECT, INSERT", "ticket_events"),
    ("SELECT", "users"),
    ("SELECT", "personal_access_tokens"),
    (f"SELECT, UPDATE ({', '.join(API_REQUEST_UPDATE)})", "approval_requests"),
    ("SELECT", "approval_request_closures"),
    ("SELECT", "approval_status"),
    ("SELECT, INSERT", "approval_decisions"),
    ("INSERT, DELETE, SELECT (approval_id, action_index, jti, expires_at)", "approval_tokens"),
    ("SELECT", "approval_sla_actions"),
    ("SELECT, UPDATE (read_at)", "notifications"),
    ("SELECT", "outbound_messages"),
    ("SELECT, INSERT", "ticket_takeovers"),
    ("SELECT, INSERT", "pat_audit"),
    ("SELECT", "case_files"),
    ("SELECT", "ticket_watchers"),
)
WORKER_GRANTS: tuple[tuple[str, str], ...] = (
    (f"UPDATE ({', '.join(WORKER_TICKET_UPDATE)})", "tickets"),
    ("SELECT (id, roles, active)", "users"),
    (
        f"SELECT, INSERT ({', '.join(WORKER_REQUEST_COLUMNS)}), UPDATE (assigned_to)",
        "approval_requests",
    ),
    ("SELECT, INSERT (approval_id, status, reason)", "approval_request_closures"),
    ("SELECT", "approval_status"),
    ("SELECT", "approval_decisions"),
    ("SELECT", "approval_tokens_ready"),
    ("SELECT, INSERT", "approval_sla_actions"),
    ("SELECT, INSERT", "notifications"),
    ("SELECT, INSERT, UPDATE (status, claimed_at, sent_at)", "outbound_messages"),
    ("SELECT", "ticket_takeovers"),
    ("SELECT, INSERT", "case_files"),
    ("SELECT, INSERT", "ticket_watchers"),
)


def require_role(connection: Connection, role: str) -> None:
    """Raise when the database role does not exist (it is created by pg-bootstrap)."""
    found = connection.execute(
        sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role}
    ).scalar()
    if found is None:
        raise RuntimeError(
            f"role {role} is missing: run make up (pg-bootstrap creates it) before the app"
            f" migration {revision}, which grants it its runtime privileges on {S}"
        )


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


TABLES_DDL = f"""
CREATE TABLE {S}.users (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    email text NOT NULL,
    name text NOT NULL,
    roles text[] NOT NULL,
    active boolean DEFAULT true NOT NULL,
    created_at timestamptz DEFAULT now() NOT NULL,
    CONSTRAINT pk_users PRIMARY KEY (id),
    CONSTRAINT uq_users_email UNIQUE (email),
    CONSTRAINT ck_users_email_lower_ascii CHECK (email = lower(email) AND email ~ '^[!-~]+$'),
    CONSTRAINT ck_users_roles CHECK (cardinality(roles) > 0 AND roles <@ {USER_ROLES})
);
CREATE TABLE {S}.personal_access_tokens (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id uuid NOT NULL,
    token_sha256 char(64) NOT NULL,
    label text NOT NULL,
    created_at timestamptz DEFAULT now() NOT NULL,
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    CONSTRAINT pk_personal_access_tokens PRIMARY KEY (id),
    CONSTRAINT uq_personal_access_tokens_token_sha256 UNIQUE (token_sha256),
    CONSTRAINT fk_personal_access_tokens_user_id_users FOREIGN KEY (user_id)
        REFERENCES {S}.users (id),
    CONSTRAINT ck_personal_access_tokens_digest CHECK (token_sha256 ~ '^[0-9a-f]{{64}}$'),
    CONSTRAINT ck_personal_access_tokens_label CHECK (char_length(label) <= 100),
    CONSTRAINT ck_personal_access_tokens_lifetime
        CHECK (expires_at > created_at AND expires_at <= created_at + interval '30 days')
);
CREATE INDEX ix_app_personal_access_tokens_user_id ON {S}.personal_access_tokens (user_id);
CREATE TABLE {S}.pat_audit (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    pat_id uuid NOT NULL,
    user_id uuid NOT NULL,
    action text NOT NULL,
    actor text NOT NULL,
    at timestamptz DEFAULT now() NOT NULL,
    CONSTRAINT pk_pat_audit PRIMARY KEY (id),
    CONSTRAINT fk_pat_audit_pat_id_personal_access_tokens FOREIGN KEY (pat_id)
        REFERENCES {S}.personal_access_tokens (id),
    CONSTRAINT fk_pat_audit_user_id_users FOREIGN KEY (user_id) REFERENCES {S}.users (id),
    CONSTRAINT ck_pat_audit_action CHECK ({_in("action", ("issued", "revoked", "expired_on_use"))})
);
CREATE INDEX ix_app_pat_audit_pat_id ON {S}.pat_audit (pat_id);
CREATE UNIQUE INDEX uq_pat_audit_expired_on_use ON {S}.pat_audit (pat_id)
    WHERE action = 'expired_on_use';
CREATE TABLE {S}.approval_requests (
    id uuid NOT NULL,
    ticket_id uuid NOT NULL,
    message_id uuid NOT NULL,
    round integer NOT NULL,
    thread_id text NOT NULL,
    checkpoint_ns text NOT NULL,
    node text NOT NULL,
    buyer_id text NOT NULL,
    actions jsonb NOT NULL,
    verdicts jsonb NOT NULL,
    policy_facts jsonb NOT NULL,
    approvers_required text[] NOT NULL,
    tier text NOT NULL,
    sla_business_hours integer NOT NULL,
    requested_at timestamptz NOT NULL,
    remind_at timestamptz NOT NULL,
    due_at timestamptz NOT NULL,
    assigned_to text NOT NULL,
    requested_by_user_id uuid,
    status text DEFAULT 'awaiting_approval' NOT NULL,
    revision integer DEFAULT 1 NOT NULL,
    approved_actions jsonb,
    decided_at timestamptz,
    CONSTRAINT pk_approval_requests PRIMARY KEY (id),
    CONSTRAINT uq_approval_requests_message_id UNIQUE (message_id, round),
    CONSTRAINT fk_approval_requests_ticket_id_tickets FOREIGN KEY (ticket_id)
        REFERENCES {S}.tickets (id),
    CONSTRAINT fk_approval_requests_message_id_messages FOREIGN KEY (message_id)
        REFERENCES {S}.messages (id),
    CONSTRAINT fk_approval_requests_requested_by_user_id_users FOREIGN KEY (requested_by_user_id)
        REFERENCES {S}.users (id),
    CONSTRAINT ck_approval_requests_round CHECK (round BETWEEN 0 AND 2),
    CONSTRAINT ck_approval_requests_approvers_required
        CHECK (cardinality(approvers_required) > 0 AND approvers_required <@ {APPROVER_ROLES}),
    CONSTRAINT ck_approval_requests_tier CHECK ({_in("tier", ("R1", "R2", "R3"))}),
    CONSTRAINT ck_approval_requests_status CHECK ({
    _in("status", ("awaiting_approval", "approved", "rejected", "taken_over"))
}),
    CONSTRAINT ck_approval_requests_revision CHECK (revision >= 1)
);
CREATE INDEX ix_app_approval_requests_ticket_id ON {S}.approval_requests (ticket_id);
CREATE TABLE {S}.approval_request_closures (
    approval_id uuid NOT NULL,
    status text NOT NULL,
    reason text NOT NULL,
    at timestamptz DEFAULT now() NOT NULL,
    CONSTRAINT pk_approval_request_closures PRIMARY KEY (approval_id),
    CONSTRAINT fk_approval_request_closures_approval_id_approval_requests
        FOREIGN KEY (approval_id) REFERENCES {S}.approval_requests (id),
    CONSTRAINT ck_approval_request_closures_status
        CHECK ({_in("status", ("voided", "expired", "consumed"))}),
    CONSTRAINT ck_approval_request_closures_reason CHECK ({_in("reason", CLOSURE_REASONS)})
);
CREATE TABLE {S}.approval_decisions (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    approval_id uuid NOT NULL,
    revision integer NOT NULL,
    user_id uuid NOT NULL,
    decision text NOT NULL,
    role_key text,
    edited_action jsonb,
    pat_id uuid NOT NULL,
    policy_version text,
    comment text DEFAULT '' NOT NULL,
    at timestamptz DEFAULT now() NOT NULL,
    CONSTRAINT pk_approval_decisions PRIMARY KEY (id),
    CONSTRAINT fk_approval_decisions_approval_id_approval_requests FOREIGN KEY (approval_id)
        REFERENCES {S}.approval_requests (id),
    CONSTRAINT fk_approval_decisions_user_id_users FOREIGN KEY (user_id)
        REFERENCES {S}.users (id),
    CONSTRAINT fk_approval_decisions_pat_id_personal_access_tokens FOREIGN KEY (pat_id)
        REFERENCES {S}.personal_access_tokens (id),
    CONSTRAINT ck_approval_decisions_decision
        CHECK ({_in("decision", ("approve", "edit", "reject", "takeover"))}),
    CONSTRAINT ck_approval_decisions_role_key
        CHECK (role_key IS NULL OR {_in("role_key", ("supervisor", "finance"))}),
    CONSTRAINT ck_approval_decisions_comment CHECK (char_length(comment) <= 1000)
);
CREATE INDEX ix_app_approval_decisions_approval_id ON {S}.approval_decisions (approval_id);
CREATE UNIQUE INDEX uq_approval_decisions_role_key
    ON {S}.approval_decisions (approval_id, revision, role_key) WHERE role_key IS NOT NULL;
CREATE UNIQUE INDEX uq_approval_decisions_user_key
    ON {S}.approval_decisions (approval_id, revision, user_id)
    WHERE decision IN ('approve', 'edit');
CREATE TABLE {S}.approval_tokens (
    approval_id uuid NOT NULL,
    action_index integer NOT NULL,
    jti uuid NOT NULL,
    token text NOT NULL,
    expires_at timestamptz NOT NULL,
    created_at timestamptz DEFAULT now() NOT NULL,
    CONSTRAINT pk_approval_tokens PRIMARY KEY (approval_id, action_index),
    CONSTRAINT uq_approval_tokens_jti UNIQUE (jti),
    CONSTRAINT fk_approval_tokens_approval_id_approval_requests FOREIGN KEY (approval_id)
        REFERENCES {S}.approval_requests (id)
);
CREATE TABLE {S}.approval_sla_actions (
    approval_id uuid NOT NULL,
    kind text NOT NULL,
    at timestamptz DEFAULT now() NOT NULL,
    CONSTRAINT pk_approval_sla_actions PRIMARY KEY (approval_id, kind),
    CONSTRAINT fk_approval_sla_actions_approval_id_approval_requests FOREIGN KEY (approval_id)
        REFERENCES {S}.approval_requests (id),
    CONSTRAINT ck_approval_sla_actions_kind CHECK ({_in("kind", ("remind", "reassign"))})
);
CREATE TABLE {S}.notifications (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    recipient text NOT NULL,
    kind text NOT NULL,
    approval_id uuid,
    ticket_id uuid NOT NULL,
    created_at timestamptz DEFAULT now() NOT NULL,
    read_at timestamptz,
    CONSTRAINT pk_notifications PRIMARY KEY (id),
    CONSTRAINT fk_notifications_approval_id_approval_requests FOREIGN KEY (approval_id)
        REFERENCES {S}.approval_requests (id),
    CONSTRAINT fk_notifications_ticket_id_tickets FOREIGN KEY (ticket_id)
        REFERENCES {S}.tickets (id),
    CONSTRAINT ck_notifications_kind CHECK ({
    _in("kind", ("approval_reminder", "approval_reassigned", "escalation"))
})
);
CREATE INDEX ix_app_notifications_ticket_id ON {S}.notifications (ticket_id);
CREATE TABLE {S}.outbound_messages (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticket_id uuid NOT NULL,
    message_id uuid NOT NULL,
    kind text NOT NULL,
    template_version text NOT NULL,
    to_addr text NOT NULL,
    status text DEFAULT 'pending' NOT NULL,
    claimed_at timestamptz,
    sent_at timestamptz,
    created_at timestamptz DEFAULT now() NOT NULL,
    CONSTRAINT pk_outbound_messages PRIMARY KEY (id),
    CONSTRAINT fk_outbound_messages_ticket_id_tickets FOREIGN KEY (ticket_id)
        REFERENCES {S}.tickets (id),
    CONSTRAINT fk_outbound_messages_message_id_messages FOREIGN KEY (message_id)
        REFERENCES {S}.messages (id),
    CONSTRAINT ck_outbound_messages_kind CHECK (kind = 'holding_reply'),
    CONSTRAINT ck_outbound_messages_status
        CHECK ({_in("status", ("pending", "sending", "sent", "failed"))})
);
CREATE UNIQUE INDEX uq_outbound_messages_holding_reply ON {S}.outbound_messages (ticket_id)
    WHERE kind = 'holding_reply';
CREATE TABLE {S}.ticket_takeovers (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticket_id uuid NOT NULL,
    user_id uuid NOT NULL,
    at timestamptz DEFAULT now() NOT NULL,
    CONSTRAINT pk_ticket_takeovers PRIMARY KEY (id),
    CONSTRAINT fk_ticket_takeovers_ticket_id_tickets FOREIGN KEY (ticket_id)
        REFERENCES {S}.tickets (id),
    CONSTRAINT fk_ticket_takeovers_user_id_users FOREIGN KEY (user_id) REFERENCES {S}.users (id)
);
CREATE INDEX ix_app_ticket_takeovers_ticket_id ON {S}.ticket_takeovers (ticket_id);
CREATE TABLE {S}.case_files (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticket_id uuid NOT NULL,
    message_id uuid NOT NULL,
    reasons text[] NOT NULL,
    payload jsonb DEFAULT '{{}}'::jsonb NOT NULL,
    created_at timestamptz DEFAULT now() NOT NULL,
    CONSTRAINT pk_case_files PRIMARY KEY (id),
    CONSTRAINT uq_case_files_message_id UNIQUE (message_id),
    CONSTRAINT fk_case_files_ticket_id_tickets FOREIGN KEY (ticket_id)
        REFERENCES {S}.tickets (id),
    CONSTRAINT fk_case_files_message_id_messages FOREIGN KEY (message_id)
        REFERENCES {S}.messages (id)
);
CREATE INDEX ix_app_case_files_ticket_id ON {S}.case_files (ticket_id);
CREATE TABLE {S}.ticket_watchers (
    ticket_id uuid NOT NULL,
    watcher text NOT NULL,
    reason text NOT NULL,
    added_at timestamptz DEFAULT now() NOT NULL,
    CONSTRAINT pk_ticket_watchers PRIMARY KEY (ticket_id, watcher),
    CONSTRAINT fk_ticket_watchers_ticket_id_tickets FOREIGN KEY (ticket_id)
        REFERENCES {S}.tickets (id)
);
ALTER TABLE {S}.tickets ADD COLUMN escalated_to text,
    ADD CONSTRAINT ck_tickets_escalated_to CHECK (escalated_to IN ('compliance'));
ALTER TABLE {S}.messages ADD COLUMN sweep_count integer DEFAULT 0 NOT NULL;
"""

VIEWS_DDL = f"""
CREATE VIEW {S}.approval_status AS
SELECT r.id, r.ticket_id, r.message_id, r.round, coalesce(c.status, r.status) AS status,
       c.reason AS closure_reason
FROM {S}.approval_requests r
LEFT JOIN {S}.approval_request_closures c ON c.approval_id = r.id;
CREATE VIEW {S}.approval_tokens_ready WITH (security_barrier = true) AS
SELECT t.approval_id, t.action_index, t.token, t.expires_at
FROM {S}.approval_tokens t
JOIN {S}.approval_requests r ON r.id = t.approval_id
WHERE r.status = 'approved'
  AND t.expires_at > now()
  AND NOT EXISTS (SELECT 1 FROM {S}.approval_request_closures c
                  WHERE c.approval_id = t.approval_id);
"""

# Trigger functions are owned by the migrating role `app` (the table owner) and run with the
# privileges of the caller; no reliance on EXECUTE being re-checked at fire time (R-4e).
# Messages name the rule or column, never a value.
FUNCTIONS_DDL = f"""
CREATE FUNCTION {S}.m5b_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'app.% is append-only (% refused)', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$;
CREATE FUNCTION {S}.pat_audit_insert_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF current_user = '{API}' AND NEW.action <> 'expired_on_use' THEN
        RAISE EXCEPTION 'app.pat_audit: role {API} may only record expired_on_use'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$$;
CREATE FUNCTION {S}.approval_requests_insert_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status IS DISTINCT FROM 'awaiting_approval' OR NEW.revision IS DISTINCT FROM 1
       OR NEW.approved_actions IS NOT NULL OR NEW.decided_at IS NOT NULL
       OR NEW.requested_by_user_id IS NOT NULL THEN
        RAISE EXCEPTION 'app.approval_requests: a new request must be a fresh awaiting_approval row'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE FUNCTION {S}.approval_requests_update_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    col text;
    old_row jsonb := to_jsonb(OLD);
    new_row jsonb := to_jsonb(NEW);
    awaiting boolean := OLD.status = 'awaiting_approval';
BEGIN
    FOREACH col IN ARRAY ARRAY[{", ".join(repr(c) for c in IMMUTABLE_REQUEST_COLUMNS)}]
    LOOP
        IF new_row -> col IS DISTINCT FROM old_row -> col THEN
            RAISE EXCEPTION 'app.approval_requests.% is immutable', col
                USING ERRCODE = 'check_violation';
        END IF;
    END LOOP;
    IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
        awaiting AND NEW.status IN ('approved', 'rejected', 'taken_over')) THEN
        RAISE EXCEPTION 'app.approval_requests.status: transition refused'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status = 'approved' AND (NEW.approved_actions IS NULL OR NEW.decided_at IS NULL) THEN
        RAISE EXCEPTION 'app.approval_requests.status: approved needs approved_actions and decided_at'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.revision IS DISTINCT FROM OLD.revision AND NOT (
        awaiting AND NEW.revision = OLD.revision + 1 AND NEW.approved_actions IS NOT NULL) THEN
        RAISE EXCEPTION 'app.approval_requests.revision: only +1 with approved_actions while awaiting_approval'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.approved_actions IS DISTINCT FROM OLD.approved_actions AND NOT awaiting THEN
        RAISE EXCEPTION 'app.approval_requests.approved_actions: only while awaiting_approval'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.decided_at IS DISTINCT FROM OLD.decided_at AND NOT (
        awaiting AND OLD.decided_at IS NULL) THEN
        RAISE EXCEPTION 'app.approval_requests.decided_at: set once, with the decision'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT (NEW.approvers_required @> OLD.approvers_required) THEN
        RAISE EXCEPTION 'app.approval_requests.approvers_required: may only grow'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.requested_by_user_id IS DISTINCT FROM OLD.requested_by_user_id AND NOT (
        awaiting AND OLD.requested_by_user_id IS NULL AND NEW.status = 'taken_over') THEN
        RAISE EXCEPTION 'app.approval_requests.requested_by_user_id: only with the takeover'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.assigned_to IS DISTINCT FROM OLD.assigned_to AND NOT awaiting THEN
        RAISE EXCEPTION 'app.approval_requests.assigned_to: only while awaiting_approval'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE FUNCTION {S}.approval_request_closures_insert_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM {S}.approval_requests r
                   WHERE r.id = NEW.approval_id AND r.status = 'approved') THEN
        RAISE EXCEPTION 'app.approval_request_closures: only an approved request can be closed'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status = 'consumed' AND NEW.reason IS DISTINCT FROM 'all_actions_executed' THEN
        RAISE EXCEPTION 'app.approval_request_closures: consumed needs all_actions_executed'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER pat_audit_insert_guard BEFORE INSERT ON {S}.pat_audit
    FOR EACH ROW EXECUTE FUNCTION {S}.pat_audit_insert_guard();
CREATE TRIGGER approval_requests_insert_guard BEFORE INSERT ON {S}.approval_requests
    FOR EACH ROW EXECUTE FUNCTION {S}.approval_requests_insert_guard();
CREATE TRIGGER approval_requests_update_guard BEFORE UPDATE ON {S}.approval_requests
    FOR EACH ROW EXECUTE FUNCTION {S}.approval_requests_update_guard();
CREATE TRIGGER approval_request_closures_insert_guard
    BEFORE INSERT ON {S}.approval_request_closures
    FOR EACH ROW EXECUTE FUNCTION {S}.approval_request_closures_insert_guard();
"""


def _statements(sql: str) -> list[str]:
    """Split a DDL script into statements (asyncpg prepares one statement at a time); a `;`
    inside a `$$ ... $$` function body does not end a statement."""
    out: list[str] = []
    current: list[str] = []
    in_body = False
    for line in sql.splitlines():
        current.append(line)
        in_body ^= line.count("$$") % 2 == 1
        if not in_body and line.rstrip().endswith(";"):
            out.append("\n".join(current).strip().removesuffix(";"))
            current = []
    if "\n".join(current).strip():
        out.append("\n".join(current).strip())
    return out


def upgrade() -> None:
    bind = op.get_bind()
    require_role(bind, "app_api")
    require_role(bind, "app_worker")
    # 1. Nothing is granted by default any more (R-4d: removes the per-schema entry of 0005).
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {S} REVOKE SELECT, INSERT, UPDATE ON TABLES"
        f" FROM {WORKER}"
    )
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {S} REVOKE USAGE, SELECT ON SEQUENCES FROM {WORKER}"
    )
    # 2. Tables, views, guards.
    for statement in _statements(TABLES_DDL + VIEWS_DDL + FUNCTIONS_DDL):
        op.execute(statement)
    for table in APPEND_ONLY:
        op.execute(
            f"CREATE TRIGGER {table}_no_update_delete BEFORE UPDATE OR DELETE ON {S}.{table}"
            f" FOR EACH ROW EXECUTE FUNCTION {S}.m5b_append_only()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {S}.{table}"
            f" FOR EACH STATEMENT EXECUTE FUNCTION {S}.m5b_append_only()"
        )
    # 3. Explicit grants (PG1: table-level privileges first revoked, then columns granted).
    for rel in (*NEW_TABLES, "approval_status", "approval_tokens_ready"):
        op.execute(f"REVOKE ALL ON {S}.{rel} FROM PUBLIC, {API}, {WORKER}")
    op.execute(f"REVOKE UPDATE ON {S}.tickets FROM {WORKER}")
    op.execute(f"GRANT USAGE ON SCHEMA {S} TO {API}")
    for privileges, rel in API_GRANTS:
        op.execute(f"GRANT {privileges} ON {S}.{rel} TO {API}")
    for seq in SEQUENCES:
        op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {S}.{seq} TO {API}")
    for privileges, rel in WORKER_GRANTS:
        op.execute(f"GRANT {privileges} ON {S}.{rel} TO {WORKER}")


def downgrade() -> None:
    bind = op.get_bind()
    require_role(bind, "app_api")
    require_role(bind, "app_worker")
    op.execute(f"DROP VIEW IF EXISTS {S}.approval_tokens_ready")
    op.execute(f"DROP VIEW IF EXISTS {S}.approval_status")
    for table in reversed(NEW_TABLES):
        op.execute(f"DROP TABLE IF EXISTS {S}.{table}")
    for fn in (
        "approval_request_closures_insert_guard",
        "approval_requests_update_guard",
        "approval_requests_insert_guard",
        "pat_audit_insert_guard",
        "m5b_append_only",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS {S}.{fn}()")
    op.execute(f"ALTER TABLE {S}.messages DROP COLUMN sweep_count")
    op.execute(f"ALTER TABLE {S}.tickets DROP CONSTRAINT ck_tickets_escalated_to")
    op.execute(f"ALTER TABLE {S}.tickets DROP COLUMN escalated_to")
    # Back to the 0005 privileges: app_api has none, app_worker its table grants and defaults.
    for table in ("tickets", "messages", "attachments", "ticket_events"):
        op.execute(f"REVOKE ALL ON {S}.{table} FROM {API}")
    for seq in SEQUENCES:
        op.execute(f"REVOKE ALL ON SEQUENCE {S}.{seq} FROM {API}")
    op.execute(f"REVOKE USAGE ON SCHEMA {S} FROM {API}")
    op.execute(f"REVOKE UPDATE ON {S}.tickets FROM {WORKER}")
    op.execute(f"GRANT UPDATE ON {S}.tickets TO {WORKER}")
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {S} GRANT SELECT, INSERT, UPDATE ON TABLES TO {WORKER}"
    )
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {S} GRANT USAGE, SELECT ON SEQUENCES TO {WORKER}"
    )
