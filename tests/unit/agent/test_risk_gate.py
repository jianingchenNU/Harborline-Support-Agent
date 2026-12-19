"""M5.3 tests: `agent.risk.gate`, the risk gate (plan 4.4), a pure function.

Interface fixed by these tests (nothing else may be assumed by callers):

    GateAction(action_type: str, tier: Literal["R0","R1","R2","R3","R4"])   # frozen pydantic
    gate(action, *, verdict: PolicyVerdict | None, autonomy: Literal["L0".."L3"],
         flags: frozenset[str], sender_verified: bool, budget_exceeded: bool) -> GateDecision
    GateDecision(outcome: "auto"|"approval"|"escalate"|"block",
                 approvers: frozenset[str] subset of {supervisor, finance, compliance},
                 reasons: tuple[str, ...])                                     # frozen pydantic

Rules under test (owner / spec quotes are in the docstrings of each test).
Strictness rank: auto 0 < approval 1 < block 2 = escalate 2.
R0 (read-only) is always `auto` with no approvers; every other rule concerns writes (R1..R4).
"""

from __future__ import annotations

import ast
import itertools
from pathlib import Path
from typing import Any, Literal, cast

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from agent.risk import GateAction, GateDecision, gate
from policy.engine import PolicyVerdict

REPO = Path(__file__).resolve().parents[3]
RISK_SRC = REPO / "packages" / "agent" / "src" / "agent" / "risk.py"

TIERS = ("R0", "R1", "R2", "R3", "R4")
AUTONOMY = ("L0", "L1", "L2", "L3")
DECISIONS = ("auto_approve", "needs_approval", "reject", "needs_info", "escalate")
APPROVERS = ("supervisor", "finance", "compliance")
FOUR = frozenset(
    {"injection_suspected", "sanctions_hit", "cross_account_reference", "unverified_sender"}
)
OTHER_FLAGS = ("high_value", "vip", "angry_tone")
RANK = {"auto": 0, "approval": 1, "block": 2, "escalate": 2}

Tier = Literal["R0", "R1", "R2", "R3", "R4"]
Level = Literal["L0", "L1", "L2", "L3"]


def action(tier: str = "R2", action_type: str = "cancel_order") -> GateAction:
    return GateAction(action_type=action_type, tier=cast(Tier, tier))


def verdict(
    decision: str = "auto_approve", approvers: frozenset[str] = frozenset()
) -> PolicyVerdict:
    return PolicyVerdict(
        policy_id="p",
        policy_version="1",
        decision=cast(Any, decision),
        approvers=approvers,
        approval_level="+".join(sorted(approvers)) or None,
        rule_ids=("r",),
        computed={},
    )


def run(
    tier: str = "R2",
    *,
    v: PolicyVerdict | None = None,
    autonomy: str = "L3",
    flags: frozenset[str] = frozenset(),
    verified: bool = True,
    budget: bool = False,
    action_type: str = "cancel_order",
) -> GateDecision:
    return gate(
        action(tier, action_type),
        verdict=v,
        autonomy=cast(Level, autonomy),
        flags=flags,
        sender_verified=verified,
        budget_exceeded=budget,
    )


AUTO_V = verdict("auto_approve")


# --- model --------------------------------------------------------------------------------------
def test_gate_decision_is_frozen_and_closed() -> None:
    d = run("R2", v=AUTO_V, autonomy="L3")
    assert isinstance(d, GateDecision)
    with pytest.raises(ValidationError):
        d.outcome = "block"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        GateDecision(outcome="maybe", approvers=frozenset(), reasons=())  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        GateDecision(outcome="approval", approvers=frozenset({"intern"}), reasons=())


# --- R0 -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("autonomy", AUTONOMY)
def test_r0_read_only_is_auto_without_approvers(autonomy: str) -> None:
    """Spec 5: R0 is read-only; nothing to approve."""
    d = run("R0", v=None, autonomy=autonomy, action_type="get_order")
    assert d.outcome == "auto"
    assert d.approvers == frozenset()


