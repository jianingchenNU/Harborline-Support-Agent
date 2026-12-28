"""Node `send_gate` (graph 1.3; M6.1 held every draft, M6.3 decides): send or hold a draft.

The decision is `agent.send_policy.decide_send` on facts read by code, never model output: the
autonomy of the run's intents (`GraphDeps.autonomy_for`, else the SOP registry's default; the
lowest level of the run's SOPs; fail closed at L0), the draft's kind, what executed in this run
before the reply (`auto_executed`, or `approved_executed` after an approval), the ticket's flags,
status and assignee read under the ticket lock (taken over, escalated or not actionable, the
HUMAN latch, `injection_suspected` of the ticket or the run), the sender (a verified contact of
the ticket's buyer, owner change A) and the recipient (the verified address; a run whose
document recipient was not verified holds), the automatic replies to the recipient in the last
`RATE_WINDOW` (outbound rows of kind `reply` or `holding_reply`, status `sent` or `sending`,
claimed in the window) and whether the draft is the decline after a human's rejection.

A send leaves `reply_hold` None and the run goes to `send_reply`. A hold sets the draft's status
`held` (an approver's `approved` text keeps its status), writes event `draft.held`
{draft_id, reason} (actor `system`) and gives `reply_hold` {reason}; the run goes to
`human_review`, which gives the ticket the run's own review reason when that names a
human-needed condition (anything but None, `needs_info` and `reply_required`), else the hold
reason (`agent.nodes.human_review.effective_reason`; lead ruling: no held draft leaves a ticket
`triaged` with no reason). The run's state `review_reason` is not changed. One fenced effect.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, TypedDict, cast
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import load_message, load_ticket, record_effect, run_context
from agent.drafting.version import draft_seq, executed_ok
from agent.nodes.risk_gate import FAIL_CLOSED_AUTONOMY, AutonomyFor, autonomy_of, run_flags
from agent.send_policy import HOLDING_REPLY, RATE_WINDOW, SendFacts, decide_send
from agent.sop.context import from_ticket_buyer
from agent.state import TicketState
from common.approvals.models import (
    DECIDED_DRAFT_STATUSES,
    DRAFT_RELEASED,
    OutboundMessage,
    ReplyDecision,
    ReplyDraft,
)
from common.db import session_now
from common.logging import get_logger
from common.tickets.actionable import NOT_ACTIONABLE_FLAGS
from common.tickets.events import append_event
from common.tickets.models import Message, Ticket
from common.tickets.status import TicketStatus

NAME = "send_gate"
UNVERIFIED_SENDER = "unverified_sender"
UNVERIFIED_RECIPIENT = "unverified_recipient"
EVENT_HELD = "draft.held"
ACTOR = "system"  # the hold is a code decision (M3 ruling: actor system/agent)
HELD, APPROVED = "held", "approved"
HUMAN_REQUESTED = "human_requested"
INJECTION_SUSPECTED = "injection_suspected"
# Outbound rows that count as automatic replies to a recipient (features/01 "Reply rate limit").
COUNTED_KINDS = ("reply", "holding_reply")
COUNTED_STATUSES = ("sent", "sending")
_LEVEL_ORDER = ("L0", "L1", "L2", "L3")

_log = get_logger(__name__)


def run_autonomy(state: TicketState, autonomy_for: AutonomyFor | None) -> str:
    """The lowest autonomy of the run's SOPs (each by its intent); L0 without any."""
    levels: list[str] = []
    for sop in state.get("sop_results") or []:
        try:
            levels.append(autonomy_of(sop, autonomy_for))
        except Exception:  # an unreadable SOP result fails closed
            levels.append(FAIL_CLOSED_AUTONOMY)
    if not levels:
        return FAIL_CLOSED_AUTONOMY
    return min(levels, key=lambda lv: _LEVEL_ORDER.index(lv) if lv in _LEVEL_ORDER else -1)


def executed_kind(state: TicketState) -> str:
    """What executed in this run before the reply: none, auto_executed, approved_executed."""
    if not executed_ok(state):
        return "none"
    return "approved_executed" if state.get("approval_outcome") == "approved" else "auto_executed"


def reply_address(state: TicketState) -> str | None:
    """The verified address of THIS message's sender (lower case), or None."""
    return verified_address(state.get("sender"))


def verified_address(record: object) -> str | None:
    """The address of a sender record (the state's `sender`, `messages.auth_results`) that says
    it is verified (lower case), or None."""
    sender = cast(Mapping[str, Any], record or {})
    address = sender.get("address")
    if sender.get("verified") is not True or not isinstance(address, str) or "@" not in address:
        return None
    return address.strip().lower()


async def recent_replies(session: AsyncSession, to_addr: str, now: datetime) -> int:
    stmt = select(func.count()).where(
        OutboundMessage.kind.in_(COUNTED_KINDS),
        OutboundMessage.status.in_(COUNTED_STATUSES),
        func.lower(OutboundMessage.to_addr) == to_addr,
        OutboundMessage.claimed_at > now - RATE_WINDOW,
        OutboundMessage.claimed_at <= now,
    )
    return int((await session.execute(stmt)).scalar_one())


class _TicketFacts(TypedDict):
    injection_suspected: bool
    escalated: bool
    taken_over: bool
    human_latch: bool


