"""The job of "Check the sender again" (M8.9; rest-api.md): the person who has a ticket asks for a
new check of a mail whose sender was not verified, after the contact was added in the ERP.

It is the whole check of `identify_sender` on the stored mail, so a mail that failed the mail
server's sender check cannot pass. Only a sender who is verified now, on a ticket without a buyer
or of the same buyer, changes the message (and gives the ticket its buyer). It is no run of the
agent: no lease, no model, no change of status. The answer goes back through Valkey."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import GraphDeps
from agent.nodes.identify_sender import CROSS_BUYER_REASON, check_stored_sender
from common.tickets.events import append_event
from common.tickets.models import Message, Ticket
from common.tickets.status import TicketStatus

EVENT = "sender.checked_again"
ANSWER_TTL_S = 60


async def check_again(deps: GraphDeps, message_id: UUID, user_id: UUID) -> list[str] | None:
    """Why the sender is not verified for this ticket ([]: verified now); None: not checked."""
    async with deps.session_factory() as session:
        message = await session.get(Message, message_id)
        raw_sha256 = None if message is None or not _open(message) else message.raw_sha256
        await session.rollback()
    if raw_sha256 is None:
        return None
    identity = (await check_stored_sender(deps, raw_sha256, sleep=deps.sleep)).identity
    async with deps.session_factory() as session, session.begin():
        return await _record(session, message_id, user_id, identity.model_dump(mode="json"))


def _open(message: Message) -> bool:
    """A mail from outside whose run has ended without a verified sender."""
    return (
        message.direction == "inbound"
        and message.processed_at is not None
        and message.sender_verified is not True
    )


async def _record(
    session: AsyncSession, message_id: UUID, user_id: UUID, identity: dict[str, Any]
) -> list[str] | None:
    found = await session.get_one(Message, message_id)
    ticket = await session.get_one(Ticket, found.ticket_id, with_for_update=True)
    message = await session.get_one(Message, message_id, populate_existing=True)
    moved = message.ticket_id != ticket.id
    if moved or not _open(message) or ticket.status == TicketStatus.CLOSED.value:
        return None
    contact_id, buyer_id = identity.pop("contact_id"), identity.pop("buyer_id")
    reasons: list[str] = list(identity["reasons"])
    if identity["verified"] and ticket.buyer_id not in (None, buyer_id):
        reasons = [CROSS_BUYER_REASON]
    elif identity["verified"]:
        message.sender_verified = True
        message.contact_id, message.buyer_id = contact_id, buyer_id
        message.auth_results = identity
        if ticket.buyer_id is None:
            ticket.buyer_id, ticket.contact_id = buyer_id, contact_id
    await append_event(
        session,
        ticket_id=ticket.id,
        type=EVENT,
        actor=f"user:{user_id}",
        payload={"message_id": str(message_id), "verified": not reasons, "reasons": reasons},
    )
    return reasons


async def answer(store: Any, key: str, reasons: list[str] | None) -> None:
    """For `api.inbound.ArqEnqueuer.check_sender`, which waits for it."""
    await store.rpush(key, json.dumps(reasons))
    await store.expire(key, ANSWER_TTL_S)


__all__ = ["EVENT", "answer", "check_again"]