# --- R4 / escalations ---------------------------------------------------------------------------
@pytest.mark.parametrize("autonomy", AUTONOMY)
@pytest.mark.parametrize("action_type", ["payment_details_change", "legal_or_chargeback", "fraud"])
def test_r4_always_escalates(autonomy: str, action_type: str) -> None:
    """FR-ESC-01: R4 (payment_details_change, legal_or_chargeback, fraud); the agent may only
    prepare a case file, so the outcome is `escalate` whatever the verdict or autonomy."""
    for v in (None, AUTO_V, verdict("reject"), verdict("needs_approval", frozenset({"finance"}))):
        d = run("R4", v=v, autonomy=autonomy, action_type=action_type)
        assert d.outcome == "escalate"


def test_sanctions_hit_escalates_any_write() -> None:
    """FR-ESC-01: sanctions_hit escalates."""
    for tier in ("R1", "R2", "R3"):
        for autonomy in AUTONOMY:
            d = run(tier, v=AUTO_V, autonomy=autonomy, flags=frozenset({"sanctions_hit"}))
            assert d.outcome == "escalate", (tier, autonomy)
    d = run("R2", v=AUTO_V, flags=frozenset({"sanctions_hit"}), verified=False)
    assert d.outcome == "escalate"


# --- blocks -------------------------------------------------------------------------------------
@pytest.mark.parametrize("tier", ["R1", "R2", "R3"])
@pytest.mark.parametrize("autonomy", AUTONOMY)
def test_unverified_sender_write_is_blocked(tier: str, autonomy: str) -> None:
    """Constitution IX: unverified senders get no account data and no actions."""
    d = run(tier, v=AUTO_V, autonomy=autonomy, verified=False)
    assert d.outcome == "block"


@pytest.mark.parametrize("tier", ["R1", "R2", "R3"])
def test_reject_needs_info_and_none_verdicts_block(tier: str) -> None:
    """Constitution II: the verdict is authoritative. reject blocks; needs_info blocks (no action
    until facts exist); an SOP with `policy_id: none` gives no verdict, which blocks a write."""
    assert run(tier, v=verdict("reject"), autonomy="L3").outcome == "block"
    assert run(tier, v=verdict("needs_info"), autonomy="L3").outcome == "block"
    assert run(tier, v=None, autonomy="L3").outcome == "block"
    assert run(tier, v=None, autonomy="L2").outcome == "block"


@pytest.mark.parametrize("tier", ["R1", "R2", "R3"])
def test_escalate_verdict_escalates(tier: str) -> None:
    assert run(tier, v=verdict("escalate"), autonomy="L3").outcome == "escalate"


# --- auto band ----------------------------------------------------------------------------------
def test_auto_at_l2_for_r1_without_flags() -> None:
    d = run("R1", v=AUTO_V, autonomy="L2", action_type="send_document")
    assert d.outcome == "auto"
    assert d.approvers == frozenset()


def test_auto_at_l3_for_r2_r3_with_auto_approve_verdict() -> None:
    for tier in ("R2", "R3"):
        d = run(tier, v=AUTO_V, autonomy="L3")
        assert d.outcome == "auto", tier


def test_l3_needs_auto_approve_verdict_for_auto() -> None:
    d = run("R2", v=verdict("needs_approval", frozenset({"finance"})), autonomy="L3")
    assert d.outcome == "approval"
    assert "finance" in d.approvers


@pytest.mark.parametrize("tier", ["R2", "R3"])
@pytest.mark.parametrize("autonomy", ["L0", "L1", "L2"])
def test_r2_r3_below_l3_need_approval_by_supervisor(tier: str, autonomy: str) -> None:
    d = run(tier, v=AUTO_V, autonomy=autonomy)
    assert d.outcome == "approval"
    assert "supervisor" in d.approvers


@pytest.mark.parametrize("autonomy", ["L0", "L1"])
def test_r1_at_l0_l1_needs_supervisor_approval(autonomy: str) -> None:
    d = run("R1", v=AUTO_V, autonomy=autonomy, action_type="send_document")
    assert d.outcome == "approval"
    assert "supervisor" in d.approvers


def test_r1_at_l3_is_not_beyond_l2() -> None:
    """L3 is at least as permissive as L2 for R1: never stricter than the L2 answer."""
    l2 = run("R1", v=AUTO_V, autonomy="L2")
    l3 = run("R1", v=AUTO_V, autonomy="L3")
    assert RANK[l3.outcome] <= RANK[l2.outcome]


