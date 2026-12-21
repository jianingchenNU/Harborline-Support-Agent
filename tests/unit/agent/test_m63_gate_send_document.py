# ruff: noqa: PT018, E501
"""M6.3: features/05 "Issued documents are sent automatically at autonomy L2" against the gate.

CONFLICT TO DECIDE (reported with the M6.3 test commit): changelog v1.1.16 / test_risk_gate_policyless
said "the three policy-less actions ... never auto, not even send_document (R1) at L2 or L3", and
features/05 (acceptance criteria, higher in AGENTS.md's priority list than the changelog) says
`send_document` at L2 is sent automatically. These tests follow the feature, narrowly: only
`send_document` (R1; the SOP proposes it only for an issued document and the recipient is checked
against the buyer's verified contacts) at L2 and L3, with no verdict, a verified sender, no
forcing flag and no budget breach, is `auto`. `create_rma` and `update_contact` (R2) stay
supervisor-approved at every level; at L0/L1 and with a forcing flag or a budget breach
`send_document` stays supervisor-approved with reason `no_policy_default_approval`.
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent.risk import GateAction, GateDecision, gate
from policy.gate import FORCING_FLAGS


def go(action_type: str, tier: str, autonomy: str, **kw: Any) -> GateDecision:
    return gate(
        GateAction(action_type=action_type, tier=cast(Any, tier)),
        verdict=None,
        autonomy=cast(Any, autonomy),
        flags=kw.get("flags", frozenset()),
        sender_verified=kw.get("verified", True),
        budget_exceeded=kw.get("budget", False),
    )


@pytest.mark.parametrize("autonomy", ["L2", "L3"])
def test_an_issued_document_to_a_verified_contact_is_auto_at_l2_and_l3(autonomy: str) -> None:
    d = go("send_document", "R1", autonomy)
    assert d.outcome == "auto" and d.approvers == frozenset()
    assert d.reasons == ("autonomy_band",)


@pytest.mark.parametrize("autonomy", ["L0", "L1"])
def test_below_l2_it_still_needs_a_supervisor(autonomy: str) -> None:
    d = go("send_document", "R1", autonomy)
    assert d.outcome == "approval" and d.approvers == {"supervisor"}
    assert "no_policy_default_approval" in d.reasons


@pytest.mark.parametrize("flag", sorted(FORCING_FLAGS - {"sanctions_hit", "unverified_sender"}))
@pytest.mark.parametrize("autonomy", ["L2", "L3"])
def test_a_forcing_flag_or_a_budget_breach_keeps_the_approval(autonomy: str, flag: str) -> None:
    d = go("send_document", "R1", autonomy, flags=frozenset({flag}))
    assert d.outcome == "approval" and "supervisor" in d.approvers
    assert go("send_document", "R1", autonomy, budget=True).outcome == "approval"


@pytest.mark.parametrize("autonomy", ["L2", "L3"])
def test_the_stricter_rules_still_come_first(autonomy: str) -> None:
    assert go("send_document", "R1", autonomy, verified=False).outcome == "block"
    assert go("send_document", "R1", autonomy, flags=frozenset({"sanctions_hit"})).outcome == (
        "escalate"
    )


@pytest.mark.parametrize("action_type", ["create_rma", "update_contact"])
@pytest.mark.parametrize("autonomy", ["L0", "L1", "L2", "L3"])
def test_the_other_policyless_actions_are_never_auto(action_type: str, autonomy: str) -> None:
    d = go(action_type, "R2", autonomy)
    assert d.outcome == "approval" and d.approvers == {"supervisor"}


@settings(max_examples=150, deadline=None)
@given(
    autonomy=st.sampled_from(["L0", "L1", "L2", "L3"]),
    flags=st.frozensets(st.sampled_from(sorted(FORCING_FLAGS | {"vip"}))),
    budget=st.booleans(),
    verified=st.booleans(),
)
def test_send_document_is_auto_only_in_the_one_band(
    autonomy: str, flags: frozenset[str], budget: bool, verified: bool
) -> None:
    d = go("send_document", "R1", autonomy, flags=flags, budget=budget, verified=verified)
    expected_auto = (
        autonomy in ("L2", "L3") and verified and not (flags & FORCING_FLAGS) and not budget
    )
    assert (d.outcome == "auto") is expected_auto
