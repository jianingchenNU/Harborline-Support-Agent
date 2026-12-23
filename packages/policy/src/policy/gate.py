"""The risk gate (plan 4.4): a pure, total function of deterministic inputs.

Lives in `packages/policy` since M5.4b (m5b-plan §3.3, N-R2-3): the worker's `risk_gate` node
and the API's approver recomputation use the same function, and `apps/api` never imports
`packages/agent`. `agent.risk` re-exports these names unchanged.

Constitution I: "An LLM never decides whether an action is allowed." The gate takes no model
output; this module imports nothing from `agent`, langchain, langgraph, anthropic or openai.
Constitution II: "the engine's verdict is authoritative" — `reject`, `needs_info` and a missing
verdict (an SOP with `policy_id: none`, changelog v1.1.15) block a write, except an action the
engine has no policy for, which a supervisor must approve (rule 5).
Constitution III: "The graph's risk gate is the first line; the MCP tool server is the last."
Constitution IX: "Unverified senders get no account data" — and no actions.
FR-ESC-01: R4 actions and sanctions hits go to Compliance (`escalate`).
Changelog v1.1.3 (Q3): "Risk flags only add approvers, never replace them."

Precedence (first match wins):
  1. R0 (read-only)                                   -> auto, no approvers
  2. R4                                               -> escalate (compliance)
  3. flag `sanctions_hit`                             -> escalate (compliance)
  4. sender not verified or flag `unverified_sender`  -> block
  5. verdict None and a `POLICYLESS_ACTIONS` action   -> approval; approvers = {supervisor} |
     flag-added approvers, reason `no_policy_default_approval` (owner ruling 2026-12-19,
     changelog v1.1.16: "the three policy-less actions use commerce-mcp's default rule",
     `commerce_mcp.writes.DEFAULT_APPROVERS`); except (owner ruling 2026-12-21, m6-plan "Owner
     ruling on the open conflict (M6.3, send_document)": "send_document follows the spec")
     `send_document` (R1) at L2 or L3 with the recipient a verified contact of the ticket's
     buyer and the document issued (both taken by code from typed tool results:
     `recipient_verified`, `document_issued`), no forcing flag and no budget breach -> auto,
     reason `autonomy_band`. `create_rma` and `update_contact` always need a supervisor.
     verdict None (any other action) / reject / needs_info -> block
  6. verdict escalate                                 -> escalate (compliance)
  7. auto band: (L2 or L3, R1) or (L3, R2/R3), verdict auto_approve (for `create_claim`
     only: auto_approve or needs_approval), none of the forcing flags, budget not exceeded
                                                      -> auto, no approvers
     (owner ruling C-2, 2026-12-20: "Risk gate rule 7, for create_claim only: the verdict
     condition becomes 'auto_approve or needs_approval'; tier band, forcing flags and budget
     stay as they are… Below the band (L0, L1) create_claim still needs its own approval…
     reject, needs_info and escalate verdicts are unchanged." Keyed on the action type, not on
     its tier.)
  8. otherwise -> approval; approvers = verdict approvers | flag-added approvers, never empty
     (supervisor when nothing else is named).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

from policy.engine import PolicyVerdict
from policy.sops.registry import POLICYLESS_ACTIONS as POLICYLESS_ACTIONS  # re-exported

Tier = Literal["R0", "R1", "R2", "R3", "R4"]
Autonomy = Literal["L0", "L1", "L2", "L3"]
Outcome = Literal["auto", "approval", "escalate", "block"]
# The only approver roles a decision may name (an unknown name fails validation: fail closed).
GATE_APPROVERS: frozenset[str] = frozenset({"supervisor", "finance", "compliance"})

# Plan 4.4: any of these forces `approval` or `block` for writes.
FORCING_FLAGS: frozenset[str] = frozenset(
    {"injection_suspected", "sanctions_hit", "cross_account_reference", "unverified_sender"}
)
# Approvers a flag adds on top of the verdict's (Q3: flags only add).
FLAG_APPROVERS: dict[str, frozenset[str]] = {
    "injection_suspected": frozenset({"supervisor"}),
    "cross_account_reference": frozenset({"supervisor"}),
}
DEFAULT_APPROVER = "supervisor"
# Rule 7 (owner ruling C-2, 2026-12-20): the only action a `needs_approval` verdict lets into the
# auto band. Keyed on the action type, never on a tier.
BAND_ON_NEEDS_APPROVAL: frozenset[str] = frozenset({"create_claim"})
NO_POLICY_DEFAULT_APPROVAL = "no_policy_default_approval"
# Rule 5 exception (owner ruling 2026-12-21; spec §5 shipping_docs_request R1 default L2, US-14,
# features/05 "Issued documents are sent automatically at autonomy L2"): the one policy-less
# action that runs without an approval in the R1 band, under code-checked conditions.
AUTO_POLICYLESS: frozenset[str] = frozenset({"send_document"})
_ESCALATE_TO: frozenset[str] = frozenset({"compliance"})


class GateAction(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    action_type: str
    tier: Tier
    entity_type: str | None = None
    entity_id: str | None = None
    amount_minor: int | None = None
    currency: str | None = None


class GateDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: Outcome
    approvers: frozenset[str]
    reasons: tuple[str, ...]

    @field_validator("approvers")
    @classmethod
    def _known_roles(cls, value: frozenset[str]) -> frozenset[str]:
        unknown = sorted(value - GATE_APPROVERS)
        if unknown:
            raise ValueError(f"unknown approver(s): {', '.join(unknown)}")
        return value


def _flag_approvers(flags: frozenset[str]) -> set[str]:
    approvers: set[str] = set()
    for f in sorted(flags):
        approvers |= FLAG_APPROVERS.get(f, frozenset())
    return approvers


def _default_approval(flags: frozenset[str], *, budget_exceeded: bool) -> GateDecision:
    """An action the engine has no policy for: a supervisor approves (flags only add)."""
    reasons = [NO_POLICY_DEFAULT_APPROVAL, *(f"flag:{f}" for f in sorted(flags & FORCING_FLAGS))]
    if budget_exceeded:
        reasons.append("budget_exceeded")
    approvers = {DEFAULT_APPROVER} | _flag_approvers(flags)
    return GateDecision(outcome="approval", approvers=frozenset(approvers), reasons=tuple(reasons))


def gate(
    action: GateAction,
    *,
    verdict: PolicyVerdict | None,
    autonomy: Autonomy,
    flags: frozenset[str],
    sender_verified: bool,
    budget_exceeded: bool,
    recipient_verified: bool = False,
    document_issued: bool = False,
) -> GateDecision:
    """Decide what happens to one proposed action. Pure and total (see module docstring).
    `recipient_verified` / `document_issued` (rule 5 exception, `send_document` only): the
    recipient is a verified contact of the ticket's buyer and the document is issued, both
    established by code from typed tool results; they default to False (fail closed)."""
    if action.tier == "R0":
        return GateDecision(outcome="auto", approvers=frozenset(), reasons=("tier_r0",))
    if action.tier == "R4":
        return GateDecision(outcome="escalate", approvers=_ESCALATE_TO, reasons=("tier_r4",))
    if "sanctions_hit" in flags:
        return GateDecision(outcome="escalate", approvers=_ESCALATE_TO, reasons=("sanctions_hit",))
    if not sender_verified or "unverified_sender" in flags:
        return GateDecision(outcome="block", approvers=frozenset(), reasons=("unverified_sender",))
    if verdict is None:
        if action.action_type in POLICYLESS_ACTIONS:
            if (
                action.action_type in AUTO_POLICYLESS
                and action.tier == "R1"
                and autonomy in ("L2", "L3")
                and recipient_verified
                and document_issued
                and not flags & FORCING_FLAGS
                and not budget_exceeded
            ):
                return GateDecision(
                    outcome="auto", approvers=frozenset(), reasons=("autonomy_band",)
                )
            return _default_approval(flags, budget_exceeded=budget_exceeded)
        return GateDecision(outcome="block", approvers=frozenset(), reasons=("no_verdict",))
    if verdict.decision in ("reject", "needs_info"):
        reason = f"verdict_{verdict.decision}"
        return GateDecision(outcome="block", approvers=frozenset(), reasons=(reason,))
    if verdict.decision == "escalate":
        return GateDecision(
            outcome="escalate", approvers=_ESCALATE_TO, reasons=("verdict_escalate",)
        )

    forcing = sorted(flags & FORCING_FLAGS)
    in_band = (action.tier == "R1" and autonomy in ("L2", "L3")) or (
        action.tier in ("R2", "R3") and autonomy == "L3"
    )
    band_verdict = verdict.decision == "auto_approve" or (
        action.action_type in BAND_ON_NEEDS_APPROVAL and verdict.decision == "needs_approval"
    )
    if in_band and band_verdict and not forcing and not budget_exceeded:
        return GateDecision(outcome="auto", approvers=frozenset(), reasons=("autonomy_band",))

    reasons: list[str] = []
    if verdict.decision == "needs_approval":
        reasons.append("verdict_needs_approval")
    if not in_band:
        reasons.append("below_autonomy_band")
    reasons += [f"flag:{f}" for f in forcing]
    if budget_exceeded:
        reasons.append("budget_exceeded")
    approvers: set[str] = set(verdict.approvers) | _flag_approvers(flags)
    if not approvers:
        approvers.add(DEFAULT_APPROVER)
    return GateDecision(outcome="approval", approvers=frozenset(approvers), reasons=tuple(reasons))


# Approver roles that give an approval key (the gate may also name `compliance`, which escalates).
KEY_ROLES: frozenset[str] = frozenset({"supervisor", "finance"})


def approvers_for(
    action: GateAction, *, verdict: PolicyVerdict | None, flags: frozenset[str]
) -> frozenset[str]:
    """The key roles an approval of `action` needs (m5b-plan §3.3 S11): the gate's approvers at
    autonomy L0 (never auto) for a verified sender, restricted to {supervisor, finance}; empty
    when the gate does not ask for an approval (block or escalate decide elsewhere)."""
    decision = gate(
        action,
        verdict=verdict,
        autonomy="L0",
        flags=flags,
        sender_verified=True,
        budget_exceeded=False,
    )
    if decision.outcome != "approval":
        return frozenset()
    return decision.approvers & KEY_ROLES


__all__ = [
    "AUTO_POLICYLESS",
    "BAND_ON_NEEDS_APPROVAL",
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
