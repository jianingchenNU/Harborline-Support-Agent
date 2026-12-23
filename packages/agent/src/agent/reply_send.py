"""The steps of sending one stored reply draft (M6.3; taken out of `send_reply` in M7.B6).

The graph node `agent.nodes.send_reply` and the job `worker.release` (a reply that a person
released) use the same steps, so that there is one claim, one hand-over to the mail port and one
record of the outcome:

1. `claim_reply`: the `app.outbound_messages` row of kind `reply` in status `sending`. The caller
   decides under its locks in the same transaction and COMMITS it before the send; the partial
   unique index `uq_outbound_messages_reply_draft` lets a draft be claimed once;
2. `deliver`: the one place that hands a reply to `OutboundMail.send`; never retried;
3. `write_sent`, `write_failed`, or, for a row found `sending` later, `write_uncertain`.

The `write_*` functions and the claim work in the caller's transaction and commit nothing. Events
and logs carry ids and exception class names only: no address, no text.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from agent.nodes.send_gate import hold_draft
from agent.outbound import OutboundEmail, OutboundMail
from common.approvals.models import OutboundMessage, ReplyDraft
from common.logging import get_logger
from common.tickets.events import append_event
from common.tickets.models import Message, Ticket, TicketEvent

ACTOR = "system"
KIND = "reply"
SENDING, SENT, FAILED = "sending", "sent", "failed"
SEND_FAILED = "send_failed"
REPLY_UNCERTAIN = "reply_uncertain"  # review reason and ticket flag
EVENT_SENT = "reply.sent"
EVENT_FAILED = "reply.failed"
EVENT_UNCERTAIN = "message.reply_uncertain"

_log = get_logger(__name__)


async def reply_row(session: AsyncSession, draft_id: UUID) -> tuple[UUID, str] | None:
    """(id, status) of the draft's reply row, if it was claimed already."""
    stmt = select(OutboundMessage.id, OutboundMessage.status).where(
        OutboundMessage.draft_id == draft_id, OutboundMessage.kind == KIND
    )
    found = (await session.execute(stmt)).one_or_none()
    return None if found is None else (found[0], str(found[1]))


async def claim_reply(
    session: AsyncSession,
    *,
    ticket_id: UUID,
    message_id: UUID,
    draft_id: UUID,
    version: object,
    to_addr: str,
    now: datetime,
) -> OutboundMessage:
    """The claim; `now` is the time the rate count used."""
    row = OutboundMessage(
        ticket_id=ticket_id,
        message_id=message_id,
        kind=KIND,
        template_version=f"draft:{version}",
        to_addr=to_addr,
        status=SENDING,
        claimed_at=now,
        draft_id=draft_id,
    )
    session.add(row)
    await session.flush()
    return row


async def reply_email(
    session: AsyncSession, message: Message, row: OutboundMessage
) -> OutboundEmail:
    """The mail of a claimed draft, as an answer to `message`."""
    stored = await session.get(ReplyDraft, row.draft_id)
    if stored is None:  # pragma: no cover - the FK holds it
        raise RuntimeError("the claimed draft does not exist")
    references = tuple(r for r in (message.references or []) if r)
    if message.message_id not in references:
        references = (*references, message.message_id)
    return OutboundEmail(
        to=row.to_addr,
        subject=stored.subject,
        body_text=stored.body_text,
        in_reply_to=message.message_id,
        references=references,
        ticket_id=row.ticket_id,
    )


async def deliver(outbound: OutboundMail, email: OutboundEmail) -> tuple[str, str | None]:
    """Hand the mail to the port, once: (its Message-ID, None) or ("", exception class name)."""
    try:
        return await outbound.send(email), None
    except Exception as err:  # the mail server refused or did not answer: never retried
        cause = type(err).__name__
        _log.warning("reply_send_failed", ticket_id=str(email.ticket_id), error=cause)
        return "", cause


async def write_sent(
    session: AsyncSession,
    *,
    draft_id: UUID,
    outbound_id: UUID,
    email: OutboundEmail,
    returned_id: str,
    from_addr: str,
    now: datetime,
) -> None:
    """The row `sent`, the outbound `app.messages` row, event `reply.sent`."""
    await session.execute(
        update(OutboundMessage)
        .where(OutboundMessage.id == outbound_id)
        .values(status=SENT, sent_at=now)
    )
    inserted = await session.execute(
        pg_insert(Message)
        .values(
            ticket_id=email.ticket_id,
            direction="outbound",
            message_id=returned_id,
            in_reply_to=email.in_reply_to,
            references=list(email.references),
            from_addr=from_addr,
            to_addrs=[email.to],
            subject=email.subject,
            body_text=email.body_text,
            received_at=now,
            processed_at=now,
        )
        .on_conflict_do_nothing(index_elements=["message_id"])
        .returning(Message.id)
    )
    if inserted.first() is None:  # a Message-ID already stored: the mail went out anyway
        _log.warning("reply_message_id_exists", ticket_id=str(email.ticket_id))
    await append_event(
        session,
        ticket_id=email.ticket_id,
        type=EVENT_SENT,
        actor=ACTOR,
        payload={
            "draft_id": str(draft_id),
            "outbound_id": str(outbound_id),
            "message_id": returned_id,
        },
    )


async def write_failed(
    session: AsyncSession,
    *,
    ticket_id: UUID,
    draft: dict[str, Any],
    outbound_id: UUID,
    cause: str,
) -> None:
    """The row `failed`, event `reply.failed`, the draft held (`send_failed`; `draft` is updated
    as `hold_draft` does it)."""
    await session.execute(
        update(OutboundMessage)
        .where(OutboundMessage.id == outbound_id, OutboundMessage.status == SENDING)
        .values(status=FAILED)
    )
    await append_event(
        session,
        ticket_id=ticket_id,
        type=EVENT_FAILED,
        actor=ACTOR,
        payload={
            "draft_id": str(draft["draft_id"]),
            "outbound_id": str(outbound_id),
            "reason": cause,
        },
    )
    await hold_draft(session, ticket_id, draft, SEND_FAILED)


async def write_uncertain(
    session: AsyncSession, ticket: Ticket, *, draft_id: UUID, outbound_id: UUID
) -> None:
    """A row left in `sending` (the mail may have gone out): the ticket's flag, once per ticket,
    and the event, once per draft."""
    await session.refresh(ticket, with_for_update=True)
    if REPLY_UNCERTAIN not in ticket.flags:
        ticket.flags = [*ticket.flags, REPLY_UNCERTAIN]
    written = select(TicketEvent.id).where(
        TicketEvent.ticket_id == ticket.id,
        TicketEvent.type == EVENT_UNCERTAIN,
        TicketEvent.payload["draft_id"].astext == str(draft_id),
    )
    if (await session.execute(written.limit(1))).first() is not None:
        return
    await append_event(
        session,
        ticket_id=ticket.id,
        type=EVENT_UNCERTAIN,
        actor=ACTOR,
        payload={"draft_id": str(draft_id), "outbound_id": str(outbound_id)},
    )


__all__ = [
    "EVENT_FAILED",
    "EVENT_SENT",
    "EVENT_UNCERTAIN",
    "FAILED",
    "KIND",
    "REPLY_UNCERTAIN",
    "SENDING",
    "SEND_FAILED",
    "SENT",
    "claim_reply",
    "deliver",
    "reply_email",
    "reply_row",
    "write_failed",
    "write_sent",
    "write_uncertain",
]
