"""The risk gate (plan 4.4), re-exported from `policy.gate` (moved there in M5.4b, m5b-plan
§3.3 N-R2-3, so the API can recompute approvers without importing `packages/agent`).

Constitution I: "An LLM never decides whether an action is allowed." This module imports no
model code; the gate itself is a pure, total function of deterministic inputs.
"""

from policy.gate import (
    DEFAULT_APPROVER,
    FLAG_APPROVERS,
    FORCING_FLAGS,
    GATE_APPROVERS,
    KEY_ROLES,
    NO_POLICY_DEFAULT_APPROVAL,
    POLICYLESS_ACTIONS,
    Autonomy,
    GateAction,
    GateDecision,
    Outcome,
    Tier,
    approvers_for,
    gate,
)

__all__ = [
    "DEFAULT_APPROVER",
    "FLAG_APPROVERS",
    "FORCING_FLAGS",
    "GATE_APPROVERS",
    "KEY_ROLES",
    "NO_POLICY_DEFAULT_APPROVAL",
    "POLICYLESS_ACTIONS",
    "Autonomy",
    "GateAction",
    "GateDecision",
    "Outcome",
    "Tier",
    "approvers_for",
    "gate",
]
