"""ORM models of the M5b tables in schema `app` (m5b-plan §2; migration 0006).

Users and personal access tokens (approver authentication), approval requests and their
worker-written closures, API-written decisions, minted tokens (≤ 15 min at rest), the SLA,
notification, outbound, takeover, case-file and watcher tables. Grants, guard triggers and the
two views (`approval_status`, `approval_tokens_ready`) live in the migration only.

Money is never stored here as a float: amounts sit inside the JSON of the proposed actions as
int minor units + ISO-4217 currency (policy.actions).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CHAR,
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from common.db import Base
from common.tickets.models import Message, Ticket

USER_ROLES = ("specialist", "supervisor", "finance", "compliance", "admin")
APPROVER_ROLES = ("supervisor", "finance")
PAT_PREFIX = "hlpat_"
PAT_MAX_DAYS = 30
PAT_AUDIT_ACTIONS = ("issued", "revoked", "expired_on_use")
SESSION_END_REASONS = (
    "signed_out",
    "idle_timeout",
    "expired",
    "token_revoked",
    "token_expired",
    "user_inactive",
)

_GEN_UUID = text("gen_random_uuid()")


def _uuid_pk() -> Mapped[UUID]:
    return mapped_column(Uuid(), primary_key=True, server_default=_GEN_UUID)


def _now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class User(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = _uuid_pk()
    email: Mapped[str] = mapped_column(Text(), unique=True)
    name: Mapped[str] = mapped_column(Text())
    roles: Mapped[list[str]] = mapped_column(ARRAY(Text()))
    active: Mapped[bool] = mapped_column(Boolean(), server_default=true())
    created_at: Mapped[datetime] = _now()


class PersonalAccessToken(Base):
    """`hlpat_` token, stored only as the lower-case hex SHA-256 of the full token string."""

    __tablename__ = "personal_access_tokens"

    id: Mapped[UUID] = _uuid_pk()
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), index=True)
    token_sha256: Mapped[str] = mapped_column(CHAR(64), unique=True)
    label: Mapped[str] = mapped_column(Text())
    created_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PatAudit(Base):
    """Append-only: `issued`/`revoked` by scripts/users.py (owner), `expired_on_use` by the API
    (at most one per PAT)."""

    __tablename__ = "pat_audit"
    __table_args__ = (
        Index(
            "uq_pat_audit_expired_on_use",
            "pat_id",
            unique=True,
            postgresql_where=text("action = 'expired_on_use'"),
        ),
    )

    id: Mapped[UUID] = _uuid_pk()
    pat_id: Mapped[UUID] = mapped_column(ForeignKey(PersonalAccessToken.id), index=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    action: Mapped[str] = mapped_column(Text())
    actor: Mapped[str] = mapped_column(Text())
    at: Mapped[datetime] = _now()


class ApprovalRequest(Base):
    """One row per approval round of a message run (worker columns + API-only columns)."""

    __tablename__ = "approval_requests"
    __table_args__ = (UniqueConstraint("message_id", "round"),)

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    ticket_id: Mapped[UUID] = mapped_column(ForeignKey(Ticket.id), index=True)
    message_id: Mapped[UUID] = mapped_column(ForeignKey(Message.id))
    round: Mapped[int] = mapped_column(Integer())
    thread_id: Mapped[str] = mapped_column(Text())
    checkpoint_ns: Mapped[str] = mapped_column(Text())
    node: Mapped[str] = mapped_column(Text())
    buyer_id: Mapped[str] = mapped_column(Text())
    actions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB())
    verdicts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB())
    policy_facts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB())
    approvers_required: Mapped[list[str]] = mapped_column(ARRAY(Text()))
    tier: Mapped[str] = mapped_column(Text())
    sla_business_hours: Mapped[int] = mapped_column(Integer())
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    remind_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    assigned_to: Mapped[str] = mapped_column(Text())
    requested_by_user_id: Mapped[UUID | None] = mapped_column(ForeignKey(User.id))
    status: Mapped[str] = mapped_column(Text(), server_default="awaiting_approval")
    revision: Mapped[int] = mapped_column(Integer(), server_default=text("1"))
    approved_actions: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApprovalRequestClosure(Base):
    """Worker-written terminal fact of an approved request (INSERT only, one per request)."""

    __tablename__ = "approval_request_closures"

    approval_id: Mapped[UUID] = mapped_column(ForeignKey(ApprovalRequest.id), primary_key=True)
    status: Mapped[str] = mapped_column(Text())
    reason: Mapped[str] = mapped_column(Text())
    at: Mapped[datetime] = _now()


class ApprovalDecision(Base):
    """API-written, append-only; `user_id` and `pat_id` on every decision (ruling 5).

    A key row may replace an invalidated key of the same request, revision and role
    (`replaces_decision_id`, migration 0007): per (request, revision, role) the key rows form
    one chain whose last row is the key that counts."""

    __tablename__ = "approval_decisions"
    __table_args__ = (
        UniqueConstraint(
            "id", "approval_id", "revision", "role_key", name="uq_approval_decisions_key_ref"
        ),
        ForeignKeyConstraint(
            ["replaces_decision_id", "approval_id", "revision", "role_key"],
            [
                "app.approval_decisions.id",
                "app.approval_decisions.approval_id",
                "app.approval_decisions.revision",
                "app.approval_decisions.role_key",
            ],
            name="fk_approval_decisions_replaces_same_key",
        ),
        Index(
            "uq_approval_decisions_role_key",
            "approval_id",
            "revision",
            "role_key",
            unique=True,
            postgresql_where=text("role_key IS NOT NULL AND replaces_decision_id IS NULL"),
        ),
        Index(
            "uq_approval_decisions_replaces",
            "replaces_decision_id",
            unique=True,
            postgresql_where=text("replaces_decision_id IS NOT NULL"),
        ),
        Index(
            "uq_approval_decisions_user_key",
            "approval_id",
            "revision",
            "user_id",
            unique=True,
            postgresql_where=text("decision IN ('approve', 'edit')"),
        ),
    )

    id: Mapped[UUID] = _uuid_pk()
    approval_id: Mapped[UUID] = mapped_column(ForeignKey(ApprovalRequest.id), index=True)
    revision: Mapped[int] = mapped_column(Integer())
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    decision: Mapped[str] = mapped_column(Text())
    role_key: Mapped[str | None] = mapped_column(Text())
    edited_action: Mapped[dict[str, Any] | None] = mapped_column(JSONB())
    pat_id: Mapped[UUID] = mapped_column(ForeignKey(PersonalAccessToken.id))
    policy_version: Mapped[str | None] = mapped_column(Text())
    comment: Mapped[str] = mapped_column(Text(), server_default="")
    at: Mapped[datetime] = _now()
    replaces_decision_id: Mapped[UUID | None] = mapped_column(Uuid())


class ApprovalToken(Base):
    """A minted approval token (compact JWT), at rest ≤ 15 min. No index, unique, check or
    foreign key covers `token` (a violation's DETAIL would echo it, m5b-plan §2.6)."""

    __tablename__ = "approval_tokens"
    __table_args__ = (PrimaryKeyConstraint("approval_id", "action_index"),)

    approval_id: Mapped[UUID] = mapped_column(ForeignKey(ApprovalRequest.id))
    action_index: Mapped[int] = mapped_column(Integer())
    jti: Mapped[UUID] = mapped_column(Uuid(), unique=True)
    token: Mapped[str] = mapped_column(Text())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()


class ApprovalSlaAction(Base):
    __tablename__ = "approval_sla_actions"
    __table_args__ = (PrimaryKeyConstraint("approval_id", "kind"),)

    approval_id: Mapped[UUID] = mapped_column(ForeignKey(ApprovalRequest.id))
    kind: Mapped[str] = mapped_column(Text())
    at: Mapped[datetime] = _now()


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[UUID] = _uuid_pk()
    recipient: Mapped[str] = mapped_column(Text())
    kind: Mapped[str] = mapped_column(Text())
    approval_id: Mapped[UUID | None] = mapped_column(ForeignKey(ApprovalRequest.id))
    ticket_id: Mapped[UUID] = mapped_column(ForeignKey(Ticket.id), index=True)
    created_at: Mapped[datetime] = _now()
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OutboundMessage(Base):
    """At most one holding reply per ticket, ever, and one reply row per draft (partial unique
    indexes)."""

    __tablename__ = "outbound_messages"
    __table_args__ = (
        Index(
            "uq_outbound_messages_holding_reply",
            "ticket_id",
            unique=True,
            postgresql_where=text("kind = 'holding_reply'"),
        ),
        # M6.3 (migration 0010): a reply draft is claimed once (claim before send)
        Index(
            "uq_outbound_messages_reply_draft",
            "draft_id",
            unique=True,
            postgresql_where=text("kind = 'reply'"),
        ),
    )

    id: Mapped[UUID] = _uuid_pk()
    ticket_id: Mapped[UUID] = mapped_column(ForeignKey(Ticket.id))
    message_id: Mapped[UUID] = mapped_column(ForeignKey(Message.id))
    kind: Mapped[str] = mapped_column(Text())
    template_version: Mapped[str] = mapped_column(Text())
    to_addr: Mapped[str] = mapped_column(Text())
    status: Mapped[str] = mapped_column(Text(), server_default="pending")
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()
    # M6.1 (migration 0008): the reply draft an outbound row of kind 'reply' sends (M6.3)
    draft_id: Mapped[UUID | None] = mapped_column(ForeignKey("app.reply_drafts.id"))


# M7.B6: what a person decided about a held draft; no graph run may overwrite these statuses
DRAFT_RELEASED, DRAFT_DISCARDED = "released", "discarded"
DECIDED_DRAFT_STATUSES = (DRAFT_RELEASED, DRAFT_DISCARDED)
OWN_REPLY = "own_reply"  # M7b.3: the `hold_reason` of a reply a person wrote; it was never held


class ReplyDraft(Base):
    """M6.1 (migration 0008): one version of the reply drafted for a message. A version's text
    never changes (the runtime roles may update `status`; the worker also `findings`, M6.2b);
    a new text is a new version and the earlier one becomes `superseded`. `author` is `agent`
    or `user:<uuid>` (an approver's text, change F, with `edited_by`)."""

    __tablename__ = "reply_drafts"
    __table_args__ = (UniqueConstraint("message_id", "version", name="uq_reply_drafts_version"),)

    id: Mapped[UUID] = _uuid_pk()
    ticket_id: Mapped[UUID] = mapped_column(ForeignKey(Ticket.id), index=True)
    message_id: Mapped[UUID] = mapped_column(ForeignKey(Message.id))
    version: Mapped[int] = mapped_column(Integer())
    kind: Mapped[str] = mapped_column(Text())
    language: Mapped[str] = mapped_column(Text())
    subject: Mapped[str] = mapped_column(Text())
    body_text: Mapped[str] = mapped_column(Text())
    paragraphs: Mapped[list[Any]] = mapped_column(JSONB())
    citations: Mapped[list[Any]] = mapped_column(JSONB(), server_default=text("'[]'::jsonb"))
    commitments: Mapped[list[Any]] = mapped_column(JSONB(), server_default=text("'[]'::jsonb"))
    status: Mapped[str] = mapped_column(Text())
    author: Mapped[str] = mapped_column(Text())
    edited_by: Mapped[UUID | None] = mapped_column(ForeignKey(User.id))
    created_at: Mapped[datetime] = _now()
    # M6.2b (migration 0009): the output guard's findings on this version ([{check, detail,
    # source: code | guard}]); [] when the pass that judged it was clean
    findings: Mapped[list[Any]] = mapped_column(JSONB(), server_default=text("'[]'::jsonb"))
    # M6 gate 3 (migration 0012, ruling R4): the evidence of the run that wrote this version
    # (`common.reply_numbers.ReplyEvidence.to_json`), written with the row; NULL on an older
    # draft (the decision API then fails closed). Never shown to a model, never logged.
    evidence_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB(), nullable=True)
    # M8.0 (migration 0014): the facts the draft was written from, [{"id", "content"}], for the
    # model check (`agent.drafting.facts`); NULL on an older draft and on a person's text
    facts: Mapped[list[Any] | None] = mapped_column(JSONB(), nullable=True)


