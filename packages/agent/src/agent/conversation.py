"""The conversation of a ticket before the message of this run (M10, owner 2026-12-27).

One helper for `classify`, `sop_gather` and `sop_extract`: the earlier mails from verified
contacts of the ticket's buyer and the replies we sent to them, oldest first, at most
`MAX_EARLIER_MESSAGES` messages of `MAX_EARLIER_CHARS` characters each (the drafter's bounds).
It is empty when the message of the run is not from a verified contact of the ticket's buyer, so
a stranger's mail never opens it, and when nothing came before.

Every message, ours too (it can repeat what a buyer wrote), stands in an untrusted block of its
own, before the newest mail; `PROMPT` is added to the system message only when there is a
conversation, so the requests for a first mail stay as they were. Code decides who is in the
conversation and whether our question is still open; what a mail means stays with the model.

`open_request` (for `sop_extract` only, whose facts become claims, credit notes and order
changes) is the part our unanswered question belongs to: the last reply we sent is a clarifying
question, and the part starts after the last mail that is settled, because it led to a proposed
action or got another reply than a question (a holding reply settles nothing). So a later mail
never brings back a claim that was already proposed, whatever we asked in between, nor when
mails are handled out of order. The mail of the run itself settles nothing: with two requests it
proposes for the first before it reads the second.

A mail that was stopped for suspected injection, and what we replied to it, is left out.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Select, Text, cast, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from agent.message_order import MESSAGE_SEQ
from agent.prompt_files import load_prompt
from agent.untrusted import UNTRUSTED_EMAIL_TAG, wrap_untrusted
from common.approvals.models import OutboundMessage, ReplyDraft
from common.tickets.models import Message, Ticket, TicketEvent
from guards.injection import detect_injection

PROMPT = "conversation"
MAX_EARLIER_MESSAGES = 5
MAX_EARLIER_CHARS = 4_000
SENT_REPLY_TAG = "untrusted_sent_reply"
SENT = "sent"
CLARIFYING = "clarifying_question"
EVENT_ACTION_PROPOSED = "sop.action_proposed"
EVENT_INJECTION = "ticket.injection_suspected"


@dataclass(frozen=True)
class EarlierText:
    text: str
    ours: bool = False  # a reply we sent


@dataclass(frozen=True)
class Conversation:
    messages: tuple[EarlierText, ...] = ()
    open_request: tuple[EarlierText, ...] = ()

    @property
    def text(self) -> str:
        """What an identifier may be found in, beside the newest mail."""
        return "\n\n".join(m.text for m in self.messages)


NO_CONVERSATION = Conversation()


def from_ticket_buyer(message: Message, ticket: Ticket) -> bool:
    """The message's sender is a verified contact of the ticket's buyer."""
    return (
        message.sender_verified is True
        and message.buyer_id is not None
        and message.buyer_id == ticket.buyer_id
    )


def _mail_text(message: Message) -> str:
    subject = (message.subject or "").strip()
    written = [f"Subject: {subject}"] if subject else []
    if message.body_en:
        written.append(message.body_en)
    return "\n\n".join(written)[:MAX_EARLIER_CHARS]


def _stopped(mail: Message) -> bool:
    """The input guard's own rules on the mail. A mail that is escalated before `classify` has no
    `ticket.injection_suspected` event."""
    return any(detect_injection(x).rules for x in (mail.subject, mail.body_text, mail.body_en) if x)


async def earlier_mails(session: AsyncSession, message: Message, ticket: Ticket) -> list[Message]:
    """The newest `MAX_EARLIER_MESSAGES` mails before `message` from verified contacts of the
    ticket's buyer, oldest first, without those stopped for suspected injection. The caller has
    checked that `message` itself is the buyer's (`from_ticket_buyer`)."""
    m = aliased(Message, name="m")
    found = await session.scalars(
        select(m)
        .where(
            m.ticket_id == ticket.id,
            m.id != message.id,
            m.direction == "inbound",
            m.sender_verified.is_(True),
            m.buyer_id == ticket.buyer_id,
            m.received_at <= message.received_at,
            cast(m.id, Text).not_in(_mails_with(ticket, EVENT_INJECTION)),
        )
        .order_by(m.received_at.desc(), text(f"{MESSAGE_SEQ} DESC"), m.id)
    )
    return [mail for mail in found if not _stopped(mail)][:MAX_EARLIER_MESSAGES][::-1]


