"""Node `risk_gate` (plan §4.1, §4.4; M5.2): every proposed action through `agent.risk.gate`.

Constitution I: the gate is code; it reads the SOP's policy verdict (constitution II), the
SOP's default autonomy, the run's flags and the sender's verification, never model output.
M5a executes nothing ("In M5a only read tools are called; no write tool is ever called"), so
`auto` and `approval` both go to a human. The review reason is the most severe outcome:
any `escalate` → `escalation_required`; else any `block` → `action_blocked`; else any `auto` or
`approval` → `action_proposed`; nothing proposed → no reason (the run goes on to
`update_ticket`). Pure: no row is written, no effect recorded.

A proposed action (contracts/agent-state.md `ProposedAction`, as JSON) is gated with the
verdict of the SOP that proposed it (`sop_ordinal`, index into `sop_results`); one that cannot
be read is blocked (fail closed).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, cast

from langchain_core.runnables import RunnableConfig

from agent.risk import GateAction, GateDecision, gate
from agent.state import TicketState
from agent.tools.mcp_caller import run_identity_from_state
from common.logging import get_logger
from policy import PolicyVerdict
from policy.sops.registry import default_sop_registry

NAME = "risk_gate"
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


async def risk_gate(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    decisions = [decide(a, state) for a in state.get("proposed_actions") or []]
    reason = review_reason(decisions)
    update: dict[str, Any] = {"path": [NAME]}
    if reason is not None:
        update["review_reason"] = reason
    _log.info(
        "risk_gate",
        ticket_id=state["ticket_id"],
        actions=len(decisions),
        outcomes=sorted({d.outcome for d in decisions}),
        review_reason=reason,
    )
    return update


__all__ = [
    "ACTION_BLOCKED",
    "ACTION_PROPOSED",
    "ESCALATION_REQUIRED",
    "NAME",
    "decide",
    "review_reason",
    "risk_gate",
]
