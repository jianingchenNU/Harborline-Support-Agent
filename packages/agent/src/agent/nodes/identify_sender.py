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
- contact lookup unavailable → retried with backoff (`agent.contacts.find_with_retry`: 4
  attempts, waits of 1, 2 and 4 s through `GraphDeps.sleep`); when it still fails: not
  verified, review reason `erp_unavailable`, ticket flag `lookup_unavailable` (once) and one
  event `ticket.lookup_unavailable` {message_id} per message (actor `system`). Owner ruling
  2026-12-17 at the M3 merge (tasks.md M5.2): "if it still fails the message is flagged
  `lookup_unavailable`, not `unverified_reply`": such a message never gets the flag or the
  event `unverified_reply`, although it is frozen like any message not known to be from the
  ticket's buyer.

Who may change the ticket (owner ruling 2, 2026-12-17): only a message whose sender is verified
as a contact of the ticket's buyer, i.e. this message is `sender_verified` and its buyer equals
`tickets.buyer_id` after the set-once rule above ran. Any other message that THREADS onto an
existing ticket sets `may_change_ticket` to false for the run (no status, priority, due time or
intent change by any later node, `updated_at` untouched), puts the flag `unverified_reply` on
the ticket (once) and writes one `ticket.unverified_reply` event {message_id, reasons} (the
verification reasons; `["cross_buyer"]` for a verified contact of another buyer). The message
that created the ticket is exempt, verified or not, but only while the ticket has no buyer: once
a verified message that was processed first has given the ticket a buyer, a creating message
that is not from a verified contact of that buyer is treated like any other outsider's (frozen,
flag and event). The exemption never opens the `human_review → triaged` exit: `update_ticket`
takes it only for a message from a verified contact of the ticket's buyer.

Sanctions screen (M5.5, m5b-plan §6.2, D-SANCTIONS): the subject and the quote-stripped body of
THIS message are screened by name (`policy.sanctions.screen_text`), whoever sent it; the result
`sanctions_screen` {hit, matched, list_version} is part of the recorded effect. A hit routes to
`escalate` (graph), which writes its consequences. No model takes part.

Look-alike sender domain (M6.2a, m6-plan; owner clarification 1): when the contact lookup
found no contact for the address, the sender's domain is compared with the known contact domains
of every buyer (`ContactLookup.known_domains()`, the optional `agent.contacts.KnownDomains`
port, asked once with no transaction open) and our own (`GraphDeps.own_domains`) by
`guards.lookalike.check_lookalike`. A flagged domain makes the sender unverified (reason
`lookalike_domain` added to the identity), puts the per-run flag and the ticket flag
`lookalike_domain` (once) and one event `ticket.lookalike_domain` {message_id, rule, against}
(actor `system`). A lookup without the port, or whose answer fails, gives no flag: the run goes
on (logged).

The HUMAN latch (M6.3, features/09 "Buyer asks for a human"): a message of a verified contact of
the ticket's buyer whose quote-stripped body is the word HUMAN (`agent.human_request`) gets
review reason `human_requested` (the run goes to `human_review`: not classified, not drafted, not
answered); the first time, the ticket gets the flag `human_requested` (not agent-actionable from
then on, so later messages get no automatic reply), one notification (recipient
`pool:specialist`, kind `human_requested`) and one event `ticket.human_requested`
{pool: "specialist"} (actor `system`), in this node's effect. `assignee_id` stays NULL: the
worker may not write it; the notification to the pool and the review reason are the assignment.

A resolved ticket is reopened here, not at the webhook: `resolved → reopened` only for a message
from a verified contact of the ticket's buyer (the 14-day window was checked at the webhook).

The headers are read from the stored raw MIME, not from `messages.headers`: that JSONB object
keeps neither the order of headers whose names differ only in case nor their raw form, and
"topmost" must mean topmost. Addresses are not logged.

