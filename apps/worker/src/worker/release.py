"""The send of a reply that a person released (M7.B6), under the ticket's run lease that
`worker.main.release_reply` takes.

1. One fenced transaction, locks in the order of every sender (lease row, ticket row, recipient):
   the newest decision of the draft must be a release, the draft `released`, without a mail row.
   Then the one rule of the console (`agent.release_policy.release_check`) judges the present
   facts, and the draft is either claimed (`outbound_messages`, `sending`) or put back to `held`
   (`draft.held` with the new reason; nothing claimed, nothing sent). The commit is the claim.
2. The mail goes to the port, once, with no lock held.
3. A second fenced transaction records the outcome: sent (the ticket `resolved`, or
   `awaiting_customer` after a clarifying question, unless another message of the ticket still
   needs a person) or failed (the draft held, `send_failed`).

A person's own reply (M7b.3, hold reason `own_reply`) was never held, so only this is checked: the
person still has the ticket, it is not closed, and the address is the verified one. It has no rate
limit, but its row counts for the agent's. Sent: the ticket is `awaiting_customer`; an escalated
or resolved one keeps its status, and the owner stays.

A row that exists already is never sent again: one left in `sending` (a run that died, lost its
lease or could not record the outcome) flags the ticket `reply_uncertain`, once. Only the mail
server's refusal is handled here; every other failure goes through, and the job makes arq run it
again (`worker.main.release_reply`), so that a later run finds such a row. The steps are those of
the graph's `send_reply` (`agent.reply_send`).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agent.approvals import other_pending
from agent.held_reply import newest_draft_id, other_open_need, reply_facts, reply_recipient
from agent.nodes.send_gate import EVENT_HELD, hold_draft
from agent.nodes.send_reply import count_replies, lock_recipient
from agent.nodes.update_ticket import CLARIFYING_QUESTION, NEEDS_INFO
from agent.outbound import OutboundEmail, OutboundMail
from agent.release_policy import TICKET_CHANGED, held_again_reason
from agent.reply_send import (
    ACTOR,
    SENDING,
    claim_reply,
    deliver,
    reply_email,
    reply_row,
    write_failed,
    write_sent,
    write_uncertain,
)
from agent.runs.effects import fenced_transaction
from agent.runs.lease import Lease
from common.approvals.models import DRAFT_RELEASED, OWN_REPLY, ReplyDecision, ReplyDraft
from common.logging import get_logger
from common.tickets.actionable import agent_actionable
from common.tickets.models import Message, Ticket, TicketEvent
from common.tickets.service import set_status
from common.tickets.status import TicketStatus

Clock = Callable[[], datetime]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class Claimed:
    outbound_id: UUID
    email: OutboundEmail
    own: bool  # a person's own reply


async def send_released(
    factory: async_sessionmaker[AsyncSession],
    outbound: OutboundMail,
    lease: Lease,
    draft_id: UUID,
    *,
    clock: Clock,
    wall_now: Clock,
    reply_from: str,
) -> str:
    """ "sent", "failed", "held", "uncertain", or why there was nothing to do: "already_sent",
    "already_failed", "not_released". Any failure but the mail server's refusal goes through:
    `LeaseLost`, a database error, also the unique index of the mail row (the next run reads
    that row)."""
    async with fenced_transaction(factory, lease, clock=clock) as session:
        claimed = await _claim_or_hold(session, lease.ticket_id, draft_id, wall_now)
    if isinstance(claimed, str):
        _log.info("release_not_sent", draft_id=str(draft_id), outcome=claimed)
        return claimed

    returned_id, failure = await deliver(outbound, claimed.email)

    async with fenced_transaction(factory, lease, clock=clock) as session:
        ticket = await session.get_one(Ticket, lease.ticket_id, with_for_update=True)
        if failure is not None:
            await write_failed(
                session,
                ticket_id=ticket.id,
                draft=_released(draft_id),
                outbound_id=claimed.outbound_id,
                cause=failure,
            )
            return "failed"
        await write_sent(
            session,
            draft_id=draft_id,
            outbound_id=claimed.outbound_id,
            email=claimed.email,
            returned_id=returned_id,
            from_addr=reply_from,
            now=clock(),
        )
        if claimed.own:
            await _await_customer(session, ticket, clock())
        else:
            draft = await session.get_one(ReplyDraft, draft_id)
            await _move_ticket(session, ticket, draft, clock())
    return "sent"


def _released(draft_id: UUID) -> dict[str, str]:
    """The draft as `hold_draft` takes it; the status says that the job may hold it again."""
    return {"draft_id": str(draft_id), "status": DRAFT_RELEASED}


async def _claim_or_hold(
    session: AsyncSession, ticket_id: UUID, draft_id: UUID, wall_now: Clock
) -> Claimed | str:
    ticket = await session.get_one(Ticket, ticket_id, with_for_update=True)
    draft = await session.get_one(ReplyDraft, draft_id)
    decision = await session.scalar(
        select(ReplyDecision)
        .where(ReplyDecision.draft_id == draft_id)
        .order_by(ReplyDecision.at.desc(), ReplyDecision.id)
        .limit(1)
    )
    if decision is None or decision.decision != "release":
        return "not_released"
    row = await reply_row(session, draft_id)
    if row is not None:
        outbound_id, status = row
        if status != SENDING:
            return f"already_{status}"
        await write_uncertain(session, ticket, draft_id=draft_id, outbound_id=outbound_id)
        return "uncertain"
    if draft.status != DRAFT_RELEASED:
        return "not_released"

    message = await session.get_one(Message, draft.message_id)
    to_addr = reply_recipient(ticket, message)
    if to_addr is not None:
        await lock_recipient(session, to_addr)
    own = decision.hold_reason == OWN_REPLY
    if own:
        open_ = ticket.status != TicketStatus.CLOSED.value
        reason = None if open_ and ticket.assignee_id == str(decision.user_id) else TICKET_CHANGED
        counted_at = None
        if to_addr is not None:
            _, counted_at = await count_replies(session, to_addr, wall_now)
    else:
        reason, counted_at = await _judge(session, ticket, message, draft, decision, wall_now)
    if reason is not None or to_addr is None or counted_at is None:
        await hold_draft(session, ticket_id, dict(_released(draft_id)), reason or TICKET_CHANGED)
        return "held"

    claim = await claim_reply(
        session,
        ticket_id=ticket_id,
        message_id=message.id,
        draft_id=draft_id,
        version=draft.version,
        to_addr=to_addr,
        now=counted_at,
    )
    return Claimed(claim.id, await reply_email(session, message, claim), own)


async def _judge(
    session: AsyncSession,
    ticket: Ticket,
    message: Message,
    draft: ReplyDraft,
    decision: ReplyDecision,
    wall_now: Clock,
) -> tuple[str | None, datetime | None]:
    """(why a released reply of the agent may not go now, or None; the time of the rate count)."""
    hold = await _last_hold(session, ticket.id, draft.id)
    # A text that was changed at its release was never held itself: the decision has the reason.
    if hold is None and draft.edited_by is not None:
        hold_reason = decision.hold_reason
    else:
        stands = hold is not None and hold.at < decision.at
        hold_reason = str(hold.payload.get("reason") or "") if hold and stands else None
    if hold_reason is None or await newest_draft_id(session, ticket.id) != draft.id:
        return TICKET_CHANGED, None
    facts = await reply_facts(
        session, ticket, message, hold_reason=hold_reason, mail_status=None, wall_now=wall_now
    )
    return held_again_reason(facts.state), facts.counted_at


async def _last_hold(session: AsyncSession, ticket_id: UUID, draft_id: UUID) -> TicketEvent | None:
    stmt = (
        select(TicketEvent)
        .where(
            TicketEvent.ticket_id == ticket_id,
            TicketEvent.type == EVENT_HELD,
            TicketEvent.payload["draft_id"].astext == str(draft_id),
        )
        .order_by(TicketEvent.id.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def _move_ticket(
    session: AsyncSession, ticket: Ticket, draft: ReplyDraft, now: datetime
) -> None:
    """As `update_ticket` does after a sent reply. A ticket that left the queue during the send
    (somebody took it, an escalation) or waits for another message's approval stays; so does one on
    which another message still needs a person (`other_open_need`), who ends it by taking it."""
    if (
        ticket.status != TicketStatus.HUMAN_REVIEW.value
        or not agent_actionable(ticket.status, ticket.assignee_id, ticket.flags or [])
        or await other_pending(session, ticket.id, draft.message_id)
        or await other_open_need(session, ticket, draft.message_id, person_released=True)
    ):
        return
    if draft.kind == CLARIFYING_QUESTION:
        new, reason = TicketStatus.AWAITING_CUSTOMER, NEEDS_INFO
    else:
        new, reason = TicketStatus.RESOLVED, None
    await set_status(session, ticket, new, reason=reason, actor=ACTOR)
    ticket.updated_at = now  # the reopen window counts on the service clock


async def _await_customer(session: AsyncSession, ticket: Ticket, now: datetime) -> None:
    """After a person's own reply. A ticket that is escalated, resolved or closed stays."""
    if ticket.status in (TicketStatus.TRIAGED.value, TicketStatus.REOPENED.value):
        await set_status(session, ticket, TicketStatus.IN_PROGRESS, actor=ACTOR)
    if ticket.status in (TicketStatus.IN_PROGRESS.value, TicketStatus.HUMAN_REVIEW.value):
        await set_status(session, ticket, TicketStatus.AWAITING_CUSTOMER, actor=ACTOR)
        ticket.updated_at = now


__all__ = ["send_released"]
