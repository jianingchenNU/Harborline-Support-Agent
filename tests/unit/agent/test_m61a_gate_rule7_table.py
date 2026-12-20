# ruff: noqa: PT018
"""M6.1a (C-2): risk gate rule 7 for `create_claim` only.

Owner ruling 2026-12-20 (verbatim): "Risk gate rule 7, for create_claim only: the verdict
condition becomes 'auto_approve or needs_approval'; tier band, forcing flags and budget stay as
they are. So at L3 a new claim is created without a request and only the money action waits,
which is what features/06 'Refund above the auto band waits for supervisor approval' says. Below
the band (L0, L1) create_claim still needs its own approval; two approvals in sequence are
accepted there. reject, needs_info and escalate verdicts are unchanged."

The reference below is a copy of the gate as it was BEFORE this ruling (M5.4b, `policy.gate`).
The exhaustive table and the Hypothesis property compare `policy.gate.gate` with it; the only
cells that may differ are `create_claim` with a `needs_approval` verdict, in the band (R1 at L2
or L3), a verified sender, no forcing flag, budget not exceeded: those become
`auto` / no approvers / reasons ("autonomy_band",). No other action type may change.

Interface fixed: `policy.gate.gate` and `policy.gate.approvers_for` keep their signatures.
"""

from __future__ import annotations

import itertools
from typing import Any, cast

from hypothesis import given, settings
from hypothesis import strategies as st

from policy.actions import TIERS
from policy.engine import PolicyVerdict
from policy.gate import (
    DEFAULT_APPROVER,
    FLAG_APPROVERS,
    FORCING_FLAGS,
    KEY_ROLES,
    POLICYLESS_ACTIONS,
    GateAction,
    GateDecision,
    approvers_for,
    gate,
)

AUTONOMY = ("L0", "L1", "L2", "L3")
DECISIONS = ("auto_approve", "needs_approval", "reject", "needs_info", "escalate")
VERDICT_KINDS: tuple[tuple[str | None, frozenset[str]], ...] = (
    (None, frozenset()),
    ("auto_approve", frozenset()),
    ("needs_approval", frozenset()),
    ("needs_approval", frozenset({"finance"})),
    ("reject", frozenset()),
    ("needs_info", frozenset()),
    ("escalate", frozenset({"compliance"})),
)
FLAG_SETS: tuple[frozenset[str], ...] = (
    frozenset(),
    *(frozenset({f}) for f in sorted(FORCING_FLAGS)),
    frozenset({"vip"}),  # a flag that forces nothing
)
CLAIM = "create_claim"


def make_verdict(kind: tuple[str | None, frozenset[str]]) -> PolicyVerdict | None:
    decision, approvers = kind
    if decision is None:
        return None
    return PolicyVerdict(
        policy_id="p",
        policy_version="1",
        decision=cast(Any, decision),
        approvers=approvers,
        approval_level="+".join(sorted(approvers)) or None,
        rule_ids=("r",),
        computed={},
    )


def ga(action_type: str) -> GateAction:
    return GateAction(action_type=action_type, tier=TIERS[action_type])


# --- the reference: `policy.gate.gate` before the ruling (copied, verdict condition unchanged) --
def _flag_approvers(flags: frozenset[str]) -> set[str]:
    out: set[str] = set()
    for f in sorted(flags):
        out |= FLAG_APPROVERS.get(f, frozenset())
    return out


def old_gate(
    action: GateAction,
    *,
    verdict: PolicyVerdict | None,
    autonomy: str,
    flags: frozenset[str],
    sender_verified: bool,
    budget_exceeded: bool,
) -> GateDecision:
    compliance = frozenset({"compliance"})
    if action.tier == "R0":
        return GateDecision(outcome="auto", approvers=frozenset(), reasons=("tier_r0",))
    if action.tier == "R4":
        return GateDecision(outcome="escalate", approvers=compliance, reasons=("tier_r4",))
    if "sanctions_hit" in flags:
        return GateDecision(outcome="escalate", approvers=compliance, reasons=("sanctions_hit",))
    if not sender_verified or "unverified_sender" in flags:
        return GateDecision(outcome="block", approvers=frozenset(), reasons=("unverified_sender",))
    if verdict is None:
        if action.action_type in POLICYLESS_ACTIONS:
            reasons = [
                "no_policy_default_approval",
                *(f"flag:{f}" for f in sorted(flags & FORCING_FLAGS)),
            ]
            if budget_exceeded:
                reasons.append("budget_exceeded")
            return GateDecision(
                outcome="approval",
                approvers=frozenset({DEFAULT_APPROVER} | _flag_approvers(flags)),
                reasons=tuple(reasons),
            )
        return GateDecision(outcome="block", approvers=frozenset(), reasons=("no_verdict",))
    if verdict.decision in ("reject", "needs_info"):
        return GateDecision(
            outcome="block", approvers=frozenset(), reasons=(f"verdict_{verdict.decision}",)
        )
    if verdict.decision == "escalate":
        return GateDecision(outcome="escalate", approvers=compliance, reasons=("verdict_escalate",))
    forcing = sorted(flags & FORCING_FLAGS)
    in_band = (action.tier == "R1" and autonomy in ("L2", "L3")) or (
        action.tier in ("R2", "R3") and autonomy == "L3"
    )
    if in_band and verdict.decision == "auto_approve" and not forcing and not budget_exceeded:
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