def _ticket_facts(ticket: Ticket) -> _TicketFacts:
    """What the ticket row alone says, the same for every automatic email."""
    flags = set(ticket.flags or [])
    return {
        "injection_suspected": INJECTION_SUSPECTED in flags,
        "escalated": ticket.status == TicketStatus.ESCALATED.value
        or bool((NOT_ACTIONABLE_FLAGS - {HUMAN_REQUESTED}) & flags),
        "taken_over": ticket.assignee_id is not None,
        "human_latch": HUMAN_REQUESTED in flags,
    }


def holding_reply_facts(ticket: Ticket, message: Message, to_addr: str, recent: int) -> SendFacts:
    """The facts of the SLA job's holding reply (M6 gate 4), from the rows only: there is no run.
    The recipient is verified when `to_addr` is the message's verified address."""
    return SendFacts(
        autonomy=FAIL_CLOSED_AUTONOMY,
        draft_kind=HOLDING_REPLY,
        sender_verified=from_ticket_buyer(message, ticket),
        recipient_verified=verified_address(message.auth_results) == to_addr.strip().lower(),
        recent_replies=recent,
        **_ticket_facts(ticket),
    )


def send_facts(
    state: TicketState,
    ticket: Ticket,
    message: Message,
    *,
    autonomy: str,
    recent: int,
) -> SendFacts:
    draft = state.get("draft") or {}
    on_ticket = _ticket_facts(ticket)
    if INJECTION_SUSPECTED in run_flags(state):
        on_ticket["injection_suspected"] = True
    reason = state.get("review_reason")
    sender = state.get("sender") or {}
    sender_verified = (
        from_ticket_buyer(message, ticket)
        and sender.get("verified") is True
        and bool(sender.get("buyer_id"))
        and reason != UNVERIFIED_SENDER
    )
    return SendFacts(
        autonomy=autonomy,
        draft_kind=str(draft.get("kind")),
        action=executed_kind(state),
        sender_verified=sender_verified,
        recipient_verified=reply_address(state) is not None and reason != UNVERIFIED_RECIPIENT,
        recent_replies=recent,
        human_rejected=state.get("approval_outcome") == "rejected",
        **on_ticket,
    )


async def send_gate(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    draft = dict(state.get("draft") or {})
    autonomy = run_autonomy(state, ctx.deps.autonomy_for)

    async def write(session: AsyncSession) -> dict[str, Any]:
        ticket = await load_ticket(session, state)
        await session.refresh(ticket, with_for_update=True)  # the ticket lock
        message = await load_message(session, state)
        address = reply_address(state)
        # the rate window on the wall clock (M6.4 demo clock; the run clock otherwise)
        wall = ctx.deps.wall_now()
        recent = 0 if address is None else await recent_replies(session, address, wall)
        facts = send_facts(state, ticket, message, autonomy=autonomy, recent=recent)
        decision = decide_send(facts)
        _log.info(
            "send_gate",
            ticket_id=state["ticket_id"],
            send=decision.send,
            reason=decision.reason,
            autonomy=facts.autonomy,
            draft_kind=facts.draft_kind,
            action=facts.action,
        )
        draft_id = draft.get("draft_id")
        if decision.send and isinstance(draft_id, str) and draft_id:
            return {"path": [NAME], "reply_hold": None}
        reason = decision.reason or "autonomy_review"  # no draft id: nothing can be sent
        out: dict[str, Any] = {"path": [NAME], "reply_hold": {"reason": reason}}
        if isinstance(draft_id, str) and draft_id:
            await hold_draft(session, ticket.id, draft, reason)
            out["draft"] = draft
        return out

    return await record_effect(ctx, NAME, write, seq=draft_seq(state))


async def hold_draft(
    session: AsyncSession, ticket_id: UUID, draft: dict[str, Any], reason: str
) -> None:
    """Mark the draft `held` (an approver's `approved` text keeps its status; `draft` is updated
    in place) and write `draft.held` {draft_id, reason}.

    M7.B6: nothing is written over a person's decision: a `discarded` draft stays, a `released`
    one is held again only by the release job, which says so (`draft["status"]` is `released`).
    The hold is later than the newest decision whatever the clock says, because a hold counts
    only until a decision with a later time (`api.console.held`)."""
    draft_id = UUID(str(draft["draft_id"]))
    keep = {APPROVED, *DECIDED_DRAFT_STATUSES}
    if draft.get("status") == DRAFT_RELEASED:
        keep.remove(DRAFT_RELEASED)
    stored = await session.scalar(select(ReplyDraft.status).where(ReplyDraft.id == draft_id))
    if stored in keep and stored != APPROVED:
        _log.warning("hold_after_decision", ticket_id=str(ticket_id), status=stored, reason=reason)
        return
    if draft.get("status") != APPROVED:
        await session.execute(
            update(ReplyDraft)
            .where(ReplyDraft.id == draft_id, ReplyDraft.status.not_in(keep))
            .values(status=HELD)
        )
        draft["status"] = HELD
    decided_at = await session.scalar(
        select(func.max(ReplyDecision.at)).where(ReplyDecision.draft_id == draft_id)
    )
    await append_event(
        session,
        ticket_id=ticket_id,
        type=EVENT_HELD,
        actor=ACTOR,
        payload={"draft_id": str(draft_id), "reason": reason},
        at=None
        if decided_at is None
        else max(session_now(session), decided_at + timedelta(microseconds=1)),
    )


__all__ = [
    "EVENT_HELD",
    "NAME",
    "UNVERIFIED_SENDER",
    "executed_kind",
    "hold_draft",
    "holding_reply_facts",
    "recent_replies",
    "reply_address",
    "run_autonomy",
    "send_facts",
    "send_gate",
    "verified_address",
]
