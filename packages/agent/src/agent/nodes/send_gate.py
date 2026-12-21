"""Node `send_gate` (graph 1.3, M6.1): decides whether a guarded draft may be sent.

In M6.1 it HOLDS every draft (m6-plan: "no outbound row of kind 'reply' is ever created in
M6.1: sending is M6.3"): reason `unverified_sender` when the message is not from a verified
contact of the ticket's buyer (owner change A: "such a draft is never sent automatically"),
else `send_not_enabled`. The hold sets the draft's status `held` (an approver's `approved`
text keeps its status) and writes event `draft.held` {draft_id, reason} (actor `agent`), in
one fenced effect. A held draft changes no ticket status or reason by itself; the run's own
review reason is kept (`agent.graph.route_after_send_gate`).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import load_message, load_ticket, record_effect, run_context
from agent.drafting.version import draft_seq
from agent.sop.context import from_ticket_buyer
from agent.state import TicketState
from common.approvals.models import ReplyDraft
from common.tickets.events import append_event

NAME = "send_gate"
SEND_NOT_ENABLED = "send_not_enabled"
UNVERIFIED_SENDER = "unverified_sender"
EVENT_HELD = "draft.held"
ACTOR = "system"  # the hold is a code decision (M3 ruling: actor system/agent)
HELD, APPROVED = "held", "approved"


async def send_gate(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    draft = dict(state.get("draft") or {})

    async def write(session: AsyncSession) -> dict[str, Any]:
        ticket = await load_ticket(session, state)
        message = await load_message(session, state)
        verified = from_ticket_buyer(message, ticket) and _verified(state)
        reason = SEND_NOT_ENABLED if verified else UNVERIFIED_SENDER
        out: dict[str, Any] = {"path": [NAME], "reply_hold": {"reason": reason}}
        draft_id = draft.get("draft_id")
        if isinstance(draft_id, str) and draft_id:
            if draft.get("status") != APPROVED:
                await session.execute(
                    update(ReplyDraft)
                    .where(ReplyDraft.id == UUID(draft_id), ReplyDraft.status != APPROVED)
                    .values(status=HELD)
                )
                draft["status"] = HELD
            await append_event(
                session,
                ticket_id=ticket.id,
                type=EVENT_HELD,
                actor=ACTOR,
                payload={"draft_id": draft_id, "reason": reason},
            )
            out["draft"] = draft
        return out

    return await record_effect(ctx, NAME, write, seq=draft_seq(state))


def _verified(state: TicketState) -> bool:
    sender = state.get("sender") or {}
    return sender.get("verified") is True and bool(sender.get("buyer_id"))


__all__ = ["EVENT_HELD", "NAME", "SEND_NOT_ENABLED", "UNVERIFIED_SENDER", "send_gate"]
