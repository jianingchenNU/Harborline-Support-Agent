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

`question_open` (for `sop_extract` only, whose facts become claims, credit notes and order
changes): the last reply we sent is a clarifying question, and no mail since then has led to a
proposed action. The second half keeps "Any news?" from repeating a claim that still waits for
its approval: until then our question stays the last thing we sent.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.prompt_files import load_prompt
from agent.untrusted import UNTRUSTED_EMAIL_TAG, wrap_untrusted
from common.approvals.models import OutboundMessage, ReplyDraft
from common.tickets.models import Message, Ticket, TicketEvent

PROMPT = "conversation"
MAX_EARLIER_MESSAGES = 5
MAX_EARLIER_CHARS = 4_000
SENT_REPLY_TAG = "untrusted_sent_reply"
SENT = "sent"
CLARIFYING = "clarifying_question"
EVENT_ACTION_PROPOSED = "sop.action_proposed"
EVENT_SENT = "reply.sent"


@dataclass(frozen=True)
class EarlierText:
    text: str
    ours: bool = False  # a reply we sent


@dataclass(frozen=True)
class Conversation:
    messages: tuple[EarlierText, ...] = ()
    question_open: bool = False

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


async def load_conversation(
    session: AsyncSession, message: Message, ticket: Ticket
) -> Conversation:
    if not from_ticket_buyer(message, ticket):
        return NO_CONVERSATION
    mails = list(
        await session.scalars(
            select(Message)
            .where(
                Message.ticket_id == ticket.id,
                Message.id != message.id,
                Message.direction == "inbound",
                Message.sender_verified.is_(True),
                Message.buyer_id == ticket.buyer_id,
                Message.received_at <= message.received_at,
            )
            .order_by(Message.received_at.desc(), Message.id)
            .limit(MAX_EARLIER_MESSAGES)
        )
    )
    if not mails:
        return NO_CONVERSATION
    mails.reverse()
    # `claimed_at` is the wall clock, so the order holds while the run clock stands still
    rows = (
        await session.execute(
            select(OutboundMessage, ReplyDraft.kind, ReplyDraft.body_text)
            .outerjoin(ReplyDraft, ReplyDraft.id == OutboundMessage.draft_id)
            .where(OutboundMessage.ticket_id == ticket.id, OutboundMessage.message_id != message.id)
            .order_by(OutboundMessage.claimed_at.nulls_first(), OutboundMessage.id)
        )
    ).all()
    found: list[EarlierText] = []
    for mail in mails:  # a reply stands after the mail it answers
        found.append(EarlierText(_mail_text(mail)))
        found += [
            EarlierText(body[:MAX_EARLIER_CHARS], ours=True)
            for sent, _, body in rows
            if sent.message_id == mail.id and sent.status == SENT and body
        ]
    question_open, ids = False, {m.id for m in mails}
    if rows:
        last, kind, _ = rows[-1]
        # a question to somebody else, or one too far back, is no question to this mail
        asked = last.status == SENT and kind == CLARIFYING and last.message_id in ids
        question_open = asked and not await _acted_since(session, ticket, last, message)
    return Conversation(tuple(found[-MAX_EARLIER_MESSAGES:]), question_open=question_open)


async def _acted_since(
    session: AsyncSession, ticket: Ticket, question: OutboundMessage, message: Message
) -> bool:
    """An action was proposed on the ticket after our question went out, for another mail than
    `message` (a mail with two requests proposes for the first before it reads the second). Read
    from the order of the events, which no clock can change; a question without its event counts
    as answered."""
    asked = await session.scalar(
        select(TicketEvent.id)
        .where(
            TicketEvent.ticket_id == ticket.id,
            TicketEvent.type == EVENT_SENT,
            TicketEvent.payload["draft_id"].astext == str(question.draft_id),
        )
        .order_by(TicketEvent.id)
        .limit(1)
    )
    if asked is None:
        return True
    proposed = select(TicketEvent.id).where(
        TicketEvent.ticket_id == ticket.id,
        TicketEvent.type == EVENT_ACTION_PROPOSED,
        TicketEvent.id > asked,
        TicketEvent.payload["message_id"].astext != str(message.id),
    )
    return (await session.execute(proposed.limit(1))).first() is not None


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
