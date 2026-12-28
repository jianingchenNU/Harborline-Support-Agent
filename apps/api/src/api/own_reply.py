"""A person's own reply on a ticket they have taken (M7b.3): it answers the newest message of the
ticket's verified contact and goes to that address only. Nothing is sent here: the text and the
decision are stored, and the job of a released reply (`worker.release`) sends it, once.

The page makes the id of the reply, which is the id of the draft: the same request again is the
same reply."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from agent.drafting.language import detect
from agent.drafting.render import assisted_signature, person_signature, split_signature
from agent.held_reply import MESSAGE_SEQ, reply_recipient
from api.approvals.errors import ApiError
from api.approvals.service import ESCALATED_TAKEOVER_ROLES
from api.auth import AuthenticatedUser
from api.person_draft import (
    TextContext,
    accepted_text,
    check_text,
    confirmed_payload,
    draft_language,
    store_person_draft,
    text_context,
)
from common.approvals.models import (
    DRAFT_RELEASED,
    OWN_REPLY,
    DraftSuggestion,
    ReplyDecision,
    ReplyDraft,
)
from common.db import session_now
from common.lexicon import LANGUAGES
from common.money import Money
from common.tickets.events import append_event
from common.tickets.models import Message, Ticket
from common.tickets.status import TicketStatus

EVENT_WRITTEN = "reply.written"

_NEWEST = text(
    "SELECT m.id FROM app.messages m JOIN app.tickets t ON t.id = m.ticket_id"  # noqa: S608
    " WHERE m.ticket_id = :t AND m.direction = 'inbound' AND m.sender_verified"
    f" AND m.buyer_id = t.buyer_id ORDER BY m.received_at DESC, {MESSAGE_SEQ} DESC LIMIT 1"
)


async def reply_target(session: AsyncSession, ticket: Ticket) -> tuple[Message, str] | None:
    """(the message an own reply answers, the only address it goes to)."""
    message_id = await session.scalar(_NEWEST, {"t": ticket.id})
    if message_id is None:
        return None
    message = await session.get_one(Message, message_id)
    to_addr = reply_recipient(ticket, message)
    return None if to_addr is None else (message, to_addr)


def require_owner(ticket: Ticket, user: AuthenticatedUser) -> None:
    """The person who has the ticket now; of an escalated one, only who may take such a ticket."""
    if ticket.assignee_id != str(user.user_id):
        raise ApiError(403, "not_ticket_owner")
    escalated = ticket.status == TicketStatus.ESCALATED.value
    if escalated and not user.roles & ESCALATED_TAKEOVER_ROLES:
        raise ApiError(403, "role_not_permitted")


async def own_reply_context(
    session: AsyncSession, user: AuthenticatedUser, ticket: Ticket, reply_text: str
) -> tuple[Message, TextContext]:
    """The answered message and what the text is checked against, or why this person cannot
    write one. The language is the one the text is written in, else that of the latest draft."""
    require_owner(ticket, user)
    if ticket.status == TicketStatus.CLOSED.value:
        raise ApiError(409, "ticket_closed")
    target = await reply_target(session, ticket)
    if target is None:
        raise ApiError(409, "no_verified_address")
    message, to_addr = target
    language = detect(reply_text)
    if language not in LANGUAGES:
        language = await draft_language(session, message.id)
    context = await text_context(
        session, ticket.id, message.id, recipient=to_addr, language=language
    )
    return message, context


async def store_own_reply(
    session: AsyncSession,
    user: AuthenticatedUser,
    ticket_id: UUID,
    reply_id: UUID,
    message_id: UUID,
    reply_text: str,
    confirmed: Sequence[Money],
    *,
    own_domains: Iterable[str],
    suggestion_id: UUID | None = None,
) -> None:
    """Store the text as a released draft with this person's decision, or raise `ApiError`.
    `suggestion_id`: the requested draft it began with; the signature then says so (M8.0b)."""
    ticket = await session.get(Ticket, ticket_id, with_for_update=True, populate_existing=True)
    if ticket is None:
        raise ApiError(404, "not_found")
    known = await session.get(ReplyDraft, reply_id, populate_existing=True)
    if known is not None:
        same = split_signature(known.body_text)[0].strip() == split_signature(reply_text)[0].strip()
        mine = known.ticket_id == ticket_id and known.edited_by == user.user_id
        if mine and same and known.status == DRAFT_RELEASED:
            return
        raise ApiError(409, "reply_exists")
    message, context = await own_reply_context(session, user, ticket, reply_text)
    if message.id != message_id:
        raise ApiError(409, "newer_message")
    if suggestion_id is not None:
        used = await session.get(DraftSuggestion, suggestion_id)
        if (
            used is None
            or (used.ticket_id, used.message_id) != (ticket_id, message.id)
            or used.requested_by != user.user_id
            or used.status != "ready"
        ):
            raise ApiError(409, "draft_not_usable")
    findings = check_text(context, reply_text, roles=user.roles, own_domains=own_domains)
    amounts, warnings = accepted_text(findings, confirmed)
    language = context.language or "en"
    draft = await store_person_draft(
        session,
        ticket,
        message,
        user,
        reply_text,
        status=DRAFT_RELEASED,
        language=language,
        signature=person_signature(language)
        if suggestion_id is None
        else assisted_signature(language),
        findings=warnings,
        draft_id=reply_id,
    )
    session.add(
        ReplyDecision(
            draft_id=draft.id,
            ticket_id=ticket_id,
            user_id=user.user_id,
            pat_id=user.pat_id,
            decision="release",
            hold_reason=OWN_REPLY,
            comment="",
            at=session_now(session),
        )
    )
    payload = {"draft_id": str(draft.id), "message_id": str(message.id)}
    if suggestion_id is not None:
        payload["suggestion_id"] = str(suggestion_id)
    await append_event(
        session,
        ticket_id=ticket_id,
        type=EVENT_WRITTEN,
        actor=f"user:{user.user_id}",
        payload=payload | confirmed_payload(amounts),
    )


__all__ = ["own_reply_context", "reply_target", "require_owner", "store_own_reply"]
