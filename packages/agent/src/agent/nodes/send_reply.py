"""Node `send_reply` (graph 1.3, M6.3): the only way a reply leaves (from `send_gate`).

Claim before send (owner rule): an `app.outbound_messages` row of kind `reply` (the draft, the
buyer message answered, the verified address, `template_version` `draft:<version>`, status
`sending`, `claimed_at` = the run clock) is COMMITTED in its own fenced transaction before
`OutboundMail.send` is called; the partial unique index `uq_outbound_messages_reply_draft`
(migration 0010) lets a draft be claimed once. The mail goes to the verified contact's address
(never the message's Reply-To) with the draft's subject and body, In-Reply-To = the buyer
message's Message-ID and References = its References + its Message-ID.

The decision is taken again at the claim (M6 gate round 1, finding 4): inside the claim
transaction and before the row is added, the run locks the ticket (`with_for_update`), then the
recipient (`pg_advisory_xact_lock` on `address_lock_key` of the lower-cased address; both locks
end with the transaction; the order is ticket first, then address, everywhere), reads the time
only then (M6 gate round 2: the wall clock, but never earlier than the newest `claimed_at` of the
recipient, so a clock that steps back or differs between hosts cannot leave a claim outside the
count; the one value is the count's `now` and the claim's `claimed_at`), rebuilds the facts
with `send_gate.send_facts` / `recent_replies` / `run_autonomy` and decides with the same
`decide_send`. A draft that may no longer be sent (another run's reply to the same recipient, a
takeover, an escalation, HUMAN, ... between the two nodes or while the run was dead) is held with
that reason by `send_gate.hold_draft` in the node's effect: nothing claimed, nothing sent, the run
goes to `human_review`. Two runs to one recipient serialise on the address lock, so the count the
second one reads includes the first one's claim. The locks, the time, the count and the decision
are `decide_under_locks`, which the SLA job's holding reply (`worker.sla`) uses too.

Then, in the node's effect:
- sent: the row `sent` (`sent_at` = the run clock), an `app.messages` row of direction
  `outbound` (the Message-ID `send` returned) so the buyer's answer threads onto the ticket,
  event `reply.sent` {draft_id, outbound_id, message_id} (actor `system`); `reply_sent` in the
  state (`update_ticket` resolves the ticket, or waits for the customer after a question);
- a failing send (any `Exception`): the row `failed`, event `reply.failed` {draft_id,
  outbound_id, reason: <exception class name>}, the draft held (`draft.held` reason
  `send_failed`, `reply_hold` {reason: send_failed} → `human_review`); never retried.
A re-run of the message (a crash after the claim): a row `sent` completes as after a send, a row
`sending` is never sent again: the ticket gets flag `reply_uncertain` and event
`message.reply_uncertain` {draft_id, outbound_id} once, hold reason `reply_uncertain`; a row
`failed` ends as after a failure. Events carry ids only: no address, no text.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import (
    RunContext,
    load_message,
    load_ticket,
    record_effect,
    replayed_effect,
    run_context,
)
from agent.drafting.version import draft_seq
from agent.nodes.send_gate import (
    COUNTED_KINDS,
    hold_draft,
    recent_replies,
    reply_address,
    run_autonomy,
    send_facts,
)
from agent.outbound import OutboundEmail
from agent.runs.effects import fenced_transaction
from agent.send_policy import SendDecision, SendFacts, decide_send
from agent.state import TicketState
from common.approvals.models import OutboundMessage, ReplyDraft
from common.logging import get_logger
from common.tickets.events import append_event
from common.tickets.models import Message, Ticket

NAME = "send_reply"
ACTOR = "system"
KIND = "reply"
SENDING, SENT, FAILED = "sending", "sent", "failed"
SEND_FAILED = "send_failed"
REPLY_UNCERTAIN = "reply_uncertain"  # review reason and ticket flag
EVENT_SENT = "reply.sent"
EVENT_FAILED = "reply.failed"
EVENT_UNCERTAIN = "message.reply_uncertain"
# the first key of the two-key advisory lock family is not used: one bigint key per address,
# derived from a namespace so it cannot meet another feature's keys by chance
ADDRESS_LOCK_NAMESPACE = b"harborline:reply-recipient:"

_log = get_logger(__name__)


async def send_reply(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    seq = draft_seq(state)
    draft = dict(state.get("draft") or {})
    draft_id = UUID(str(draft["draft_id"]))
    to_addr = reply_address(state)
    if to_addr is None:  # pragma: no cover - send_gate holds a reply without a verified address
        raise RuntimeError("send_reply reached without a verified address")

    stored = await replayed_effect(ctx, NAME, seq=seq)
    if stored is not None:  # the node's effect (a hold, a send, a failure) is recorded already
        return stored
    async with ctx.session() as session:  # a short read
        existing = await _reply_row(session, draft_id)
        await session.rollback()
    if existing is not None:
        return await _after_rerun(ctx, state, draft, existing, seq)

    autonomy = run_autonomy(state, ctx.deps.autonomy_for)
    try:
        async with fenced_transaction(
            ctx.deps.session_factory, ctx.lease, clock=ctx.deps.clock
        ) as session:
            # the rate window's time is read under both locks (M6 gate round 2, finding 1)
            now = await _decide_again(session, state, to_addr, autonomy, ctx.deps.wall_now)
            row = await _claim(session, state, draft, to_addr, now)
            email = await _email(session, state, row, to_addr)
            outbound_id = row.id
    except _NotSendable as held:  # rolled back: nothing claimed
        return await _record_hold(ctx, state, draft, held.reason, seq)
    except IntegrityError:  # another run claimed the draft meanwhile: it may have gone out
        async with ctx.session() as session:
            existing = await _reply_row(session, draft_id)
            await session.rollback()
        if existing is None:  # pragma: no cover - the claim failed for another reason
            raise
        return await _after_rerun(ctx, state, draft, existing, seq)

    try:
        returned_id = await ctx.deps.outbound.send(email)
    except Exception as err:  # the mail server refused or did not answer: never retried
        _log.warning("reply_send_failed", ticket_id=state["ticket_id"], error=type(err).__name__)
        return await _record_failed(ctx, state, draft, outbound_id, type(err).__name__, seq)
    return await _record_sent(ctx, state, draft, outbound_id, email, returned_id, seq)


def address_lock_key(address: str) -> int:
    """The advisory lock key of a recipient: a signed 64-bit integer (`pg_advisory_xact_lock`
    takes a bigint), the same for any casing or surrounding blanks of the address."""
    digest = hashlib.sha256(ADDRESS_LOCK_NAMESPACE + address.strip().lower().encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


class _NotSendable(Exception):
    """Raised inside the claim transaction to roll it back: the draft is held with `reason`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


