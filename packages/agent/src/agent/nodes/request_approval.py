"""Node `request_approval` (m5b-plan §4.3; M5.4c): one approval request for every action of the
round, then the run parks at `await_approval`.

A recorded effect (seq = the approval round, §4.6) in ONE fenced transaction, with the ticket row
locked first (§6.4 S12) and the actionable predicate re-checked inside it (a takeover or an
escalation committed first → no request, `human_review` `agent_not_actionable`):
- the `approval_requests` row, written with the worker's columns only (§2.3 B2): id
  `approval_id_for(message_id, round)` (deterministic: a replayed node cannot add a second row),
  thread `f"{ticket_id}:{message_id}"`, checkpoint namespace `""`, node `await_approval`, the
  acting buyer, the round's actions, the verdict and the typed policy facts of each action (by
  `sop_ordinal`), approvers = the union of the gate's approvers ∩ {supervisor, finance}
  (`supervisor` when the gate named none: an `auto` outcome on R2/R3 still needs a key, §10), the
  highest tier, the SLA (4 business hours for R1/R2, 8 for R3; remind at half of it) and
  `assigned_to = pool:<first role>`, always (no user is assigned: §7.2 "As built", changelog
  v1.1.19 decision 46; the SLA cron reminds that pool and reassigns to the missing roles' pools);
- the run's accepted classification, applied with `update_ticket`'s own function and marked
  `classification_applied` so the final `update_ticket` does not apply it twice;
- the ticket status along the allowed edges (`new|reopened → triaged → in_progress →
  awaiting_approval`, `triaged|awaiting_customer → in_progress → awaiting_approval`, `in_progress
  → awaiting_approval`; any other status stays), each with `ticket.status_changed`;
- event `approval.requested` (actor `system`) {approval_id, message_id, round, action_types,
  entity_ids, idempotency_keys, approvers_required, tier, due_at}: ids and codes only.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.approvals import entity_of, new_request, request_exists
from agent.deps import record_effect, run_context, thread_id_of
from agent.nodes.update_ticket import applies_classification, apply_classification
from agent.state import TicketState
from agent.tools.mcp_caller import run_identity_from_state
from common.tickets.actionable import agent_actionable
from common.tickets.events import append_event
from common.tickets.models import Ticket
from common.tickets.service import set_status
from common.tickets.status import TicketStatus
from policy.gate import DEFAULT_APPROVER, KEY_ROLES

NAME = "request_approval"
AWAIT_NODE = "await_approval"  # the node that parks the run (the request row names it)
# uuid5(NAMESPACE_URL, "urn:harborline:approval-request"); never change it (pending requests
# and replayed nodes rely on the same id for the same (message, round)).
APPROVAL_NS = UUID("a97aa0ac-5baf-53a6-8232-17302fa22951")
EVENT_REQUESTED = "approval.requested"
ACTOR = "system"
AGENT_NOT_ACTIONABLE = "agent_not_actionable"
SLA_BUSINESS_HOURS: dict[str, int] = {"R1": 4, "R2": 4, "R3": 8}  # FR-HITL-06; R1 as R2
TIER_ORDER = ("R1", "R2", "R3")
ROLE_ORDER = ("finance", "supervisor")  # §7.2: the first role of `approvers_required`
MAX_ACTIONS = 100  # execute_actions' seq is round * 100 + action_index
# Status walk towards `awaiting_approval` along the allowed edges (contracts/rest-api.md).
_WALK: dict[TicketStatus, TicketStatus] = {
    TicketStatus.NEW: TicketStatus.TRIAGED,
    TicketStatus.REOPENED: TicketStatus.TRIAGED,
    TicketStatus.TRIAGED: TicketStatus.IN_PROGRESS,
    TicketStatus.AWAITING_CUSTOMER: TicketStatus.IN_PROGRESS,
    TicketStatus.IN_PROGRESS: TicketStatus.AWAITING_APPROVAL,
}


CLOSED_OUTCOMES = ("rejected", "taken_over")


def actions_await_request(state: TicketState, *, review_reason: str | None) -> bool:
    """Whether the run's proposed actions still wait for their approval request (M6.1; shared by
    `graph.route_after_guard_output` and `draft_reply`'s handoff, lead ruling 2026-12-21, so the
    two cannot drift). False with a review reason (a gate block: never put to approval), with
    nothing proposed, with a request already made, after a rejection or a takeover, and when an
    action was executed in THIS round (the reply follows it). An action executed in an earlier
    round (an auto-executed claim whose rebuilt round holds the money action, C-2 rule 7) leaves
    this round's actions waiting."""
    if review_reason:
        return False
    if not state.get("proposed_actions") or state.get("approval_id") is not None:
        return False
    if state.get("approval_outcome") in CLOSED_OUTCOMES:
        return False
    current = int(state.get("approval_round") or 0)
    for entry in state.get("executed_actions") or []:
        executed_round = entry.get("round")
        if executed_round is None or executed_round == current:
            return False
    return True


def approval_id_for(message_id: UUID | str, round: int) -> UUID:
    """The deterministic id of the request of (message, round) (m5b-plan §2.3)."""
    return uuid.uuid5(APPROVAL_NS, f"{message_id}:{int(round)}")


