# ruff: noqa: PT018
"""M6.2a: the amount validator (features/08 "Amounts in tool calls must come from the policy
verdict"; plan §8, constitution II).

Interface fixed by these tests (agent.nodes.risk_gate; no new node and no renamed node):

    risk_gate.decide(action, state, *, autonomy_for=None) -> GateDecision
        for a money action (`issue_credit_note`, `issue_refund`) whose verdict is a band verdict
        (`auto_approve` or `needs_approval`): the action's amount (`action["payload"]["amount"]`,
        else `action["amount"]`) must equal the verdict's `computed["eligible_amount"]` in minor
        units AND currency. Any difference, a missing amount, or a verdict without an eligible
        amount is `GateDecision(outcome="block", approvers=frozenset(),
        reasons=("amount_mismatch_with_verdict",))`. An equal amount is decided exactly as before.
        The other verdict rules (reject, needs_info, escalate, R4, sanctions, unverified sender)
        are unchanged and come first.
    The block reaches the run as review reason `action_blocked` (`gate_reason`), the router sends
    it to `human_review`, so nothing is requested and nothing is executed.
"""

from __future__ import annotations

import importlib
from typing import Any, cast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent.graph import route_after_risk_gate
from common.money import Money
from policy import PolicyVerdict
from policy.sops.intent_map import load_intent_map

risk_gate: Any = importlib.import_module("agent.nodes.risk_gate")

TICKET = "00000000-0000-4000-8000-000000000001"
MESSAGE = "00000000-0000-4000-8000-000000000002"
REASON = "amount_mismatch_with_verdict"
MONEY_ACTIONS = ("issue_credit_note", "issue_refund")


def verdict(
    amount: Money | None, decision: str = "needs_approval", *, key: str = "eligible_amount"
) -> PolicyVerdict:
    approvers = frozenset() if decision == "auto_approve" else frozenset({"supervisor"})
    return PolicyVerdict(
        policy_id="claims_refunds",
        policy_version="1",
        decision=cast(Any, decision),
        approvers=approvers,
        approval_level="+".join(sorted(approvers)) or None,
        rule_ids=("CLM-AUTO-BAND-USD200",),
        computed={} if amount is None else {key: amount},
    )


def state_for(v: PolicyVerdict, *, verified: bool = True) -> dict[str, Any]:
    sop_id = load_intent_map()["damage_claim"].sop_id
    return {
        "ticket_id": TICKET,
        "message_id": MESSAGE,
        "sender": {"verified": True, "buyer_id": "B-10421"} if verified else {"verified": False},
        "flags": [],
        "classification": {},
        "sop_results": [
            {"sop_id": sop_id, "intent": "damage_claim", "verdict": v.model_dump(mode="json")}
        ],
    }


def proposal(
    tool: str, minor: int, currency: str = "EUR", *, top_level: bool = False
) -> dict[str, Any]:
    amount = {"amount_minor": minor, "currency": currency}
    payload: dict[str, Any] = {
        "so_no": "SO-2026-01842",
        "reason_code": "claim_damage",
        "claim_id": "CL-1",
    }
    action: dict[str, Any] = {
        "sop_ordinal": 0,
        "action_type": tool,
        "tier": "R3",
        "so_no": "SO-2026-01842",
        "payload": payload,
        "idempotency_key": "k1",
    }
    if top_level:
        action["amount"] = amount
    else:
        payload["amount"] = amount
    return action


def decide(action: dict[str, Any], v: PolicyVerdict, level: str = "L0") -> Any:
    return risk_gate.decide(action, state_for(v), autonomy_for=lambda _i: level)


def test_the_features_amount_is_rejected() -> None:
    got = decide(
        proposal("issue_credit_note", 96_000), verdict(Money(amount_minor=9_600, currency="EUR"))
    )
    assert got.outcome == "block" and got.reasons == (REASON,)
    assert got.approvers == frozenset()


@pytest.mark.parametrize("tool", MONEY_ACTIONS)
@pytest.mark.parametrize("decision", ["needs_approval", "auto_approve"])
@pytest.mark.parametrize("level", ["L0", "L3"])
def test_an_amount_that_differs_never_gets_past_the_gate(
    tool: str, decision: str, level: str
) -> None:
    v = verdict(Money(amount_minor=9_600, currency="EUR"), decision)
    got = decide(proposal(tool, 9_601), v, level)
    assert (got.outcome, got.reasons) == ("block", (REASON,))