class DraftSuggestion(Base):
    """M8.0b (migration 0014): a draft a person asked for on a ticket they have taken. The API
    inserts it `queued`; the worker's job makes it `ready` or `failed` (then `reason`). It is
    never sent: the person's own reply is a `ReplyDraft`."""

    __tablename__ = "draft_suggestions"
    __table_args__ = (
        Index(
            "uq_draft_suggestions_queued",
            "ticket_id",
            unique=True,
            postgresql_where=text("status = 'queued'"),
        ),
    )

    id: Mapped[UUID] = _uuid_pk()
    ticket_id: Mapped[UUID] = mapped_column(ForeignKey(Ticket.id), index=True)
    message_id: Mapped[UUID] = mapped_column(ForeignKey(Message.id))
    requested_by: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    instruction: Mapped[str] = mapped_column(Text(), server_default="")
    status: Mapped[str] = mapped_column(Text(), server_default="queued")
    reason: Mapped[str | None] = mapped_column(Text(), nullable=True)
    language: Mapped[str | None] = mapped_column(Text(), nullable=True)
    body_text: Mapped[str | None] = mapped_column(Text(), nullable=True)
    findings: Mapped[list[Any]] = mapped_column(JSONB(), server_default=text("'[]'::jsonb"))
    facts: Mapped[list[Any] | None] = mapped_column(JSONB(), nullable=True)
    created_at: Mapped[datetime] = _now()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserSession(Base):
    """A sign-in to the console (M7.B3, migration 0013), stored as the lower-case hex SHA-256 of
    the session id. It belongs to the access token it was opened with and never outlives it. An
    ended session never changes again (trigger)."""

    __tablename__ = "user_sessions"

    id: Mapped[UUID] = _uuid_pk()
    session_sha256: Mapped[str] = mapped_column(CHAR(64), unique=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    pat_id: Mapped[UUID] = mapped_column(ForeignKey(PersonalAccessToken.id))
    created_at: Mapped[datetime] = _now()
    last_seen_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_reason: Mapped[str | None] = mapped_column(Text())  # SESSION_END_REASONS


class ReplyDecision(Base):
    """API-written, append-only (M7.B3, migration 0013): who released or discarded a held reply.
    A draft may be released again after the worker held it once more; the newest row counts."""

    __tablename__ = "reply_decisions"
    __table_args__ = (
        Index(
            "uq_reply_decisions_discard",
            "draft_id",
            unique=True,
            postgresql_where=text("decision = 'discard'"),
        ),
    )

    id: Mapped[UUID] = _uuid_pk()
    draft_id: Mapped[UUID] = mapped_column(ForeignKey(ReplyDraft.id), index=True)
    ticket_id: Mapped[UUID] = mapped_column(ForeignKey(Ticket.id))
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    pat_id: Mapped[UUID] = mapped_column(ForeignKey(PersonalAccessToken.id))
    decision: Mapped[str] = mapped_column(Text())  # release | discard
    hold_reason: Mapped[str] = mapped_column(Text())  # the reason of the hold it decides
    comment: Mapped[str] = mapped_column(Text(), server_default=text("''"))
    at: Mapped[datetime] = _now()


class TicketTakeover(Base):
    """Append-only: who took a ticket over from the agent, and when."""

    __tablename__ = "ticket_takeovers"

    id: Mapped[UUID] = _uuid_pk()
    ticket_id: Mapped[UUID] = mapped_column(ForeignKey(Ticket.id), index=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    at: Mapped[datetime] = _now()


class CaseFile(Base):
    __tablename__ = "case_files"

    id: Mapped[UUID] = _uuid_pk()
    ticket_id: Mapped[UUID] = mapped_column(ForeignKey(Ticket.id), index=True)
    message_id: Mapped[UUID] = mapped_column(ForeignKey(Message.id), unique=True)
    reasons: Mapped[list[str]] = mapped_column(ARRAY(Text()))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB(), server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = _now()


class TicketWatcher(Base):
    __tablename__ = "ticket_watchers"
    __table_args__ = (PrimaryKeyConstraint("ticket_id", "watcher"),)

    ticket_id: Mapped[UUID] = mapped_column(ForeignKey(Ticket.id))
    watcher: Mapped[str] = mapped_column(Text())
    reason: Mapped[str] = mapped_column(Text())
    added_at: Mapped[datetime] = _now()


__all__ = [
    "APPROVER_ROLES",
    "DECIDED_DRAFT_STATUSES",
    "DRAFT_DISCARDED",
    "DRAFT_RELEASED",
    "OWN_REPLY",
    "PAT_AUDIT_ACTIONS",
    "PAT_MAX_DAYS",
    "PAT_PREFIX",
    "SESSION_END_REASONS",
    "USER_ROLES",
    "ApprovalDecision",
    "ApprovalRequest",
    "ApprovalRequestClosure",
    "ApprovalSlaAction",
    "ApprovalToken",
    "CaseFile",
    "DraftSuggestion",
    "Notification",
    "OutboundMessage",
    "PatAudit",
    "PersonalAccessToken",
    "ReplyDecision",
    "ReplyDraft",
    "TicketTakeover",
    "TicketWatcher",
    "User",
    "UserSession",
]
