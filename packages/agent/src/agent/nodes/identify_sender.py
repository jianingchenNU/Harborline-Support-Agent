"""Node `identify_sender` (FR-ID-01..03, owner item A): who sent THIS message.

Runs for every inbound message that is not automatic mail. Deterministic: one contact lookup
(commerce-mcp `find_contact_by_email`) and `guards.sender.verify_sender` on the message's own
`From` and `Authentication-Results` headers; no model call. Nothing is inherited from the thread:
a reply on a verified ticket is verified again on its own headers.

Writes on the MESSAGE row: `sender_verified`, `contact_id`, `buyer_id`, `auth_results`.
The ticket:
- verified, ticket without a buyer → the ticket gets this buyer and contact (set once);
- verified, same buyer → unchanged;
- verified, ANOTHER buyer → ticket flag `cross_account_reference` (once), the run goes to
  human_review with reason `cross_buyer_sender`; the ticket's buyer is never written;
- not verified → ticket untouched, per-run flag `unverified_sender`, the run continues;
- contact lookup unavailable → not verified, human_review with reason `erp_unavailable`.

The headers are read from the stored raw MIME, not from `messages.headers`: that JSONB object
keeps neither the order of headers whose names differ only in case nor their raw form, and
"topmost" must mean topmost. Addresses are not logged.
"""

from __future__ import annotations

from email import policy
from email.parser import BytesHeaderParser
from typing import Any

from langchain_core.runnables import RunnableConfig

from agent.deps import load_message, load_ticket, run_context
from agent.state import TicketState
from common.errors import Unavailable, ValidationError
from common.logging import get_logger
from common.storage import raw_mime_key
from common.tickets.events import append_event
from guards.sender import ContactInfo, sender_address, verify_sender

NAME = "identify_sender"
ACTOR = "system"  # deterministic code
EVENT = "sender.identified"
CROSS_ACCOUNT_FLAG = "cross_account_reference"  # on the ticket
UNVERIFIED_FLAG = "unverified_sender"  # on the run only
CROSS_BUYER_SENDER = "cross_buyer_sender"
ERP_UNAVAILABLE = "erp_unavailable"

_log = get_logger(__name__)


def raw_header_values(raw: bytes, name: str) -> list[str]:
    """All raw values of header `name`, topmost first, exactly as received (still folded)."""
    headers = BytesHeaderParser(policy=policy.compat32).parsebytes(raw, headersonly=True)
    return [str(value) for value in headers.get_all(name, [])]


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
    if not identity.verified:
        flags.append(UNVERIFIED_FLAG)
        if lookup_failed:
            review_reason = ERP_UNAVAILABLE
    elif ticket.buyer_id is None:
        ticket.buyer_id = identity.buyer_id
        ticket.contact_id = identity.contact_id
    elif ticket.buyer_id != identity.buyer_id:
        # A verified contact of another buyer: the ticket's buyer is not touched.
        if CROSS_ACCOUNT_FLAG not in ticket.flags:
            ticket.flags = [*ticket.flags, CROSS_ACCOUNT_FLAG]
        review_reason = CROSS_BUYER_SENDER

    await append_event(
        session,
        ticket_id=ticket.id,
        type=EVENT,
        actor=ACTOR,
        payload={"message_id": str(message.id), **record},
    )
    _log.info(
        "sender_identified",
        ticket_id=str(ticket.id),
        message_id=str(message.id),
        verified=identity.verified,
        reasons=list(identity.reasons),
        review_reason=review_reason,
    )
    update: dict[str, Any] = {"path": [NAME], "sender": sender, "flags": flags}
    if review_reason is not None:
        update["review_reason"] = review_reason
    return update


__all__ = [
    "CROSS_ACCOUNT_FLAG",
    "CROSS_BUYER_SENDER",
    "ERP_UNAVAILABLE",
    "EVENT",
    "NAME",
    "UNVERIFIED_FLAG",
    "identify_sender",
    "raw_header_values",
]