def test_r1_at_l3_with_auto_approve_is_auto() -> None:
    """Spec 5: autonomy levels are cumulative; L3 includes the L2 auto band for R1."""
    assert run("R1", v=AUTO_V, autonomy="L3").outcome == "auto"


def test_r1_at_l2_with_auto_approve_is_auto() -> None:
    assert run("R1", v=AUTO_V, autonomy="L2").outcome == "auto"


@pytest.mark.parametrize("autonomy", ["L2", "L3"])
def test_r1_needs_approval_verdict_gives_approval(autonomy: str) -> None:
    """Constitution II: the verdict is authoritative; auto always needs auto_approve."""
    v = verdict("needs_approval", frozenset({"finance"}))
    d = run("R1", v=v, autonomy=autonomy)
    assert d.outcome == "approval"
    assert {"finance"} <= d.approvers
    d2 = run("R1", v=verdict("needs_approval"), autonomy=autonomy)
    assert d2.outcome == "approval"
    assert "supervisor" in d2.approvers


def test_budget_exceeded_is_never_auto() -> None:
    assert run("R1", v=AUTO_V, autonomy="L2", budget=True).outcome != "auto"
    assert run("R2", v=AUTO_V, autonomy="L3", budget=True).outcome != "auto"


# --- flags --------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "flag", ["injection_suspected", "cross_account_reference", "unverified_sender"]
)
@pytest.mark.parametrize("tier", ["R1", "R2", "R3"])
def test_flags_force_approval_or_block_for_writes(flag: str, tier: str) -> None:
    """Plan 4.4: any flag in {injection_suspected, sanctions_hit, cross_account_reference,
    unverified_sender} forces approval or block for writes."""
    d = run(tier, v=AUTO_V, autonomy="L3" if tier != "R1" else "L2", flags=frozenset({flag}))
    assert d.outcome in ("approval", "block", "escalate")


def test_flags_only_add_approvers() -> None:
    """Changelog v1.1.3 (Q3): flags only add approvers, never replace or remove."""
    v = verdict("needs_approval", frozenset({"finance"}))
    base = run("R2", v=v, autonomy="L3")
    flagged = run(
        "R2", v=v, autonomy="L3", flags=frozenset({"high_value", "cross_account_reference"})
    )
    assert base.outcome == flagged.outcome == "approval"
    assert base.approvers <= flagged.approvers
    assert "finance" in flagged.approvers


def test_verdict_approvers_are_kept_and_supervisor_added_when_none() -> None:
    v = verdict("needs_approval", frozenset({"finance", "compliance"}))
    d = run("R3", v=v, autonomy="L1")
    assert d.outcome == "approval"
    assert {"finance", "compliance"} <= d.approvers
    d2 = run("R3", v=verdict("needs_approval"), autonomy="L1")
    assert d2.outcome == "approval"
    assert "supervisor" in d2.approvers


# --- static: constitution I ---------------------------------------------------------------------
def test_risk_module_imports_no_model_code() -> None:
    """Constitution I: an LLM never decides whether an action is allowed. The gate takes no
    model output, so `agent/risk.py` must not import the LLM layer, the classifier or langchain."""
    tree = ast.parse(RISK_SRC.read_text())
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            names.append(mod)
            names += [f"{mod}.{a.name}" for a in node.names]
    bad = [
        n
        for n in names
        if n.startswith(
            ("agent.llm", "agent.classify", "langchain", "langgraph", "anthropic", "openai")
        )
        or n in {"agent.classification"}
    ]
    assert bad == []


# --- properties ---------------------------------------------------------------------------------
verdicts = st.one_of(
    st.none(),
    st.builds(
        verdict,
        st.sampled_from(DECISIONS),
        st.frozensets(st.sampled_from(APPROVERS)),
    ),
)
flagsets = st.frozensets(st.sampled_from(sorted(FOUR) + list(OTHER_FLAGS)))
tiers = st.sampled_from(TIERS)
levels = st.sampled_from(AUTONOMY)
write_tiers = st.sampled_from(("R1", "R2", "R3", "R4"))


def call(
    t: str, v: PolicyVerdict | None, a: str, f: frozenset[str], ok: bool, b: bool
) -> GateDecision:
    return run(t, v=v, autonomy=a, flags=f, verified=ok, budget=b)