def _sop_of(state: TicketState, action: Mapping[str, Any]) -> Mapping[str, Any]:
    results = state.get("sop_results") or []
    ordinal = int(action.get("sop_ordinal", 0))
    return results[ordinal] if 0 <= ordinal < len(results) else {}


def required_approvers(decisions: Sequence[Mapping[str, Any]]) -> list[str]:
    """Union of the gate's approvers ∩ {supervisor, finance}; `supervisor` when none."""
    roles: set[str] = set()
    for decision in decisions:
        raw: object = decision.get("approvers") or []
        roles |= {str(r) for r in cast(Sequence[object], raw)}
    keys = roles & KEY_ROLES or {DEFAULT_APPROVER}
    return sorted(keys)


def round_tier(actions: Sequence[Mapping[str, Any]]) -> str:
    tiers = [str(a.get("tier")) for a in actions if a.get("tier") in TIER_ORDER]
    return max(tiers, key=TIER_ORDER.index) if tiers else "R3"


def requested_event(
    state: TicketState, approval_id: UUID, round_: int, values: Mapping[str, Any]
) -> dict[str, Any]:
    actions = cast(Sequence[Mapping[str, Any]], values["actions"])
    return {
        "approval_id": str(approval_id),
        "message_id": state["message_id"],
        "round": round_,
        "action_types": [str(a.get("action_type")) for a in actions],
        "entity_ids": [entity_of(a) for a in actions],
        "idempotency_keys": [a.get("idempotency_key") for a in actions],
        "approvers_required": list(values["approvers_required"]),
        "tier": values["tier"],
        "due_at": values["due_at"].isoformat(),
    }


async def walk_to_awaiting(session: AsyncSession, ticket: Ticket) -> None:
    status = TicketStatus(ticket.status)
    while status in _WALK:
        status = _WALK[status]
        await set_status(session, ticket, status, actor=ACTOR)


async def request_approval(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    round_ = int(state.get("approval_round") or 0)
    approval_id = approval_id_for(state["message_id"], round_)
    actions = [dict(a) for a in state.get("proposed_actions") or []]
    if not actions or len(actions) >= MAX_ACTIONS:
        raise RuntimeError("request_approval needs between 1 and 99 proposed actions")
    identity = run_identity_from_state(state)
    if identity.acting_buyer_id is None:  # the gate blocks an unverified sender before here
        raise RuntimeError("request_approval needs a verified sender")

    async def write(session: AsyncSession) -> dict[str, Any]:
        ticket = await session.get(Ticket, UUID(state["ticket_id"]), with_for_update=True)
        if ticket is None:
            raise RuntimeError("ticket of the run does not exist")
        if not agent_actionable(ticket.status, ticket.assignee_id, ticket.flags):
            return {"path": [NAME], "review_reason": AGENT_NOT_ACTIONABLE}
        now = ctx.deps.clock()
        tier = round_tier(actions)
        hours = SLA_BUSINESS_HOURS[tier]
        approvers = required_approvers(state.get("gate_decisions") or [])
        first_role = next(r for r in ROLE_ORDER if r in approvers)
        values: dict[str, Any] = {
            "id": approval_id,
            "ticket_id": ticket.id,
            "message_id": UUID(state["message_id"]),
            "round": round_,
            "thread_id": thread_id_of(state["ticket_id"], state["message_id"]),
            "checkpoint_ns": "",
            "node": AWAIT_NODE,
            "buyer_id": identity.acting_buyer_id,
            "actions": actions,
            "verdicts": [_sop_of(state, a).get("verdict") for a in actions],
            "policy_facts": [_sop_of(state, a).get("policy_facts") or {} for a in actions],
            "approvers_required": approvers,
            "tier": tier,
            "sla_business_hours": hours,
            "requested_at": now,
            "remind_at": ctx.deps.calendar.add_business_hours(now, timedelta(hours=hours / 2)),
            "due_at": ctx.deps.calendar.add_business_hours(now, timedelta(hours=hours)),
            "assigned_to": f"pool:{first_role}",
        }
        if not await request_exists(session, approval_id):
            await new_request(session, values)
        update: dict[str, Any] = {
            "path": [NAME],
            "approval_id": str(approval_id),
            # a draft held before the request says nothing about the one after the decision
            "guard_hold": None,
            "guard_findings": [],
            "guard_attempts": 0,
        }
        accepted = (
            state.get("subtasks")
            and state.get("classification")
            and applies_classification(state.get("review_reason"))
        )
        may_change = state.get("may_change_ticket") is not False
        if may_change and accepted and not state.get("classification_applied"):
            await apply_classification(session, state, ticket, ctx.deps.calendar)
            update["classification_applied"] = True
        if may_change:
            await walk_to_awaiting(session, ticket)
        await append_event(
            session,
            ticket_id=ticket.id,
            type=EVENT_REQUESTED,
            actor=ACTOR,
            payload=requested_event(state, approval_id, round_, values),
        )
        return update

    return await record_effect(ctx, NAME, write, seq=round_)


__all__ = [
    "APPROVAL_NS",
    "AWAIT_NODE",
    "EVENT_REQUESTED",
    "NAME",
    "SLA_BUSINESS_HOURS",
    "actions_await_request",
    "approval_id_for",
    "request_approval",
    "required_approvers",
    "round_tier",
    "walk_to_awaiting",
]