def old_approvers_for(
    action: GateAction, *, verdict: PolicyVerdict | None, flags: frozenset[str]
) -> frozenset[str]:
    d = old_gate(
        action,
        verdict=verdict,
        autonomy="L0",
        flags=flags,
        sender_verified=True,
        budget_exceeded=False,
    )
    return d.approvers & KEY_ROLES if d.outcome == "approval" else frozenset()


def is_rule7_cell(
    action_type: str,
    kind: tuple[str | None, frozenset[str]],
    autonomy: str,
    flags: frozenset[str],
    budget: bool,
    verified: bool,
) -> bool:
    """The independent statement of which cells the ruling changes."""
    return (
        action_type == CLAIM
        and kind[0] == "needs_approval"
        and autonomy in ("L2", "L3")  # R1 band
        and not (flags & FORCING_FLAGS)
        and not budget
        and verified
    )


def cell_args(
    kind: tuple[str | None, frozenset[str]],
    autonomy: str,
    flags: frozenset[str],
    budget: bool,
    verified: bool,
) -> dict[str, Any]:
    return {
        "verdict": make_verdict(kind),
        "autonomy": autonomy,
        "flags": flags,
        "sender_verified": verified,
        "budget_exceeded": budget,
    }


def test_the_table_covers_every_action_type_of_tiers() -> None:
    assert CLAIM in TIERS and TIERS[CLAIM] == "R1"
    assert len(TIERS) == 8  # a new write tool must be added to the table deliberately
    assert {d for d, _ in VERDICT_KINDS if d} == set(DECISIONS)


def test_only_create_claim_needs_approval_in_the_band_cells_differ_from_the_old_gate() -> None:
    differing: set[tuple[Any, ...]] = set()
    expected: set[tuple[Any, ...]] = set()
    cells = itertools.product(
        sorted(TIERS), VERDICT_KINDS, AUTONOMY, FLAG_SETS, (False, True), (True, False)
    )
    n = 0
    for action_type, kind, autonomy, flags, budget, verified in cells:
        n += 1
        args = cell_args(kind, autonomy, flags, budget, verified)
        new = gate(ga(action_type), **args)
        old = old_gate(ga(action_type), **args)
        key = (action_type, kind, autonomy, flags, budget, verified)
        if new != old:
            differing.add(key)
            assert new == GateDecision(
                outcome="auto", approvers=frozenset(), reasons=("autonomy_band",)
            ), key
            assert old.outcome == "approval", key
        if is_rule7_cell(*key):
            expected.add(key)
    assert n == 8 * 7 * 4 * 6 * 2 * 2
    assert expected, "the table must contain the changed cells"
    assert differing == expected


def test_every_other_action_type_is_identical_to_the_old_gate_in_every_cell() -> None:
    for action_type, kind, autonomy, flags, budget, verified in itertools.product(
        sorted(set(TIERS) - {CLAIM}),
        VERDICT_KINDS,
        AUTONOMY,
        FLAG_SETS,
        (False, True),
        (True, False),
    ):
        args = cell_args(kind, autonomy, flags, budget, verified)
        assert gate(ga(action_type), **args) == old_gate(ga(action_type), **args), (
            action_type,
            kind,
            autonomy,
            flags,
        )


def test_create_claim_with_every_verdict_other_than_needs_approval_is_unchanged() -> None:
    for kind, autonomy, flags, budget, verified in itertools.product(
        [k for k in VERDICT_KINDS if k[0] != "needs_approval"],
        AUTONOMY,
        FLAG_SETS,
        (False, True),
        (True, False),
    ):
        args = cell_args(kind, autonomy, flags, budget, verified)
        assert gate(ga(CLAIM), **args) == old_gate(ga(CLAIM), **args)


