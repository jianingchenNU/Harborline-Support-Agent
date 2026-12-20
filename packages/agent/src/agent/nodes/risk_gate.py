"""Node `risk_gate` (plan §4.1, §4.4; M5.2): every proposed action through `agent.risk.gate`.

Constitution I: the gate is code; it reads the SOP's policy verdict (constitution II), the
SOP's default autonomy, the run's flags and the sender's verification, never model output.
M5a executes nothing ("In M5a only read tools are called; no write tool is ever called"), so
`auto` and `approval` both go to a human. The review reason is the most severe outcome:
any `escalate` → `escalation_required`; else any `block` → `action_blocked`; else any `auto` or
`approval` → `action_proposed`; nothing proposed → no reason (the run goes on to
`update_ticket`).

A recorded effect (gate fix 1, F2; constitution V: "Every action and decision is appended to
ticket_events"): one event `risk_gate.decided` (actor `system`: the gate is code) per proposed
action, {message_id, action_type, entity_id, idempotency_key, outcome, approvers (sorted),
reasons, review_reason (the reason this action alone gives)}, written with the node's effect in
one fenced transaction, so a replayed node writes nothing twice. No text of the email or of the
payload is written.

A proposed action (contracts/agent-state.md `ProposedAction`, as JSON) is gated with the
verdict of the SOP that proposed it (`sop_ordinal`, index into `sop_results`); one that cannot
be read is blocked (fail closed).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, cast
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import record_effect, run_context
from agent.risk import GateAction, GateDecision, gate
from agent.state import TicketState
from agent.tools.mcp_caller import run_identity_from_state
from common.logging import get_logger
from common.tickets.events import append_event
from policy import PolicyVerdict
from policy.sops.registry import default_sop_registry

NAME = "risk_gate"
EVENT_DECIDED = "risk_gate.decided"
ACTOR = "system"
ACTION_PROPOSED = "action_proposed"
ESCALATION_REQUIRED = "escalation_required"
ACTION_BLOCKED = "action_blocked"
UNREADABLE = GateDecision(outcome="block", approvers=frozenset(), reasons=("unreadable_action",))

_log = get_logger(__name__)


def review_reason(decisions: Iterable[GateDecision]) -> str | None:
    outcomes = {d.outcome for d in decisions}
    if "escalate" in outcomes:
        return ESCALATION_REQUIRED
    if "block" in outcomes:
        return ACTION_BLOCKED
    if outcomes & {"auto", "approval"}:
        return ACTION_PROPOSED
    return None


def run_flags(state: TicketState) -> frozenset[str]:
    flags = set(state.get("flags") or [])
    classification = state.get("classification") or {}
    if classification.get("injection_suspected") is True:
        flags.add("injection_suspected")
    return frozenset(flags)


def decide(action: Mapping[str, Any], state: TicketState) -> GateDecision:
    try:
        sop = (state.get("sop_results") or [])[int(action["sop_ordinal"])]
        spec = default_sop_registry().get(str(sop["sop_id"]))
        raw_verdict = sop.get("verdict")
        verdict = None if raw_verdict is None else PolicyVerdict.model_validate(raw_verdict)
        so_no = action.get("so_no")
        raw_amount: object = action.get("amount")
        amount: Mapping[str, Any] = (
            cast(Mapping[str, Any], raw_amount) if isinstance(raw_amount, Mapping) else {}
        )
        gate_action = GateAction(
            action_type=str(action["action_type"]),
            tier=action["tier"],
            entity_type="order" if so_no else None,
            entity_id=so_no,
            amount_minor=amount.get("amount_minor"),
            currency=amount.get("currency"),
        )
    except Exception as err:
        _log.warning("risk_gate_unreadable_action", error=type(err).__name__)
        return UNREADABLE
    identity = run_identity_from_state(state)
    return gate(
        gate_action,
        verdict=verdict,
        autonomy=spec.default_autonomy,
        flags=run_flags(state),
        sender_verified=identity.sender_verified,
        budget_exceeded=False,
    )


def decided_event(
    state: TicketState, action: Mapping[str, Any], decision: GateDecision
) -> dict[str, Any]:
    """Payload of `risk_gate.decided`: ids, codes and roles only."""
    return {
        "message_id": state["message_id"],
        "action_type": str(action.get("action_type")),
        "entity_id": action.get("so_no"),
        "idempotency_key": action.get("idempotency_key"),
        "outcome": decision.outcome,
        "approvers": sorted(decision.approvers),
        "reasons": list(decision.reasons),
        "review_reason": review_reason([decision]),
    }


async def risk_gate(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    actions = list(state.get("proposed_actions") or [])
    decisions = [decide(a, state) for a in actions]
    reason = review_reason(decisions)
    update: dict[str, Any] = {"path": [NAME]}
    if reason is not None:
        update["review_reason"] = reason

    async def write(session: AsyncSession) -> dict[str, Any]:
        for action, decision in zip(actions, decisions, strict=True):
            await append_event(
                session,
                ticket_id=UUID(state["ticket_id"]),
                type=EVENT_DECIDED,
                actor=ACTOR,
                payload=decided_event(state, action, decision),
            )
        return update

    result = await record_effect(run_context(config), NAME, write)
    _log.info(
        "risk_gate",
        ticket_id=state["ticket_id"],
        actions=len(decisions),
        outcomes=sorted({d.outcome for d in decisions}),
        review_reason=reason,
    )
    return result


__all__ = [
    "ACTION_BLOCKED",
    "ACTION_PROPOSED",
    "ESCALATION_REQUIRED",
    "EVENT_DECIDED",
    "NAME",
    "decide",
    "decided_event",
    "review_reason",
    "risk_gate",
]
