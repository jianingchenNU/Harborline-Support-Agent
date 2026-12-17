"""Node `identify_sender` (FR-ID-01..03, owner item A): who sent THIS message.

Runs for every inbound message that is not automatic mail. Deterministic: one contact lookup
(commerce-mcp `find_contact_by_email`) and `guards.sender.verify_sender` on the message's own
`From` and `Authentication-Results` headers; no model call. Nothing is inherited from the thread:
a reply on a verified ticket is verified again on its own headers.

Writes on the MESSAGE row: `sender_verified`, `contact_id`, `buyer_id`, `auth_results`.
The ticket:
- verified, ticket without a buyer → the ticket gets this buyer and contact (set once);
- verified, same buyer → unchanged;
- verified, ANOTHER buyer → ticket flag `cross_account_reference` (once), one event
  `ticket.cross_account_reference` {message_id, reason: cross_buyer_sender} per message, the run
  goes to node human_review with review reason `cross_buyer_sender` and is not classified; the
  ticket's buyer is never written and its status stays (owner ruling 3, 2026-12-17);
- not verified → per-run flag `unverified_sender`, the run continues;
- contact lookup unavailable → not verified, review reason `erp_unavailable`.

Who may change the ticket (owner ruling 2, 2026-12-17): only a message whose sender is verified
as a contact of the ticket's buyer, i.e. this message is `sender_verified` and its buyer equals
`tickets.buyer_id` after the set-once rule above ran. Any other message that THREADS onto an
existing ticket sets `may_change_ticket` to false for the run (no status, priority, due time or
intent change by any later node, `updated_at` untouched), puts the flag `unverified_reply` on
the ticket (once) and writes one `ticket.unverified_reply` event {message_id, reasons} (the
verification reasons; `["cross_buyer"]` for a verified contact of another buyer). The message
that created the ticket is not covered: it is triaged as before, verified or not.

A resolved ticket is reopened here, not at the webhook: `resolved → reopened` only for a message
from a verified contact of the ticket's buyer (the 14-day window was checked at the webhook).

The headers are read from the stored raw MIME, not from `messages.headers`: that JSONB object
keeps neither the order of headers whose names differ only in case nor their raw form, and
"topmost" must mean topmost. Addresses are not logged.
"""

from __future__ import annotations

from email import policy
from email.parser import BytesHeaderParser
from typing import Any

from langchain_core.runnables import RunnableConfig
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import load_message, load_ticket, run_context
from agent.state import TicketState
from common.errors import Unavailable, ValidationError
from common.logging import get_logger
from common.storage import raw_mime_key
from common.tickets.events import append_event
from common.tickets.models import Message, Ticket, TicketEvent
from common.tickets.service import set_status
from common.tickets.status import TicketStatus
from guards.sender import ContactInfo, sender_address, verify_sender

NAME = "identify_sender"
ACTOR = "system"  # deterministic code
EVENT = "sender.identified"
EVENT_CROSS_ACCOUNT = "ticket.cross_account_reference"
EVENT_UNVERIFIED_REPLY = "ticket.unverified_reply"
CROSS_ACCOUNT_FLAG = "cross_account_reference"  # on the ticket
UNVERIFIED_REPLY_FLAG = "unverified_reply"  # on the ticket
CROSS_BUYER_REASON = "cross_buyer"  # in `ticket.unverified_reply`.reasons
UNVERIFIED_FLAG = "unverified_sender"  # on the run only
CROSS_BUYER_SENDER = "cross_buyer_sender"
ERP_UNAVAILABLE = "erp_unavailable"

_log = get_logger(__name__)


def raw_header_values(raw: bytes, name: str) -> list[str]:
    """All raw values of header `name`, topmost first, exactly as received (still folded)."""
    headers = BytesHeaderParser(policy=policy.compat32).parsebytes(raw, headersonly=True)
    return [str(value) for value in headers.get_all(name, [])]


async def _created_ticket(session: AsyncSession, ticket: Ticket, message: Message) -> bool:
    """True when `message` is the one whose arrival created `ticket`: the webhook wrote
    `ticket.created` and, in the same transaction, this message's `message.received` as the
    ticket's first. Read from the append-only trail, so a later message that is processed
    first is still a reply."""
    stmt = (
        select(TicketEvent.type, TicketEvent.payload)
        .where(
            TicketEvent.ticket_id == ticket.id,
            TicketEvent.type.in_(("ticket.created", "message.received")),
        )
        .order_by(TicketEvent.id)
        .limit(2)
    )
    rows = (await session.execute(stmt)).all()
    if len(rows) < 2 or rows[0][0] != "ticket.created" or rows[1][0] != "message.received":
        return False
    return rows[1][1].get("message_id") == str(message.id)