async def load_conversation(
    session: AsyncSession, message: Message, ticket: Ticket
) -> Conversation:
    if not from_ticket_buyer(message, ticket):
        return NO_CONVERSATION
    mails = await earlier_mails(session, message, ticket)
    if not mails:
        return NO_CONVERSATION
    # `claimed_at` is the wall clock, so the order holds while the run clock stands still
    replies = (
        await session.execute(
            select(OutboundMessage, ReplyDraft.kind, ReplyDraft.body_text)
            .outerjoin(ReplyDraft, ReplyDraft.id == OutboundMessage.draft_id)
            .where(OutboundMessage.ticket_id == ticket.id, OutboundMessage.message_id != message.id)
            .order_by(OutboundMessage.claimed_at.nulls_first(), OutboundMessage.id)
        )
    ).all()
    settled_by_action = await session.scalars(_mails_with(ticket, EVENT_ACTION_PROPOSED))
    acted: set[str] = {str(x) for x in settled_by_action}
    found: list[EarlierText] = []
    unsettled: list[EarlierText] = []
    unsettled_ids: set[UUID] = set()
    for mail in mails:  # a reply stands after the mail it answers
        sent = [
            (kind, body)
            for out, kind, body in replies
            if out.message_id == mail.id and out.status == SENT
        ]
        part = [EarlierText(_mail_text(mail))]
        part += [EarlierText(body[:MAX_EARLIER_CHARS], ours=True) for _, body in sent if body]
        found += part
        if str(mail.id) in acted or any(kind not in (None, CLARIFYING) for kind, _ in sent):
            unsettled, unsettled_ids = [], set()
        else:
            unsettled += part
            unsettled_ids.add(mail.id)
    # a mail that came after this one but was handled before it can have settled the request
    after = select(cast(Message.id, Text)).where(
        Message.ticket_id == ticket.id, Message.received_at > message.received_at
    )
    answered = {str(o.message_id) for o, k, _ in replies if k not in (None, CLARIFYING)}
    settled_later = not {str(x) for x in await session.scalars(after)}.isdisjoint(acted | answered)
    asked = False
    if replies and not settled_later:
        last, kind, _ = replies[-1]
        asked = last.status == SENT and kind == CLARIFYING and last.message_id in unsettled_ids
    return Conversation(
        tuple(found[-MAX_EARLIER_MESSAGES:]),
        open_request=tuple(unsettled[-MAX_EARLIER_MESSAGES:]) if asked else (),
    )


def _mails_with(ticket: Ticket, event: str) -> Select[tuple[str]]:
    """The ids (text) of the ticket's mails that have an event of this type."""
    message_id = TicketEvent.payload["message_id"].astext
    return select(message_id).where(
        TicketEvent.ticket_id == ticket.id, TicketEvent.type == event, message_id.is_not(None)
    )


def with_conversation(newest: str, conversation: Conversation) -> str:
    """The human content of a request: the conversation, then the newest mail (its blocks as they
    are); without a conversation exactly `newest`."""
    if not conversation.messages:
        return newest
    parts = ["Earlier messages of this conversation, oldest first:"]
    for item in conversation.messages:
        tag = SENT_REPLY_TAG if item.ours else UNTRUSTED_EMAIL_TAG
        parts.append("Our reply:" if item.ours else "From the customer:")
        parts.append(wrap_untrusted(item.text, tag))
    parts += ["The newest email, the one to handle:", newest]
    return "\n\n".join(parts)


def with_addendum(system: str, conversation: Conversation) -> str:
    """The system message, with the addendum only when there is a conversation."""
    return f"{system}\n\n{load_prompt(PROMPT).text}" if conversation.messages else system


__all__ = [
    "MAX_EARLIER_CHARS",
    "MAX_EARLIER_MESSAGES",
    "NO_CONVERSATION",
    "PROMPT",
    "Conversation",
    "EarlierText",
    "from_ticket_buyer",
    "load_conversation",
    "with_addendum",
    "with_conversation",
]