async def _decide_again(
    session: AsyncSession,
    state: TicketState,
    to_addr: str,
    autonomy: str,
    wall_now: Callable[[], datetime],
) -> datetime:
    """Take `send_gate`'s decision again under the locks; raise `_NotSendable` when the draft may
    no longer go out. Returns the time the count used, which is also the claim's `claimed_at`."""
    ticket = await load_ticket(session, state)

    async def facts(recent: int) -> SendFacts:
        message = await load_message(session, state)
        return send_facts(state, ticket, message, autonomy=autonomy, recent=recent)

    decision, now = await decide_under_locks(session, ticket, to_addr, facts, wall_now)
    if not decision.send:
        _log.info("send_reply_held", ticket_id=state["ticket_id"], reason=decision.reason)
        raise _NotSendable(decision.reason or "autonomy_review")
    return now


async def decide_under_locks(
    session: AsyncSession,
    ticket: Ticket,
    to_addr: str,
    facts: Callable[[int], Awaitable[SendFacts]],
    wall_now: Callable[[], datetime],
) -> tuple[SendDecision, datetime]:
    """The send decision of a claim, for every automatic email: lock the ticket row, then the
    recipient (`to_addr` in lower case), read the time, count, and decide on `facts(recent)`, read
    under the locks. The claim is written in the same transaction with the returned time."""
    await session.refresh(ticket, with_for_update=True)  # the ticket lock, first
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:key)"), {"key": address_lock_key(to_addr)}
    )  # then the recipient's lock, held until the claim commits
    recent, now = await count_replies(session, to_addr, wall_now)
    return decide_send(await facts(recent)), now


async def count_replies(
    session: AsyncSession, to_addr: str, wall_now: Callable[[], datetime]
) -> tuple[int, datetime]:
    """(automatic replies to the recipient in the rate window, the time that count used)."""
    # at a claim the time is read AFTER both locks (the wall clock: M6.4 demo clock, else the run
    # clock), never before the newest claim to this recipient: a clock that stepped back, or
    # another host's clock, cannot leave a committed claim outside the count
    newest = await _newest_claim(session, to_addr)
    now = wall_now() if newest is None else max(wall_now(), newest)
    return await recent_replies(session, to_addr, now), now