Durable run (M5.1b): the contact lookup (a commerce-mcp tool call) runs with no transaction
open and BEFORE the ticket row is locked; the writes and the ticket lock happen afterwards in
one fenced effect transaction (`_record`, a separate function, so no function both locks a row
and calls a tool). The retries and their waits also run before any transaction is opened ("no
row lock or open transaction across a model/tool/lookup call or a retry sleep"). A replayed
node returns its recorded effect without a second lookup. The lease is renewed after each
retry wait, before the next lookup (gate fix 1, F4).
"""

from __future__ import annotations

from dataclasses import dataclass
from email import policy
from email.parser import BytesHeaderParser
from typing import Any

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.contacts import KnownDomains, Sleep, find_with_retry
from agent.deps import (
    GraphDeps,
    RunContext,
    keep_lease,
    load_message,
    load_ticket,
    message_created_ticket,
    record_effect,
    run_context,
)
from agent.human_request import is_human_request
from agent.normalize.text import strip_quotes_and_signature
from agent.state import TicketState
from common.approvals.models import Notification
from common.errors import Unavailable, ValidationError
from common.logging import get_logger
from common.storage import raw_mime_key
from common.tickets.actionable import agent_actionable
from common.tickets.events import append_event
from common.tickets.service import set_status
from common.tickets.status import TicketStatus
from guards.lookalike import check_lookalike
from guards.sender import ContactInfo, SenderIdentity, sender_address, verify_sender
from policy.sanctions import screen_text

NAME = "identify_sender"
ACTOR = "system"  # deterministic code
EVENT = "sender.identified"
EVENT_CROSS_ACCOUNT = "ticket.cross_account_reference"
EVENT_UNVERIFIED_REPLY = "ticket.unverified_reply"
EVENT_LOOKUP_UNAVAILABLE = "ticket.lookup_unavailable"
EVENT_LOOKALIKE = "ticket.lookalike_domain"
LOOKALIKE_FLAG = "lookalike_domain"  # on the run, on the ticket and among the identity reasons
CROSS_ACCOUNT_FLAG = "cross_account_reference"  # on the ticket
UNVERIFIED_REPLY_FLAG = "unverified_reply"  # on the ticket
LOOKUP_UNAVAILABLE_FLAG = "lookup_unavailable"  # on the ticket (M5.2)
CROSS_BUYER_REASON = "cross_buyer"  # in `ticket.unverified_reply`.reasons
UNVERIFIED_FLAG = "unverified_sender"  # on the run only
CROSS_BUYER_SENDER = "cross_buyer_sender"
ERP_UNAVAILABLE = "erp_unavailable"
# M6.3: the HUMAN latch (review reason, ticket flag, notification kind)
HUMAN_REQUESTED = "human_requested"
EVENT_HUMAN_REQUESTED = "ticket.human_requested"
SPECIALIST_POOL = "specialist"

_log = get_logger(__name__)


def raw_header_values(raw: bytes, name: str) -> list[str]:
    """All raw values of header `name`, topmost first, exactly as received (still folded)."""
    headers = BytesHeaderParser(policy=policy.compat32).parsebytes(raw, headersonly=True)
    return [str(value) for value in headers.get_all(name, [])]


async def identify_sender(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    async with ctx.session() as session:  # a short read, closed before the lookup
        message = await load_message(session, state)
        raw_sha256 = message.raw_sha256
        screen = sanctions_screen(message.subject, message.body_text)
        human = is_human_request(strip_quotes_and_signature(message.body_text or ""))
    if raw_sha256 is None:
        raise ValidationError(
            "message has no stored raw MIME", details={"message_id": state["message_id"]}
        )

    async def sleep(seconds: float) -> None:
        # gate fix 1 (F4): the lease is renewed after each wait, before the next lookup
        await ctx.deps.sleep(seconds)
        await keep_lease(ctx)

    checked = await check_stored_sender(ctx.deps, raw_sha256, sleep=sleep)
    return await _record(
        ctx,
        state,
        checked.identity,
        lookup_failed=checked.lookup_failed,
        screen=screen,
        lookalike=checked.lookalike,
        human=human,
    )


@dataclass(frozen=True)
class CheckedSender:
    identity: SenderIdentity
    lookup_failed: bool
    lookalike: dict[str, Any] | None


async def check_stored_sender(deps: GraphDeps, raw_sha256: str, *, sleep: Sleep) -> CheckedSender:
    """The whole check of one stored mail, for a run and for "Check the sender again" (M8.9);
    writes nothing."""
    raw = await deps.object_store.get(raw_mime_key(raw_sha256))
    from_values = raw_header_values(raw, "From")
    auth_values = raw_header_values(raw, "Authentication-Results")
    del raw

    contact: ContactInfo | None = None
    lookup_failed = False
    address = sender_address(from_values)
    if address is not None:
        try:
            contact = await find_with_retry(deps.contacts, address, sleep=sleep)
        except Unavailable:
            lookup_failed = True
    identity = verify_sender(
        from_values=from_values,
        auth_results_values=auth_values,
        authserv_id=deps.authserv_id,
        contact=contact,
        contact_lookup_failed=lookup_failed,
    )
    lookalike: dict[str, Any] | None = None
    if address is not None and contact is None and not lookup_failed:
        lookalike = await lookalike_of(deps, address)
    if lookalike is not None:
        identity = identity.model_copy(
            update={
                "verified": False,
                "contact_id": None,
                "buyer_id": None,
                "reasons": (*identity.reasons, LOOKALIKE_FLAG),
            }
        )
    return CheckedSender(identity, lookup_failed, lookalike)


async def lookalike_of(deps: GraphDeps, address: str) -> dict[str, Any] | None:
    """{rule, against} when the address's domain looks like a known contact domain or ours, else
    None (also when the known domains cannot be read: logged, no flag)."""
    lookup = deps.contacts
    if not isinstance(lookup, KnownDomains):
        return None
    try:
        known = await lookup.known_domains()
    except Exception as err:  # an outage of the list never stops the run
        _log.warning("known_domains_unavailable", error=type(err).__name__)
        return None
    found = check_lookalike(
        address.rpartition("@")[2], known_domains=known, own_domains=deps.own_domains
    )
    if not found.flagged:
        return None
    return {"rule": found.rule, "against": found.against}


def working_text(subject: str | None, body_text: str | None) -> str:
    """The text the sanctions screen reads (m5b-plan §6.2): the subject and the body of THIS
    message after quote and signature stripping. The translation is not used (model output)."""
    return "\n".join([subject or "", strip_quotes_and_signature(body_text or "")])


def sanctions_screen(subject: str | None, body_text: str | None) -> dict[str, Any]:
    """`policy.sanctions.screen_text` of the working text as a plain record."""
    result = screen_text(working_text(subject, body_text))
    return {
        "hit": result.hit,
        "matched": list(result.matched),
        "list_version": result.list_version,
    }


async def _record(
    ctx: RunContext,
    state: TicketState,
    identity: SenderIdentity,
    *,
    lookup_failed: bool,
    screen: dict[str, Any],
    lookalike: dict[str, Any] | None = None,
    human: bool = False,
) -> dict[str, Any]:
    """Write the identity and its consequences in the node's fenced effect transaction; the
    sanctions screen's result is part of the recorded effect (a replay returns the same one)."""

    async def write(session: AsyncSession) -> dict[str, Any]:
        update = await _apply(session, state, identity, lookup_failed=lookup_failed)
        update["sanctions_screen"] = screen
        # M6.1: whether the ticket was agent-actionable when the run started (read under the
        # lock `_apply` took); an escalated or taken-over ticket never enters the drafter
        ticket = await load_ticket(session, state)
        update["ticket_actionable"] = agent_actionable(
            ticket.status, ticket.assignee_id, ticket.flags or []
        )
        if lookalike is not None:
            await _flag_lookalike(session, state, lookalike)
            update["flags"] = [*update.get("flags", []), LOOKALIKE_FLAG]
        if human and update.get("from_ticket_buyer") is True and not update.get("review_reason"):
            await _latch_human(session, state)
            update["review_reason"] = HUMAN_REQUESTED
        update.pop("from_ticket_buyer", None)
        return update

    return await record_effect(ctx, NAME, write)


async def _latch_human(session: AsyncSession, state: TicketState) -> None:
    """M6.3: the HUMAN latch's flag, notification and event, once per ticket (the ticket is
    locked by `_apply` in the same transaction)."""
    ticket = await load_ticket(session, state)
    if HUMAN_REQUESTED in ticket.flags:
        return
    ticket.flags = [*ticket.flags, HUMAN_REQUESTED]
    session.add(
        Notification(recipient=f"pool:{SPECIALIST_POOL}", kind=HUMAN_REQUESTED, ticket_id=ticket.id)
    )
    await append_event(
        session,
        ticket_id=ticket.id,
        type=EVENT_HUMAN_REQUESTED,
        actor=ACTOR,
        payload={"pool": SPECIALIST_POOL},
    )


async def _flag_lookalike(
    session: AsyncSession, state: TicketState, lookalike: dict[str, Any]
) -> None:
    """The ticket flag `lookalike_domain` (once) and its event; the ticket is locked by
    `_apply` in the same transaction."""
    ticket = await load_ticket(session, state)
    if LOOKALIKE_FLAG not in ticket.flags:
        ticket.flags = [*ticket.flags, LOOKALIKE_FLAG]
    await append_event(
        session,
        ticket_id=ticket.id,
        type=EVENT_LOOKALIKE,
        actor=ACTOR,
        payload={"message_id": state["message_id"], **lookalike},
    )


async def _apply(
    session: AsyncSession, state: TicketState, identity: SenderIdentity, *, lookup_failed: bool
) -> dict[str, Any]:
    message = await load_message(session, state)
    sender = identity.model_dump(mode="json")
    record = {k: v for k, v in sender.items() if k not in ("contact_id", "buyer_id")}
    message.sender_verified = identity.verified
    message.contact_id = identity.contact_id
    message.buyer_id = identity.buyer_id
    message.auth_results = record

    # Lock the ticket: two messages of one thread must not both be "the first verified one".
    # The lookup is done; nothing is called while the lock is held.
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
    # The creating message's exemption lasts only while the ticket has no buyer: once a verified
    # message has given it one, a late creating message that is not from that buyer is an
    # outsider's like any other (gate round 3).
    may_change_ticket = from_ticket_buyer or (
        ticket.buyer_id is None and await message_created_ticket(session, ticket, message)
    )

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
    if lookup_failed:
        # M5.2: the outage is what a human must see, not an "unverified reply" (owner ruling
        # 2026-12-17 at the M3 merge).
        if LOOKUP_UNAVAILABLE_FLAG not in ticket.flags:
            ticket.flags = [*ticket.flags, LOOKUP_UNAVAILABLE_FLAG]
        await append_event(
            session,
            ticket_id=ticket.id,
            type=EVENT_LOOKUP_UNAVAILABLE,
            actor=ACTOR,
            payload={"message_id": str(message.id)},
        )
    elif not may_change_ticket:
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
        # M6.3: read by `_record` for the HUMAN latch; never part of the state update
        "from_ticket_buyer": from_ticket_buyer,
    }
    if review_reason is not None:
        update["review_reason"] = review_reason
    return update


__all__ = [
    "CROSS_ACCOUNT_FLAG",
    "CROSS_BUYER_REASON",
    "CROSS_BUYER_SENDER",
    "ERP_UNAVAILABLE",
    "EVENT",
    "EVENT_CROSS_ACCOUNT",
    "EVENT_HUMAN_REQUESTED",
    "EVENT_LOOKALIKE",
    "EVENT_LOOKUP_UNAVAILABLE",
    "EVENT_UNVERIFIED_REPLY",
    "HUMAN_REQUESTED",
    "LOOKALIKE_FLAG",
    "LOOKUP_UNAVAILABLE_FLAG",
    "NAME",
    "UNVERIFIED_FLAG",
    "UNVERIFIED_REPLY_FLAG",
    "CheckedSender",
    "check_stored_sender",
    "identify_sender",
    "raw_header_values",
    "sanctions_screen",
    "working_text",
]