async def identify_sender(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    session = ctx.session
    message = await load_message(session, state)
    if message.raw_sha256 is None:
        raise ValidationError(
            "message has no stored raw MIME", details={"message_id": state["message_id"]}
        )
    raw = await ctx.deps.object_store.get(raw_mime_key(message.raw_sha256))
    from_values = raw_header_values(raw, "From")
    auth_values = raw_header_values(raw, "Authentication-Results")
    del raw

    contact: ContactInfo | None = None
    lookup_failed = False
    address = sender_address(from_values)
    if address is not None:
        try:
            contact = await ctx.deps.contacts.find_by_email(address)
        except Unavailable:
            lookup_failed = True
    identity = verify_sender(
        from_values=from_values,
        auth_results_values=auth_values,
        authserv_id=ctx.deps.authserv_id,
        contact=contact,
        contact_lookup_failed=lookup_failed,
    )

    sender = identity.model_dump(mode="json")
    record = {k: v for k, v in sender.items() if k not in ("contact_id", "buyer_id")}
    message.sender_verified = identity.verified
    message.contact_id = identity.contact_id
    message.buyer_id = identity.buyer_id
    message.auth_results = record

    # Lock the ticket: two messages of one thread must not both be "the first verified one".
    ticket = await load_ticket(session, state)
    await session.flush()
    await session.refresh(ticket, with_for_update=True)

    flags: list[str] = []
    review_reason: str | None = None
    cross_buyer = False
    if not identity.verified:
        flags.append(UNVERIFIED_FLAG)
        if lookup_failed:
            review_reason = ERP_UNAVAILABLE
    elif ticket.buyer_id is None:
        ticket.buyer_id = identity.buyer_id
        ticket.contact_id = identity.contact_id
    elif ticket.buyer_id != identity.buyer_id:
        # A verified contact of another buyer: the ticket's buyer is not touched.
        cross_buyer = True
        if CROSS_ACCOUNT_FLAG not in ticket.flags:
            ticket.flags = [*ticket.flags, CROSS_ACCOUNT_FLAG]
        review_reason = CROSS_BUYER_SENDER
    from_ticket_buyer = identity.verified and not cross_buyer
    may_change_ticket = from_ticket_buyer or await _created_ticket(session, ticket, message)

    await append_event(
        session,
        ticket_id=ticket.id,
        type=EVENT,
        actor=ACTOR,
        payload={"message_id": str(message.id), **record},
    )
    if cross_buyer:
        await append_event(
            session,
            ticket_id=ticket.id,
            type=EVENT_CROSS_ACCOUNT,
            actor=ACTOR,
            payload={"message_id": str(message.id), "reason": CROSS_BUYER_SENDER},
        )
    if not may_change_ticket:
        # Owner ruling 2 (2026-12-17): appended and classified, but the ticket's state is frozen
        # for this run; the flag and the event make the message visible to a human.
        if UNVERIFIED_REPLY_FLAG not in ticket.flags:
            ticket.flags = [*ticket.flags, UNVERIFIED_REPLY_FLAG]
        reasons = [CROSS_BUYER_REASON] if cross_buyer else list(identity.reasons)
        await append_event(
            session,
            ticket_id=ticket.id,
            type=EVENT_UNVERIFIED_REPLY,
            actor=ACTOR,
            payload={"message_id": str(message.id), "reasons": reasons},
        )
    elif from_ticket_buyer and ticket.status == TicketStatus.RESOLVED.value:
        # The webhook appended the reply inside the 14-day window; only now is it known that
        # the ticket's buyer wrote it.
        await set_status(session, ticket, TicketStatus.REOPENED, actor=ACTOR)
    _log.info(
        "sender_identified",
        ticket_id=str(ticket.id),
        message_id=str(message.id),
        verified=identity.verified,
        reasons=list(identity.reasons),
        review_reason=review_reason,
        may_change_ticket=may_change_ticket,
    )
    update: dict[str, Any] = {
        "path": [NAME],
        "sender": sender,
        "flags": flags,
        "may_change_ticket": may_change_ticket,
    }
    if review_reason is not None:
        update["review_reason"] = review_reason
    return update


__all__ = [
    "CROSS_ACCOUNT_FLAG",
    "CROSS_BUYER_SENDER",
    "ERP_UNAVAILABLE",
    "EVENT",
    "EVENT_CROSS_ACCOUNT",
    "EVENT_UNVERIFIED_REPLY",
    "NAME",
    "UNVERIFIED_FLAG",
    "UNVERIFIED_REPLY_FLAG",
    "identify_sender",
    "raw_header_values",
]