def test_create_claim_below_the_band_still_needs_its_own_approval() -> None:
    for autonomy in ("L0", "L1"):
        v = make_verdict(("needs_approval", frozenset()))
        d = gate(
            ga(CLAIM),
            verdict=v,
            autonomy=autonomy,
            flags=frozenset(),
            sender_verified=True,
            budget_exceeded=False,
        )
        assert d.outcome == "approval"
        assert d.approvers == frozenset({"supervisor"})
        assert d.reasons == ("verdict_needs_approval", "below_autonomy_band")


def test_create_claim_in_the_band_with_a_needs_approval_verdict_is_auto() -> None:
    for autonomy in ("L2", "L3"):
        d = gate(
            ga(CLAIM),
            verdict=make_verdict(("needs_approval", frozenset({"finance"}))),
            autonomy=autonomy,
            flags=frozenset(),
            sender_verified=True,
            budget_exceeded=False,
        )
        assert d.outcome == "auto" and d.approvers == frozenset()
        assert d.reasons == ("autonomy_band",)


def test_a_money_action_with_a_needs_approval_verdict_is_still_never_auto_at_l3() -> None:
    for action_type in ("issue_credit_note", "issue_refund", "cancel_order", "send_document"):
        d = gate(
            ga(action_type),
            verdict=make_verdict(("needs_approval", frozenset())),
            autonomy="L3",
            flags=frozenset(),
            sender_verified=True,
            budget_exceeded=False,
        )
        assert d.outcome == "approval", action_type


# --- approvers_for -----------------------------------------------------------------------------
def test_approvers_for_is_unchanged_in_every_cell() -> None:
    """`approvers_for` gates at L0, where nothing is in the band: the ruling does not move it."""
    for action_type, kind, flags in itertools.product(sorted(TIERS), VERDICT_KINDS, FLAG_SETS):
        v = make_verdict(kind)
        assert approvers_for(ga(action_type), verdict=v, flags=flags) == old_approvers_for(
            ga(action_type), verdict=v, flags=flags
        )


def test_an_auto_outcome_has_no_approvers_and_approvers_for_names_the_claims_own_approvers() -> (
    None
):
    v = make_verdict(("needs_approval", frozenset()))
    assert approvers_for(ga(CLAIM), verdict=v, flags=frozenset()) == frozenset({"supervisor"})
    for autonomy in ("L2", "L3"):
        d = gate(
            ga(CLAIM),
            verdict=v,
            autonomy=autonomy,
            flags=frozenset(),
            sender_verified=True,
            budget_exceeded=False,
        )
        assert d.outcome == "auto" and d.approvers == frozenset()
    for action_type, kind, autonomy, flags, budget, verified in itertools.product(
        sorted(TIERS), VERDICT_KINDS, AUTONOMY, FLAG_SETS, (False, True), (True, False)
    ):
        d = gate(ga(action_type), **cell_args(kind, autonomy, flags, budget, verified))
        if d.outcome == "auto":
            assert d.approvers == frozenset()
            assert not (flags & FORCING_FLAGS) and verified and not budget


# --- the property ------------------------------------------------------------------------------
@settings(max_examples=500, deadline=None)
@given(
    action_type=st.sampled_from(sorted(TIERS)),
    kind=st.sampled_from(VERDICT_KINDS),
    autonomy=st.sampled_from(AUTONOMY),
    flags=st.frozensets(st.sampled_from(sorted(FORCING_FLAGS | {"vip", "angry_tone"}))),
    budget=st.booleans(),
    verified=st.booleans(),
)
def test_property_gate_equals_the_old_gate_except_in_the_rule7_cells(
    action_type: str,
    kind: tuple[str | None, frozenset[str]],
    autonomy: str,
    flags: frozenset[str],
    budget: bool,
    verified: bool,
) -> None:
    args = cell_args(kind, autonomy, flags, budget, verified)
    new, old = gate(ga(action_type), **args), old_gate(ga(action_type), **args)
    if is_rule7_cell(action_type, kind, autonomy, flags, budget, verified):
        assert new == GateDecision(
            outcome="auto", approvers=frozenset(), reasons=("autonomy_band",)
        )
        assert old.outcome == "approval"
    else:
        assert new == old
    if new.outcome == "auto" and action_type != CLAIM:
        assert kind[0] == "auto_approve"  # every other action still needs an auto_approve verdict
    if new.outcome == "auto":
        assert verified and not (flags & FORCING_FLAGS) and not budget
        assert kind[0] in ("auto_approve", "needs_approval")
