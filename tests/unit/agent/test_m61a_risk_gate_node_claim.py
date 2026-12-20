# ruff: noqa: PT018
"""M6.1a (C-2): `risk_gate.decide` (the node's per-action decision) under rule 7.

Same fixtures as `test_m54f_autonomy_for`: a claims run whose SOP verdict is set per test and an
autonomy injected through `autonomy_for`. Owner ruling 2026-12-20: at L2/L3 a `create_claim` with a
`needs_approval` verdict is `auto` (the router then sends an all-auto R1 run to
`execute_actions`); at L0/L1 it still needs its own approval; no other action changes.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_m54f_autonomy_for import action_of, risk_gate, state_for  # type: ignore[import-not-found]

from agent.graph import route_after_risk_gate


@pytest.mark.parametrize("level", ["L2", "L3"])
def test_a_new_claim_is_auto_in_the_band_on_a_needs_approval_verdict(level: str) -> None:
    got = risk_gate.decide(
        action_of("R1"), state_for(decision="needs_approval"), autonomy_for=lambda _i: level
    )
    assert got.outcome == "auto" and got.reasons == ("autonomy_band",)
    assert got.approvers == frozenset()


@pytest.mark.parametrize("level", ["L0", "L1"])
def test_a_new_claim_below_the_band_still_parks_for_its_own_approval(level: str) -> None:
    got = risk_gate.decide(
        action_of("R1"), state_for(decision="needs_approval"), autonomy_for=lambda _i: level
    )
    assert got.outcome == "approval" and got.approvers == frozenset({"supervisor"})
    assert got.reasons == ("verdict_needs_approval", "below_autonomy_band")


@pytest.mark.parametrize("tier", ["R2", "R3"])
def test_the_money_action_still_waits_at_l3_on_the_same_verdict(tier: str) -> None:
    got = risk_gate.decide(
        action_of(tier), state_for(decision="needs_approval"), autonomy_for=lambda _i: "L3"
    )
    assert got.outcome == "approval" and got.approvers == frozenset({"supervisor"})


@pytest.mark.parametrize("decision", ["reject", "needs_info", "escalate"])
def test_reject_needs_info_and_escalate_verdicts_are_unchanged_for_a_claim(decision: str) -> None:
    got = risk_gate.decide(
        action_of("R1"), state_for(decision=decision), autonomy_for=lambda _i: "L3"
    )
    assert got.outcome == ("escalate" if decision == "escalate" else "block")


@pytest.mark.parametrize("flag", ["injection_suspected", "cross_account_reference"])
def test_a_forcing_flag_still_forces_the_claims_approval_at_l3(flag: str) -> None:
    got = risk_gate.decide(
        action_of("R1"),
        state_for(decision="needs_approval", flags=frozenset({flag})),
        autonomy_for=lambda _i: "L3",
    )
    assert got.outcome == "approval"


def test_an_unverified_sender_still_blocks_a_claim_at_l3() -> None:
    got = risk_gate.decide(
        action_of("R1"),
        state_for(decision="needs_approval", verified=False),
        autonomy_for=lambda _i: "L3",
    )
    assert got.outcome == "block"


def test_the_router_executes_a_run_whose_only_action_is_the_auto_claim() -> None:
    claim: dict[str, Any] = action_of("R1")
    state: dict[str, Any] = {
        "graph_version": "1.2",
        "proposed_actions": [claim],
        "gate_decisions": [{"outcome": "auto", "approvers": [], "reasons": ["autonomy_band"]}],
        "review_reason": None,
    }
    assert route_after_risk_gate(state) == "execute_actions"  # type: ignore[arg-type]
