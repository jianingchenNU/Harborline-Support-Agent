"""ORM models of the ticket tables in schema `app` (plan §10; migration 0002).

Sender verification is per message (changelog v1.1.5): `messages.sender_verified`,
`contact_id` and `buyer_id` describe that message only. `tickets.buyer_id` is set once, by the
first verified message; a DB trigger refuses any later change. `ticket_events` is append-only
(DB triggers refuse UPDATE, DELETE and TRUNCATE).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Integer,
    Sequence,
    Text,
    Uuid,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from common.db import Base
from common.tickets.status import TicketStatus
from common.time import utcnow

TICKET_NO_START = 100001
TICKET_NO_SEQ = Sequence("ticket_no_seq", start=TICKET_NO_START, metadata=Base.metadata)

DIRECTIONS = ("inbound", "outbound")

_EMPTY_LIST = text("'[]'::jsonb")
_EMPTY_OBJECT = text("'{}'::jsonb")


def _in_list(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class _UuidKeyed(Base):
    """UUID primary key that is already set on the new object (before the first flush)."""

    __abstract__ = True

    id: Mapped[UUID] = mapped_column(
        Uuid(), primary_key=True, default=uuid4, server_default=text("gen_random_uuid()")
    )

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("id", uuid4())
        super().__init__(**kwargs)


class Ticket(_UuidKeyed):
    __tablename__ = "tickets"
    __table_args__ = (
        CheckConstraint(_in_list("status", tuple(s.value for s in TicketStatus)), name="status"),
    )

    ticket_no: Mapped[int] = mapped_column(
        BigInteger(), server_default=TICKET_NO_SEQ.next_value(), unique=True
    )
    status: Mapped[str] = mapped_column(
        Text(), default=TicketStatus.NEW.value, server_default=TicketStatus.NEW.value
    )
    status_reason: Mapped[str | None] = mapped_column(Text())
    priority: Mapped[str | None] = mapped_column(Text())
    buyer_id: Mapped[str | None] = mapped_column(Text())
    contact_id: Mapped[str | None] = mapped_column(Text())
    language: Mapped[str | None] = mapped_column(Text())
    primary_intent: Mapped[str | None] = mapped_column(Text())
    assignee_id: Mapped[str | None] = mapped_column(Text())
    autonomy_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB())
    flags: Mapped[list[str]] = mapped_column(JSONB(), default=list, server_default=_EMPTY_LIST)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    sla_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set by the worker's `escalate` node (M5.5, migration 0006); CHECK in ('compliance').
    escalated_to: Mapped[str | None] = mapped_column(Text())

    @property
    def ref(self) -> str:
        return f"HL-#{self.ticket_no}"


class Message(_UuidKeyed):
    __tablename__ = "messages"
    __table_args__ = (CheckConstraint(_in_list("direction", DIRECTIONS), name="direction"),)

    ticket_id: Mapped[UUID] = mapped_column(ForeignKey(Ticket.id), index=True)
    direction: Mapped[str] = mapped_column(Text())
    channel: Mapped[str] = mapped_column(Text(), default="email", server_default="email")
    message_id: Mapped[str] = mapped_column(Text(), unique=True)
    in_reply_to: Mapped[str | None] = mapped_column(Text(), index=True)
    references: Mapped[list[str]] = mapped_column(JSONB(), default=list, server_default=_EMPTY_LIST)
    from_addr: Mapped[str] = mapped_column(Text())
    to_addrs: Mapped[list[str]] = mapped_column(JSONB(), default=list, server_default=_EMPTY_LIST)
    subject: Mapped[str | None] = mapped_column(Text())
    headers: Mapped[dict[str, Any]] = mapped_column(
        JSONB(), default=dict, server_default=_EMPTY_OBJECT
    )
    body_text: Mapped[str | None] = mapped_column(Text())
    body_en: Mapped[str | None] = mapped_column(Text())
    language: Mapped[str | None] = mapped_column(Text())
    raw_uri: Mapped[str | None] = mapped_column(Text())
    raw_sha256: Mapped[str | None] = mapped_column(Text())
    auth_results: Mapped[dict[str, Any] | None] = mapped_column(JSONB())
    # Per message, never inherited from the ticket (owner decision A, changelog v1.1.5).
    sender_verified: Mapped[bool] = mapped_column(Boolean(), default=False, server_default=false())
    contact_id: Mapped[str | None] = mapped_column(Text())
    buyer_id: Mapped[str | None] = mapped_column(Text())
    classification: Mapped[dict[str, Any] | None] = mapped_column(JSONB())
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # NULL until the worker finished the message (owner decision B).
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Times the sweeper re-enqueued this message (M5.7, migration 0006).
    sweep_count: Mapped[int] = mapped_column(Integer(), default=0, server_default=text("0"))


class Attachment(_UuidKeyed):
    __tablename__ = "attachments"

    message_id: Mapped[UUID] = mapped_column(ForeignKey(Message.id), index=True)
    filename: Mapped[str] = mapped_column(Text())
    mime: Mapped[str] = mapped_column(Text())
    size: Mapped[int] = mapped_column(BigInteger())
    uri: Mapped[str | None] = mapped_column(Text())
    sha256: Mapped[str] = mapped_column(Text())
    extracted_text: Mapped[str | None] = mapped_column(Text())
    vision_summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB())
    quarantined: Mapped[bool] = mapped_column(Boolean(), default=False, server_default=false())
    quarantine_reason: Mapped[str | None] = mapped_column(Text())


class TicketEvent(Base):
    """Append-only audit row; never updated or deleted (DB triggers)."""

    __tablename__ = "ticket_events"

    id: Mapped[int] = mapped_column(BigInteger(), Identity(), primary_key=True)
    ticket_id: Mapped[UUID] = mapped_column(ForeignKey(Ticket.id), index=True)
    type: Mapped[str] = mapped_column(Text())
    actor: Mapped[str] = mapped_column(Text())
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB(), default=dict, server_default=_EMPTY_OBJECT
    )
    policy_version: Mapped[str | None] = mapped_column(Text())
    trace_id: Mapped[str | None] = mapped_column(Text())
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class TicketRunLease(Base):
    """Fenced per-ticket run lease (migration 0005; owner ruling B, changelog v1.1.15).

    One row per ticket: the run that holds it (`holder`, `message_id`) until `expires_at`, and
    a fencing counter `fence` that grows on every takeover. Every node-effect transaction
    checks holder and fence and writes nothing when the lease was lost.
    """

    __tablename__ = "ticket_run_leases"

    ticket_id: Mapped[UUID] = mapped_column(ForeignKey(Ticket.id), primary_key=True)
    message_id: Mapped[UUID] = mapped_column(ForeignKey(Message.id))
    holder: Mapped[str] = mapped_column(Text())
    fence: Mapped[int] = mapped_column(BigInteger())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class GraphNodeEffect(Base):
    """The effect of one graph node, recorded once per (message_id, node, seq) (migration 0005).

    A node replayed after a crash finds its recorded effect instead of applying it again.
    """

    __tablename__ = "graph_node_effects"

    message_id: Mapped[UUID] = mapped_column(ForeignKey(Message.id), primary_key=True)
    node: Mapped[str] = mapped_column(Text(), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer(), primary_key=True)
    update: Mapped[dict[str, Any]] = mapped_column(JSONB())
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


__all__ = [
    "DIRECTIONS",
    "TICKET_NO_SEQ",
    "TICKET_NO_START",
    "Attachment",
    "GraphNodeEffect",
    "Message",
    "Ticket",
    "TicketEvent",
    "TicketRunLease",
]
