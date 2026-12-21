# ruff: noqa: PT018
"""The default rule of actions without a policy (M5.2 part 2b).

Owner ruling 2026-12-19 (changelog v1.1.16): "the three policy-less actions use commerce-mcp's
default rule" - `send_document`, `create_rma`, `update_contact`. commerce-mcp
(`commerce_mcp.writes.DEFAULT_APPROVERS`): "R2 tools without a policy always need a
supervisor's approval". The agent mirrors it (decision of the orchestrator): such an action goes
to approval with approvers {supervisor}, never `auto`, whatever the autonomy level.

Interface fixed for the implementer, module `agent.risk`:
- `POLICYLESS_ACTIONS: frozenset[str]` = {send_document, create_rma, update_contact} (equal to
  `policy.sops.registry.POLICYLESS_ACTIONS`);
- `gate(...)` unchanged in signature. With `verdict=None` and `action.action_type` in
  `POLICYLESS_ACTIONS` the precedence of the module docstring stays, except rule 5: after R0, R4,
  sanctions and unverified sender (which still escalate or block), the outcome is `approval`
  with approvers {supervisor} (plus flag-added ones) and the reason `no_policy_default_approval`.
  Any other action with `verdict=None` is still blocked (`no_verdict`).
"""

from __future__ import annotations

import importlib
from typing import Any, Literal, cast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent.risk import GateAction, GateDecision, gate

POLICYLESS = ("send_document", "create_rma", "update_contact")
TIER_OF = {"send_document": "R1", "create_rma": "R2", "update_contact": "R2"}
Level = Literal["L0", "L1", "L2", "L3"]


def go(
    action_type: str,
    *,
    autonomy: str = "L0",
    flags: frozenset[str] = frozenset(),
    verified: bool = True,
    budget: bool = False,
    tier: str | None = None,
) -> GateDecision:
    action = GateAction(
        action_type=action_type,
        tier=cast(Any, tier or TIER_OF.get(action_type, "R2")),
    )
    return gate(
        action,
        verdict=None,
        autonomy=cast(Level, autonomy),
        flags=flags,
        sender_verified=verified,
        budget_exceeded=budget,
    )


def test_the_policyless_actions_are_the_three_of_the_ruling() -> None:
    mine = importlib.import_module("agent.risk").POLICYLESS_ACTIONS
    theirs = importlib.import_module("policy.sops.registry").POLICYLESS_ACTIONS
    assert mine == frozenset(POLICYLESS)
    assert frozenset(theirs) == mine


@pytest.mark.parametrize("action_type", POLICYLESS)
@pytest.mark.parametrize("autonomy", ["L0", "L1", "L2", "L3"])
def test_a_policyless_action_needs_a_supervisor_at_every_level(
    action_type: str, autonomy: str
) -> None:
    if action_type == "send_document" and autonomy in ("L2", "L3"):
        # M6.3 (features/05 "Issued documents are sent automatically at autonomy L2"): the one
        # exception to "never auto", pinned in tests/unit/agent/test_m63_gate_send_document.py
        assert go(action_type, autonomy=autonomy).outcome == "auto"
        return
    d = go(action_type, autonomy=autonomy)
    assert d.outcome == "approval"  # never auto (send_document only below L2: see M6.3)
    assert d.approvers == {"supervisor"}
    assert "no_policy_default_approval" in d.reasons


@pytest.mark.parametrize("action_type", ["cancel_order", "request_order_change", "issue_refund"])
def test_an_action_with_a_policy_but_no_verdict_is_still_blocked(action_type: str) -> None:
    d = go(action_type, autonomy="L3", tier="R2")
    assert d.outcome == "block" and d.reasons == ("no_verdict",)


@pytest.mark.parametrize("action_type", POLICYLESS)
def test_the_stricter_rules_still_come_first(action_type: str) -> None:
    assert go(action_type, verified=False).outcome == "block"
    assert go(action_type, flags=frozenset({"unverified_sender"})).outcome == "block"
    assert go(action_type, flags=frozenset({"sanctions_hit"})).outcome == "escalate"
    assert go(action_type, tier="R4").outcome == "escalate"
    assert go(action_type, tier="R0").outcome == "auto"  # a read is a read


@pytest.mark.parametrize("action_type", POLICYLESS)
def test_flags_only_add_approvers_to_the_default(action_type: str) -> None:
    d = go(action_type, flags=frozenset({"injection_suspected"}))
    assert d.outcome == "approval" and "supervisor" in d.approvers


@settings(max_examples=120, deadline=None)
@given(
    action_type=st.sampled_from(POLICYLESS),
    autonomy=st.sampled_from(["L0", "L1", "L2", "L3"]),
    flags=st.frozensets(
        st.sampled_from(
            ["injection_suspected", "cross_account_reference", "tool_not_allowed", "vip"]
        )
    ),
    budget=st.booleans(),
)
def test_a_verified_policyless_write_is_never_auto(
    action_type: str, autonomy: str, flags: frozenset[str], budget: bool
) -> None:
    d = go(action_type, autonomy=autonomy, flags=flags, budget=budget)
    if (
        action_type == "send_document"
        and autonomy in ("L2", "L3")
        and not flags
        & {
            "injection_suspected",
            "cross_account_reference",
        }
        and not budget
    ):
        assert d.outcome == "auto"  # M6.3: the one exception (test_m63_gate_send_document.py)
        return
    assert d.outcome == "approval"
    assert "supervisor" in d.approvers
    assert d.approvers <= {"supervisor", "finance", "compliance"}
