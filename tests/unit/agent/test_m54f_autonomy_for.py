# ruff: noqa: PT018
"""M5.4f: the per-intent autonomy reaches the risk gate (m5b-plan 4.8, 1.2).

Owner rule (scenario binding, changelog v1.1.15): no step of a bound scenario passes by a
placeholder; m5b-plan 1.2: "intent `damage_claim` has autonomy L3" is "an autonomy override
injected through `GraphDeps.autonomy_for` (4.8), not a registry edit"; 4.8: "`GraphDeps.
autonomy_for(intent) -> Autonomy` (default: the SOP registry's `default_autonomy`); `risk_gate`
reads it instead of `spec.default_autonomy`".

Interfaces fixed by these tests (the implementer may not assume others):

    GraphDeps.autonomy_for: Callable[[str], Autonomy] | None = None   # dataclass field, optional
        None (or omitted): the SOP registry's default_autonomy of the SOP of the intent
    agent.nodes.risk_gate.decide(action, state, *, autonomy_for=None) -> GateDecision
        the autonomy of an action is autonomy_for(sop_results[action["sop_ordinal"]]["intent"]);
        `risk_gate` (the node) passes `run_context(config).deps.autonomy_for`.
        A level that is not L0..L3, or an `autonomy_for` that raises: fail closed (never `auto`).

The gate rules themselves (policy.gate) are unchanged: auto only at L2 for R1, L3 for R2/R3 with an
`auto_approve` verdict and no forcing flag; a verified sender; R4, sanctions, rejects dominate.
"""

from __future__ import annotations

import dataclasses
import importlib
from typing import Any, cast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent.deps import GraphDeps
from agent.risk import FORCING_FLAGS, GateAction, GateDecision, gate
from common.money import Money
from policy import PolicyVerdict
from policy.sops.intent_map import load_intent_map
from policy.sops.registry import default_sop_registry

risk_gate: Any = importlib.import_module("agent.nodes.risk_gate")

TICKET = "00000000-0000-4000-8000-000000000001"
MESSAGE = "00000000-0000-4000-8000-000000000002"
LEVELS = ("L0", "L1", "L2", "L3")
TIERS = ("R1", "R2", "R3", "R4")
TOOL_OF = {"R1": "create_claim", "R2": "cancel_order", "R3": "issue_credit_note", "R4": "x"}
INTENT = "damage_claim"  # SOP-CLM-01, registry default L0


def registry_default(intent: str) -> str:
    sop_id = load_intent_map()[intent].sop_id
    return str(default_sop_registry().get(sop_id).default_autonomy)


def verdict(decision: str = "auto_approve") -> PolicyVerdict:
    approvers = frozenset() if decision == "auto_approve" else frozenset({"supervisor"})
    return PolicyVerdict(
        policy_id="claims_refunds",
        policy_version="1",
        decision=cast(Any, decision),
        approvers=approvers,
        approval_level="+".join(sorted(approvers)) or None,
        rule_ids=("CLM-AUTO-BAND-USD200",),
        # M6.2a: a money action must equal the verdict's eligible amount; action_of() carries 50.00
        computed={"eligible_amount": Money(amount_minor=5000, currency="EUR")},
    )


