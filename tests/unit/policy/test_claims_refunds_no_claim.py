# ruff: noqa: PT018
"""claims_refunds: a refund/credit WITHOUT a claim is never auto_approve (follow-up F2, owner
decision 2026-12-16). commerce-mcp evaluates both an ordinary overpayment and a cancellation
settlement with claim_type "overpayment"; the minimum approver is supervisor, whatever the
amount. A claim-backed small amount still auto-approves (no regression)."""

from __future__ import annotations

import re
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st
from policy_testkit import claims, eur, evaluate

# USD 200 / 1.08 = EUR 185.18 (the auto band's edge for the shared fixtures)
SMALL_MINOR = 18_518


def ev(**over: Any) -> Any:
    return evaluate("claims_refunds", claims(**over))


def no_claim(minor: int, *, order_status: str = "DELIVERED", **over: Any) -> Any:
    amount = eur(f"{minor // 100}.{minor % 100:02d}")
    base: dict[str, Any] = {
        "claim_type": "overpayment",
        "delivered_at": None,
        "evidence_photos_count": 0,
        "requested_amount": amount,
        "affected_lines_value": amount,
        "claim_status": None,
        "order_status": order_status,
    }
    base.update(over)
    return ev(**base)


@settings(max_examples=200, deadline=None)
@given(
    minor=st.integers(1, SMALL_MINOR),
    status=st.sampled_from(["DELIVERED", "CANCELLED"]),
    recent=st.integers(0, 60_000),
)
def test_a_small_no_claim_refund_needs_a_supervisor_and_is_never_auto(
    minor: int, status: str, recent: int
) -> None:
    v = no_claim(minor, order_status=status, auto_approved_last_30d=eur(f"{recent // 100}.00"))
    assert v.decision == "needs_approval"
    assert v.approvers == frozenset({"supervisor"})
    assert v.approval_level == "supervisor"
    assert "CLM-AUTO-BAND-USD200" not in v.rule_ids


@settings(max_examples=100, deadline=None)
@given(minor=st.integers(1, 5_000_000))
def test_no_claim_refund_is_never_auto_approve_at_any_amount(minor: int) -> None:
    v = no_claim(minor, affected_lines_value=eur("100000.00"), paid_amount=eur("1000000.00"))
    assert v.decision == "needs_approval"
    assert "supervisor" in v.approvers


def test_a_small_cancellation_settlement_is_supervisor_not_auto() -> None:
    v = no_claim(9_600, order_status="CANCELLED", paid_amount=eur("3000.00"))  # EUR 96.00
    assert (v.decision, v.approvers) == ("needs_approval", frozenset({"supervisor"}))


def test_credit_hold_still_adds_finance_to_a_no_claim_refund() -> None:
    v = no_claim(9_600, buyer_flags=["credit_hold"])
    assert v.decision == "needs_approval"
    assert v.approvers == frozenset({"finance", "supervisor"})


def test_the_overpaid_budget_is_still_enforced() -> None:
    v = no_claim(9_601, affected_lines_value=eur("96.00"))
    assert v.decision == "reject" and "REF-OVERPAYMENT-EXCEEDS" in v.rule_ids


def test_a_claim_backed_small_amount_still_auto_approves() -> None:
    v = ev(claim_type="damage")  # features/06: EUR 96, in window, 2 photos
    assert v.decision == "auto_approve" and "CLM-AUTO-BAND-USD200" in v.rule_ids


def test_the_declared_policy_version_was_bumped() -> None:
    v = no_claim(9_600)
    assert re.fullmatch(r"2026\.12\.4\+[0-9a-f]{12}", v.policy_version)
    assert not v.policy_version.startswith("2026.12.1+")


def test_an_overpayment_type_claim_with_a_record_is_supervisor_never_auto() -> None:
    """Round 3: the rule is keyed on claim_type "overpayment", not on a missing claim record."""
    v = ev(
        claim_type="overpayment",
        claim_status="approved",
        delivered_at=None,
        evidence_photos_count=0,
        requested_amount=eur("96.00"),
        affected_lines_value=eur("96.00"),
        sender_verified=True,
        buyer_flags=[],
    )
    assert v.decision == "needs_approval"
    assert v.approvers == frozenset({"supervisor"})
    assert v.approval_level == "supervisor"
    assert "REF-OVERPAYMENT-SUPERVISOR" in v.rule_ids
    assert "CLM-AUTO-BAND-USD200" not in v.rule_ids


def test_the_overpayment_rule_has_its_new_id() -> None:
    v = no_claim(9_600)
    assert "REF-OVERPAYMENT-SUPERVISOR" in v.rule_ids
    assert "REF-NO-CLAIM-SUPERVISOR" not in v.rule_ids