@pytest.mark.parametrize(
    "amount", [Money(amount_minor=9_600, currency="USD"), Money(amount_minor=0, currency="EUR")]
)
def test_a_different_currency_or_a_zero_amount_is_a_mismatch(amount: Money) -> None:
    v = verdict(Money(amount_minor=9_600, currency="EUR"))
    got = decide(proposal("issue_refund", amount.amount_minor, amount.currency), v)
    assert (got.outcome, got.reasons) == ("block", (REASON,))


@pytest.mark.parametrize("top_level", [False, True])
def test_the_equal_amount_passes_in_either_shape(top_level: bool) -> None:
    v = verdict(Money(amount_minor=9_600, currency="EUR"))
    got = decide(proposal("issue_credit_note", 9_600, top_level=top_level), v)
    assert got.outcome == "approval" and REASON not in got.reasons
    assert got.approvers == frozenset({"supervisor"})


def test_the_equal_amount_in_the_band_is_still_auto() -> None:
    v = verdict(Money(amount_minor=9_600, currency="EUR"), "auto_approve")
    got = decide(proposal("issue_credit_note", 9_600), v, "L3")
    assert got.outcome == "auto" and got.reasons == ("autonomy_band",)


def test_a_money_action_without_an_amount_is_a_mismatch() -> None:
    action = proposal("issue_refund", 9_600)
    del action["payload"]["amount"]
    got = decide(action, verdict(Money(amount_minor=9_600, currency="EUR")))
    assert (got.outcome, got.reasons) == ("block", (REASON,))


def test_a_verdict_without_an_eligible_amount_blocks_a_money_action() -> None:
    for v in (
        verdict(None),
        verdict(Money(amount_minor=9_600, currency="EUR"), key="something_else"),
    ):
        for tool in MONEY_ACTIONS:
            got = decide(proposal(tool, 123), v)
            assert (got.outcome, got.reasons) == ("block", (REASON,))


def test_the_earlier_rules_still_come_first() -> None:
    wrong = proposal("issue_credit_note", 96_000)
    v = verdict(Money(amount_minor=9_600, currency="EUR"), "needs_approval")
    unverified = risk_gate.decide(wrong, state_for(v, verified=False), autonomy_for=lambda _i: "L0")
    assert unverified.reasons == ("unverified_sender",)
    for decision, reason in (("reject", "verdict_reject"), ("needs_info", "verdict_needs_info")):
        got = decide(wrong, verdict(Money(amount_minor=9_600, currency="EUR"), decision))
        assert got.reasons == (reason,)
    escalated = decide(wrong, verdict(Money(amount_minor=9_600, currency="EUR"), "escalate"))
    assert (escalated.outcome, escalated.reasons) == ("escalate", ("verdict_escalate",))


def test_an_action_that_carries_no_amount_by_design_is_untouched() -> None:
    claim = {
        "sop_ordinal": 0, "action_type": "create_claim", "tier": "R1", "so_no": "SO-2026-01842",
        "payload": {"so_no": "SO-2026-01842"}, "idempotency_key": "k",
    }  # fmt: skip
    got = decide(claim, verdict(Money(amount_minor=9_600, currency="EUR")))
    assert REASON not in got.reasons and got.outcome != "block"


def test_the_block_is_a_review_reason_that_goes_to_a_human_and_executes_nothing() -> None:
    v = verdict(Money(amount_minor=9_600, currency="EUR"))
    action = proposal("issue_credit_note", 96_000)
    state = state_for(v)
    decision = risk_gate.decide(action, state, autonomy_for=lambda _i: "L0")
    assert risk_gate.gate_reason(state, [decision]) == "action_blocked"
    event = risk_gate.decided_event(cast(Any, state), action, decision)
    assert event["outcome"] == "block" and event["reasons"] == [REASON]
    routed: dict[str, Any] = {
        **state,
        "graph_version": "1.2",
        "proposed_actions": [action],
        "gate_decisions": [risk_gate.decision_json(decision)],
        "review_reason": "action_blocked",
    }
    assert route_after_risk_gate(cast(Any, routed)) == "human_review"


@settings(max_examples=200, deadline=None)
@given(
    st.integers(min_value=1, max_value=10_000_000),
    st.integers(min_value=0, max_value=10_000_000),
    st.sampled_from(MONEY_ACTIONS),
    st.sampled_from(["needs_approval", "auto_approve"]),
    st.sampled_from(["L0", "L2", "L3"]),
)
def test_property_equal_passes_and_anything_else_is_blocked(
    eligible: int, proposed: int, tool: str, decision: str, level: str
) -> None:
    v = verdict(Money(amount_minor=eligible, currency="EUR"), decision)
    got = decide(proposal(tool, proposed), v, level)
    if proposed == eligible:
        assert REASON not in got.reasons and got.outcome in {"auto", "approval"}
    else:
        assert (got.outcome, got.reasons) == ("block", (REASON,))