def state_for(
    *,
    intent: str = INTENT,
    decision: str = "auto_approve",
    verified: bool = True,
    flags: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    sop_id = load_intent_map()[intent].sop_id
    return {
        "ticket_id": TICKET,
        "message_id": MESSAGE,
        "sender": {"verified": True, "buyer_id": "B-10421"} if verified else {"verified": False},
        "flags": sorted(flags),
        "classification": {},
        "sop_results": [
            {
                "sop_id": sop_id,
                "intent": intent,
                "verdict": verdict(decision).model_dump(mode="json"),
            }
        ],
    }


def action_of(tier: str = "R3") -> dict[str, Any]:
    return {
        "sop_ordinal": 0,
        "action_type": TOOL_OF[tier],
        "tier": tier,
        "so_no": "SO-2026-01842",
        "amount": {"amount_minor": 5000, "currency": "EUR"},
        "idempotency_key": "k1",
    }


# --- (1) the field and the fallback -------------------------------------------------------------
def test_graph_deps_has_an_optional_autonomy_for_field() -> None:
    fields = {f.name: f for f in dataclasses.fields(GraphDeps)}
    assert "autonomy_for" in fields, "m5b-plan 4.8: GraphDeps.autonomy_for was not built"
    f = fields["autonomy_for"]
    assert f.default is not dataclasses.MISSING or f.default_factory is not dataclasses.MISSING


@pytest.mark.parametrize("tier", ["R1", "R3"])
def test_without_an_override_the_registry_default_decides(tier: str) -> None:
    got = risk_gate.decide(action_of(tier), state_for())
    want = gate(
        GateAction(action_type=TOOL_OF[tier], tier=cast(Any, tier)),
        verdict=verdict(),
        autonomy=cast(Any, registry_default(INTENT)),
        flags=frozenset(),
        sender_verified=True,
        budget_exceeded=False,
    )
    assert registry_default(INTENT) == "L0"
    assert got == want and got.outcome == "approval"


def test_an_override_of_none_is_the_registry_default() -> None:
    assert risk_gate.decide(action_of("R3"), state_for(), autonomy_for=None).outcome == "approval"


# --- (1) the override is what the gate uses -----------------------------------------------------
def test_the_override_is_asked_for_the_intent_of_the_actions_sop() -> None:
    asked: list[str] = []

    def autonomy_for(intent: str) -> str:
        asked.append(intent)
        return "L3"

    risk_gate.decide(action_of("R3"), state_for(), autonomy_for=autonomy_for)
    assert asked == [INTENT]


@pytest.mark.parametrize("tier", ["R1", "R2", "R3"])
def test_l3_for_the_intent_makes_an_auto_approve_verdict_auto(tier: str) -> None:
    got = risk_gate.decide(action_of(tier), state_for(), autonomy_for=lambda _i: "L3")
    assert got.outcome == "auto" and got.reasons == ("autonomy_band",)


def test_l2_is_auto_for_r1_only() -> None:
    def l2(_i: str) -> str:
        return "L2"

    assert risk_gate.decide(action_of("R1"), state_for(), autonomy_for=l2).outcome == "auto"
    assert risk_gate.decide(action_of("R3"), state_for(), autonomy_for=l2).outcome == "approval"


def test_an_override_for_another_intent_changes_nothing() -> None:
    def other(intent: str) -> str:
        return "L3" if intent == "refund_request" else registry_default(intent)

    got = risk_gate.decide(action_of("R3"), state_for(), autonomy_for=other)
    assert got.outcome == "approval" and "below_autonomy_band" in got.reasons


def test_a_needs_approval_verdict_is_never_auto_at_l3() -> None:
    got = risk_gate.decide(
        action_of("R3"), state_for(decision="needs_approval"), autonomy_for=lambda _i: "L3"
    )
    assert got.outcome == "approval" and got.approvers == frozenset({"supervisor"})


@pytest.mark.parametrize("bad", ["L9", "", "l3", None, 3])
def test_a_level_that_is_not_l0_to_l3_fails_closed(bad: object) -> None:
    got = risk_gate.decide(action_of("R3"), state_for(), autonomy_for=lambda _i: bad)
    assert got.outcome != "auto"


def test_an_autonomy_for_that_raises_fails_closed() -> None:
    def boom(_intent: str) -> str:
        raise RuntimeError("settings table down")

    assert risk_gate.decide(action_of("R3"), state_for(), autonomy_for=boom).outcome != "auto"


def test_the_node_reads_the_deps_override_not_the_registry_directly() -> None:
    """Static: `risk_gate` no longer reads `default_autonomy` for the gate's autonomy except as
    the fallback inside the override resolution, and it names `autonomy_for`."""
    import inspect

    src = inspect.getsource(risk_gate)
    assert "autonomy_for" in src
    assert "autonomy=spec.default_autonomy" not in src


# --- (4) property: an override never relaxes what the gate rules forbid ---------------------------
@settings(max_examples=300, deadline=None)
@given(
    tier=st.sampled_from(TIERS),
    level=st.sampled_from(LEVELS),
    decision=st.sampled_from(
        ["auto_approve", "needs_approval", "reject", "needs_info", "escalate"]
    ),
    flags=st.frozensets(
        st.sampled_from(
            sorted(FORCING_FLAGS | {"sanctions_hit", "unverified_sender", "vip", "angry_tone"})
        )
    ),
    verified=st.booleans(),
    intent=st.sampled_from(["damage_claim", "shortage_wrong_item", "refund_request"]),
)
def test_an_override_never_relaxes_beyond_the_gate_rules(
    tier: str, level: str, decision: str, flags: frozenset[str], verified: bool, intent: str
) -> None:
    state = state_for(intent=intent, decision=decision, verified=verified, flags=flags)
    act = action_of(tier)
    got = risk_gate.decide(act, state, autonomy_for=lambda _i: level)
    want: GateDecision = gate(
        GateAction(action_type=act["action_type"], tier=cast(Any, tier)),
        verdict=verdict(decision),
        autonomy=cast(Any, level),
        flags=flags,
        sender_verified=verified,
        budget_exceeded=False,
    )
    assert got == want  # the override is only the autonomy argument of the unchanged gate
    if got.outcome == "auto":
        assert tier in {"R1", "R2", "R3"}
        assert verified and "unverified_sender" not in flags
        assert "sanctions_hit" not in flags and not (flags & FORCING_FLAGS)
        # C-2 (owner ruling 2026-12-20, risk gate rule 7): only `create_claim` also passes on a
        # `needs_approval` verdict, and only in the band (R1 here, at L2/L3)
        claim_exception = act["action_type"] == "create_claim" and decision == "needs_approval"
        assert decision == "auto_approve" or claim_exception
        assert level == "L3" or (level == "L2" and tier == "R1")
    if tier == "R4" or "sanctions_hit" in flags:
        assert got.outcome == "escalate"
    if not verified:
        assert got.outcome in {"block", "escalate"}


@settings(max_examples=100, deadline=None)
@given(level=st.sampled_from(LEVELS), flags=st.frozensets(st.sampled_from(sorted(FORCING_FLAGS))))
def test_a_forcing_flag_in_the_run_state_beats_l3(level: str, flags: frozenset[str]) -> None:
    for tier in ("R1", "R2", "R3"):
        got = risk_gate.decide(
            action_of(tier), state_for(flags=flags), autonomy_for=lambda _i: level
        )
        assert (got.outcome == "auto") == (
            not flags and (level == "L3" or (level == "L2" and tier == "R1"))
        )


def test_injection_in_the_classification_still_beats_l3() -> None:
    state = state_for()
    state["classification"] = {"injection_suspected": True}
    got = risk_gate.decide(action_of("R3"), state, autonomy_for=lambda _i: "L3")
    assert got.outcome != "auto"


# --- (3) an `auto` outcome at L3 never executes a money write by itself ---------------------------
@pytest.mark.parametrize("tier", ["R2", "R3"])
def test_an_auto_outcome_at_l3_on_a_money_or_commitment_tool_goes_to_request_approval(
    tier: str,
) -> None:
    """The graph routes an `auto` R2/R3 outcome to `request_approval` (m5b-plan 4.2 rules 6/7, 10):
    the write is sent only with a minted token of an approved request, so commerce-mcp's empty
    auto-execution allowlist is never what stands between L3 and the ERP."""
    from agent.graph import route_after_risk_gate

    act = action_of(tier)
    decision = risk_gate.decide(act, state_for(), autonomy_for=lambda _i: "L3")
    assert decision.outcome == "auto"
    state = {
        "graph_version": "1.2",
        "proposed_actions": [act],
        "gate_decisions": [risk_gate.decision_json(decision)],
        "review_reason": None,
    }
    assert route_after_risk_gate(cast(Any, state)) == "request_approval"


def test_an_auto_r1_outcome_is_the_only_one_that_executes_without_a_request() -> None:
    from agent.graph import route_after_risk_gate

    act = action_of("R1")
    decision = risk_gate.decide(act, state_for(), autonomy_for=lambda _i: "L3")
    state = {
        "graph_version": "1.2",
        "proposed_actions": [act],
        "gate_decisions": [risk_gate.decision_json(decision)],
        "review_reason": None,
    }
    assert route_after_risk_gate(cast(Any, state)) == "execute_actions"