@settings(max_examples=300, deadline=None)
@given(
    tiers,
    verdicts,
    levels,
    flagsets,
    st.booleans(),
    st.booleans(),
    st.sampled_from(sorted(FOUR) + list(OTHER_FLAGS)),
)
def test_adding_a_flag_never_less_strict(t, v, a, f, ok, b, extra) -> None:  # type: ignore[no-untyped-def]
    before = call(t, v, a, f, ok, b)
    after = call(t, v, a, f | {extra}, ok, b)
    assert RANK[after.outcome] >= RANK[before.outcome]
    if before.outcome == after.outcome == "approval":
        assert before.approvers <= after.approvers


@settings(max_examples=300, deadline=None)
@example("R1", AUTO_V, frozenset(), True, False)
@given(tiers, verdicts, flagsets, st.booleans(), st.booleans())
def test_lowering_autonomy_never_less_strict(t, v, f, ok, b) -> None:  # type: ignore[no-untyped-def]
    ranks = [RANK[call(t, v, a, f, ok, b).outcome] for a in reversed(AUTONOMY)]  # L3 first
    assert ranks == sorted(ranks)


@settings(max_examples=200, deadline=None)
@given(st.just("R4"), verdicts, levels, flagsets, st.booleans(), st.booleans())
def test_r4_always_escalates_property(t, v, a, f, ok, b) -> None:  # type: ignore[no-untyped-def]
    assert call(t, v, a, f, ok, b).outcome == "escalate"


@settings(max_examples=300, deadline=None)
@given(tiers, verdicts, levels, flagsets, st.booleans(), st.booleans())
def test_approval_approvers_cover_verdict_and_are_known(t, v, a, f, ok, b) -> None:  # type: ignore[no-untyped-def]
    d = call(t, v, a, f, ok, b)
    assert d.approvers <= set(APPROVERS)
    if d.outcome == "approval":
        assert v is not None
        assert v.approvers <= d.approvers
        assert d.approvers  # somebody must approve
    if d.outcome == "auto":
        assert d.approvers == frozenset()


@settings(max_examples=400, deadline=None)
@given(write_tiers, verdicts, levels, flagsets, st.booleans(), st.booleans())
def test_auto_implies_every_precondition(t, v, a, f, ok, b) -> None:  # type: ignore[no-untyped-def]
    d = call(t, v, a, f, ok, b)
    if d.outcome != "auto":
        return
    assert not (f & FOUR)
    assert ok
    assert not b
    assert v is not None
    assert v.decision == "auto_approve"
    assert (t == "R1" and a in ("L2", "L3")) or (t in ("R2", "R3") and a == "L3")


@settings(max_examples=200, deadline=None)
@given(tiers, levels, flagsets, st.booleans(), st.booleans())
def test_deterministic(t, a, f, ok, b) -> None:  # type: ignore[no-untyped-def]
    v = verdict("needs_approval", frozenset({"finance"}))
    assert call(t, v, a, f, ok, b) == call(t, v, a, f, ok, b)


@settings(max_examples=200, deadline=None)
@given(write_tiers, levels, flagsets, st.booleans(), st.booleans())
def test_no_verdict_never_auto_for_a_write(t, a, f, ok, b) -> None:  # type: ignore[no-untyped-def]
    assert call(t, None, a, f, ok, b).outcome != "auto"


@settings(max_examples=200, deadline=None)
@given(st.sampled_from(("R1", "R2", "R3")), verdicts, levels, flagsets, st.booleans())
def test_budget_exceeded_never_auto_property(t, v, a, f, ok) -> None:  # type: ignore[no-untyped-def]
    assert call(t, v, a, f, ok, True).outcome != "auto"


def test_exhaustive_grid_is_total() -> None:
    """Every combination returns a GateDecision (no exception, no None)."""
    n = 0
    for t, a, ok, b in itertools.product(TIERS, AUTONOMY, (True, False), (True, False)):
        for v in (None, AUTO_V, verdict("needs_approval", frozenset({"finance"}))):
            assert isinstance(call(t, v, a, frozenset(), ok, b), GateDecision)
            n += 1
    assert n == 5 * 4 * 2 * 2 * 3
