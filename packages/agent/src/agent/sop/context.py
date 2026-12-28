"""What the SOP subgraph's models see (constitution IV; changelog v1.1.15 "Identity and
context").

The email: the message processed in THIS run only (subject, English working text, image
descriptions: the classifier's input, `build_input`) inside one `<untrusted_email>` block, and
(M6.2a) the extracted text of each accepted attachment in an `<untrusted_attachment>` block of
its own after it, exactly as the classifier gets them (`agent.classify.human_content`); no
header. M10: before it the conversation (`agent.conversation`: verified contacts of the
ticket's buyer and our replies only, so a message not from the ticket's buyer never reaches the
context of another message's run); `sop_extract` gets it only while our question is
open. It is read in a short transaction that is closed before any model call.

M5 owner note (ruling 2026-12-17, changelog v1.1.15): "Messages not from the ticket's buyer are
kept out of model context": "the SOP context builder takes only messages whose sender is a
verified contact of `tickets.buyer_id`". So the text of THIS message too is given to the SOP's
models only when the message is `sender_verified` and its buyer is the ticket's buyer (read
from the rows, not from the run state). Otherwise `buyer_email` is None: `sop_gather` gets the
fixed `WITHHELD` note instead and `sop_extract` calls no model. The classifier is the one model
that reads an outsider's message (its stored classification is the human's view; nothing of it
is applied to the ticket).

Tool results: inside one `<untrusted_tool_result>` block each (fields such as an order
reference or a customer note can be influenced by a buyer); look-alike email blocks in them
are neutralised too.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from sqlalchemy import select

from agent.classify import human_content
from agent.conversation import (
    NO_CONVERSATION,
    Conversation,
    from_ticket_buyer,
    load_conversation,
)
from agent.deps import RunContext
from agent.nodes.classify import MessageInput, message_input
from agent.sop.state import SopState
from agent.untrusted import UNTRUSTED_EMAIL_TAG, neutralise, wrap_untrusted
from common.errors import NotFound
from common.tickets.models import Message, Ticket

TOOL_RESULT_TAG = "untrusted_tool_result"


WITHHELD = (
    "The message of this run is not from a verified contact of the ticket's buyer: its text is "
    "withheld from you. Do not look up any account data for it."
)


async def buyer_email(ctx: RunContext, state: SopState) -> str | None:
    """THIS message as one `<untrusted_email>` block (and one `<untrusted_attachment>` block per
    attachment text), or None when it is not from a verified contact of the ticket's buyer (then
    no model of the SOP may read it)."""
    async with ctx.session() as session:  # closed before the caller's model call
        message = await session.get(Message, UUID(state["message_id"]))
        if message is None:
            raise NotFound("message of the run does not exist")
        ticket = await session.get(Ticket, UUID(state["ticket_id"]))
        if ticket is None:
            raise NotFound("ticket of the run does not exist")
        found: MessageInput | None = (
            await message_input(session, message) if from_ticket_buyer(message, ticket) else None
        )
        await session.rollback()
    return None if found is None else human_content(found[0], found.attachments)


async def conversation_of(ctx: RunContext, state: SopState) -> Conversation:
    """The conversation before THIS message (`agent.conversation`, M10); empty when the message
    is not from a verified contact of the ticket's buyer."""
    async with ctx.session() as session:  # closed before the caller's model call
        message = await session.get(Message, UUID(state["message_id"]))
        ticket = await session.get(Ticket, UUID(state["ticket_id"]))
        if message is None or ticket is None:
            return NO_CONVERSATION
        found = await load_conversation(session, message, ticket)
        await session.rollback()
    return found


async def buyer_thread_text(ctx: RunContext, state: SopState) -> str | None:
    """M6.5b (owner ruling 4): the text in which the buyer may have named an order: THIS
    message (subject and body) and the earlier inbound messages of the ticket from verified
    contacts of the ticket's buyer. None when this message is not from a verified contact of the
    ticket's buyer (then nothing is read for the rule). Never shown to a model."""
    async with ctx.session() as session:  # one short read
        message = await session.get(Message, UUID(state["message_id"]))
        if message is None:
            raise NotFound("message of the run does not exist")
        ticket = await session.get(Ticket, UUID(state["ticket_id"]))
        if ticket is None:
            raise NotFound("ticket of the run does not exist")
        if not from_ticket_buyer(message, ticket) or ticket.buyer_id is None:
            await session.rollback()
            return None
        earlier = (
            (
                await session.execute(
                    select(Message)
                    .where(
                        Message.ticket_id == ticket.id,
                        Message.id != message.id,
                        Message.direction == "inbound",
                        Message.sender_verified.is_(True),
                        Message.buyer_id == ticket.buyer_id,
                        Message.received_at <= message.received_at,
                    )
                    # M6 gate 3: in the order received (id breaks a tie), never the plan's
                    .order_by(Message.received_at, Message.id)
                )
            )
            .scalars()
            .all()
        )
        parts = [
            f"{m.subject or ''}\n{m.body_text or ''}\n{m.body_en or ''}"
            for m in [message, *earlier]
        ]
        await session.rollback()
    return "\n".join(parts)


async def email_block(ctx: RunContext, state: SopState) -> str:
    """What a gather turn is given as the email: the buyer's message, or `WITHHELD`."""
    email = await buyer_email(ctx, state)
    return WITHHELD if email is None else email


def tool_result_block(content: Any) -> str:
    text = json.dumps(content, sort_keys=True, ensure_ascii=False, default=str)
    return wrap_untrusted(neutralise(text, UNTRUSTED_EMAIL_TAG), TOOL_RESULT_TAG)


__all__ = [
    "TOOL_RESULT_TAG",
    "WITHHELD",
    "buyer_email",
    "conversation_of",
    "email_block",
    "from_ticket_buyer",
    "tool_result_block",
]