async def _newest_claim(session: AsyncSession, to_addr: str) -> datetime | None:
    """The newest `claimed_at` of the recipient's counted rows (read under its address lock)."""
    stmt = select(func.max(OutboundMessage.claimed_at)).where(
        OutboundMessage.kind.in_(COUNTED_KINDS),
        func.lower(OutboundMessage.to_addr) == to_addr,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def _record_hold(
    ctx: RunContext, state: TicketState, draft: dict[str, Any], reason: str, seq: int
) -> dict[str, Any]:
    """The route of `send_gate`'s hold: the draft held, `draft.held` {draft_id, reason},
    `reply_hold` {reason} → `human_review`."""

    async def write(session: AsyncSession) -> dict[str, Any]:
        held = dict(draft)
        await hold_draft(session, UUID(state["ticket_id"]), held, reason)
        return {"path": [NAME], "draft": held, "reply_hold": {"reason": reason}}

    return await record_effect(ctx, NAME, write, seq=seq)


async def _reply_row(session: AsyncSession, draft_id: UUID) -> tuple[UUID, str] | None:
    """(id, status) of the draft's reply row, if it was claimed already."""
    stmt = select(OutboundMessage.id, OutboundMessage.status).where(
        OutboundMessage.draft_id == draft_id, OutboundMessage.kind == KIND
    )
    found = (await session.execute(stmt)).one_or_none()
    return None if found is None else (found[0], str(found[1]))


async def _claim(
    session: AsyncSession,
    state: TicketState,
    draft: dict[str, Any],
    to_addr: str,
    now: datetime,
) -> OutboundMessage:
    row = OutboundMessage(
        ticket_id=UUID(state["ticket_id"]),
        message_id=UUID(state["message_id"]),
        kind=KIND,
        template_version=f"draft:{draft.get('version')}",
        to_addr=to_addr,
        status=SENDING,
        claimed_at=now,
        draft_id=UUID(str(draft["draft_id"])),
    )
    session.add(row)
    await session.flush()
    return row


async def _email(
    session: AsyncSession, state: TicketState, row: OutboundMessage, to_addr: str
) -> OutboundEmail:
    message = await load_message(session, state)
    stored = await session.get(ReplyDraft, row.draft_id)
    if stored is None:  # pragma: no cover - the FK holds it
        raise RuntimeError("the claimed draft does not exist")
    references = tuple(r for r in (message.references or []) if r)
    if message.message_id not in references:
        references = (*references, message.message_id)
    return OutboundEmail(
        to=to_addr,
        subject=stored.subject,
        body_text=stored.body_text,
        in_reply_to=message.message_id,
        references=references,
        ticket_id=UUID(state["ticket_id"]),
    )


async def _record_sent(
    ctx: RunContext,
    state: TicketState,
    draft: dict[str, Any],
    outbound_id: UUID,
    email: OutboundEmail,
    returned_id: str,
    seq: int,
) -> dict[str, Any]:
    async def write(session: AsyncSession) -> dict[str, Any]:
        now = ctx.deps.clock()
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
                from_addr=ctx.deps.reply_from,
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
            _log.warning("reply_message_id_exists", ticket_id=state["ticket_id"])
        await append_event(
            session,
            ticket_id=email.ticket_id,
            type=EVENT_SENT,
            actor=ACTOR,
            payload={
                "draft_id": str(draft["draft_id"]),
                "outbound_id": str(outbound_id),
                "message_id": returned_id,
            },
        )
        return _sent_update(outbound_id)

    return await record_effect(ctx, NAME, write, seq=seq)


def _sent_update(outbound_id: UUID) -> dict[str, Any]:
    return {"path": [NAME], "reply_sent": {"outbound_id": str(outbound_id)}}


async def _record_failed(
    ctx: RunContext,
    state: TicketState,
    draft: dict[str, Any],
    outbound_id: UUID,
    cause: str,
    seq: int,
) -> dict[str, Any]:
    async def write(session: AsyncSession) -> dict[str, Any]:
        ticket_id = UUID(state["ticket_id"])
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
        return _failed_update(draft)

    return await record_effect(ctx, NAME, write, seq=seq)


def _failed_update(draft: dict[str, Any]) -> dict[str, Any]:
    return {
        "path": [NAME],
        "draft": draft,
        "reply_hold": {"reason": SEND_FAILED},
    }


async def _after_rerun(
    ctx: RunContext,
    state: TicketState,
    draft: dict[str, Any],
    row: tuple[UUID, str],
    seq: int,
) -> dict[str, Any]:
    """A claim exists for the draft already (an earlier run of the message): nothing is sent."""
    outbound_id, status = row
    if status == SENT:
        return await record_effect(ctx, NAME, _returning(_sent_update(outbound_id)), seq=seq)
    if status == FAILED:
        draft = {**draft, "status": "held"}
        return await record_effect(ctx, NAME, _returning(_failed_update(draft)), seq=seq)

    async def uncertain(session: AsyncSession) -> dict[str, Any]:
        ticket = await load_ticket(session, state)
        await session.refresh(ticket, with_for_update=True)
        if REPLY_UNCERTAIN not in ticket.flags:
            ticket.flags = [*ticket.flags, REPLY_UNCERTAIN]
            await append_event(
                session,
                ticket_id=ticket.id,
                type=EVENT_UNCERTAIN,
                actor=ACTOR,
                payload={"draft_id": str(draft["draft_id"]), "outbound_id": str(outbound_id)},
            )
        return {
            "path": [NAME],
            "reply_hold": {"reason": REPLY_UNCERTAIN},
        }

    return await record_effect(ctx, NAME, uncertain, seq=seq)


def _returning(update_: dict[str, Any]) -> Any:
    async def write(_session: AsyncSession) -> dict[str, Any]:
        return update_

    return write


__all__ = [
    "ADDRESS_LOCK_NAMESPACE",
    "EVENT_FAILED",
    "EVENT_SENT",
    "EVENT_UNCERTAIN",
    "NAME",
    "REPLY_UNCERTAIN",
    "SEND_FAILED",
    "address_lock_key",
    "count_replies",
    "decide_under_locks",
    "send_reply",
]
