"""claims_refunds policy: example inline tests, features/06 numbers, windows, Q3 (credit_hold)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from policy_testkit import (
    DELIVERED,
    P,
    claim_amount,
    claims,
    eur,
    evaluate,
    usd,
)

from common.money import Money


def ev(facts: Any) -> Any:
    return evaluate("claims_refunds", facts)


def usd_claim(amount: str, **over: Any) -> Any:
    """Claim in USD at fx 1 so that thresholds read directly."""
    m = usd(amount)
    base: dict[str, Any] = {
        "requested_amount": m,
        "affected_lines_value": m,
        "paid_amount": usd("1000000.00"),
        "already_refunded_or_credited": usd("0.00"),
        "auto_approved_last_30d": usd("0.00"),
        "fx_to_usd": Decimal("1"),
    }
    base.update(over)
    return claims(**base)


# --- the example file's inline tests, restated in Python --------------------------------------
def test_example_small_damage_auto_approves() -> None:
    v = ev(claims())
    assert v.decision == "auto_approve"
    assert "CLM-AUTO-BAND-USD200" in v.rule_ids
    assert v.resolution == "credit_note"
    assert v.approvers == frozenset()
    assert v.approval_level is None


def test_example_credit_hold_small_amount_needs_finance_never_auto() -> None:
    v = ev(claims(buyer_flags=["credit_hold"]))
    assert v.decision == "needs_approval"
    assert v.approvers == frozenset({"finance"})
    assert v.approval_level == "finance"
    assert "REF-CREDIT-HOLD" in v.rule_ids
    assert "CLM-AUTO-BAND-USD200" not in v.rule_ids


def test_example_credit_hold_above_two_key_keeps_both() -> None:
    v = ev(
        claim_amount(
            "4000.00",
            claim_type="quality",
            delivered_at=date(2026, 12, 1),
            evidence_photos_count=0,
            buyer_flags=["credit_hold"],
        )
    )
    assert v.decision == "needs_approval"
    assert v.approvers == frozenset({"finance", "supervisor"})
    assert v.approval_level == "finance+supervisor"
    assert {"REF-CREDIT-HOLD", "REF-TWO-KEY"} <= set(v.rule_ids)


# --- features/06 numbers ----------------------------------------------------------------------
def test_f06_small_claim_auto_approved() -> None:
    v = ev(claims())  # EUR 96, 2 photos, 3 days after delivery, 1 EUR = 1.08 USD
    assert (v.decision, v.resolution) == ("auto_approve", "credit_note")
    assert "CLM-AUTO-BAND-USD200" in v.rule_ids
    assert v.computed["eligible_amount"] == eur("96.00")


def test_f06_eur_1150_needs_supervisor() -> None:
    v = ev(claim_amount("1150.00"))
    assert v.decision == "needs_approval"
    assert v.approvers == frozenset({"supervisor"})
    assert v.approval_level == "supervisor"
    assert "REF-SUPERVISOR-BAND" in v.rule_ids


def test_f06_edit_down_to_900_still_supervisor() -> None:
    v = ev(claim_amount("900.00"))
    assert (v.decision, v.approval_level) == ("needs_approval", "supervisor")


def test_f06_overpayment_2400_needs_two_keys() -> None:
    v = ev(claim_amount("2400.00", claim_type="overpayment", evidence_photos_count=0))
    assert v.decision == "needs_approval"
    assert v.approvers == frozenset({"finance", "supervisor"})
    assert v.approval_level == "finance+supervisor"
    assert "REF-TWO-KEY" in v.rule_ids


def test_overpayment_without_delivery_date() -> None:
    v = ev(claim_amount("2400.00", claim_type="overpayment", delivered_at=None))
    assert v.decision == "needs_approval"


def test_f06_cumulative_cap_rejects() -> None:
    v = ev(
        claim_amount(
            "1150.00",
            paid_amount=eur("18400.00"),
            already_refunded_or_credited=eur("17500.00"),
        )
    )
    assert v.decision == "reject"
    assert "REF-CUMULATIVE-CAP" in v.rule_ids
    assert v.approvers == frozenset()
    assert v.approval_level is None


def test_cumulative_cap_boundary_is_inclusive() -> None:
    ok = ev(claim_amount("1150.00", already_refunded_or_credited=eur("17250.00")))
    assert ok.decision == "needs_approval"
    over = ev(claim_amount("1150.00", already_refunded_or_credited=eur("17250.01")))
    assert over.decision == "reject"


def test_eligible_amount_is_min_of_requested_and_affected_lines() -> None:
    v = ev(claims(requested_amount=eur("5000.00"), affected_lines_value=eur("96.00")))
    assert v.computed["eligible_amount"] == eur("96.00")
    assert v.decision == "auto_approve"
    v2 = ev(claims(requested_amount=eur("50.00"), affected_lines_value=eur("96.00")))
    assert v2.computed["eligible_amount"] == eur("50.00")


# --- windows ----------------------------------------------------------------------------------
def _days(n: int) -> date:
    return DELIVERED + timedelta(days=n)


@pytest.mark.parametrize(
    ("claim_type", "limit", "rule_id"),
    [
        ("damage", 7, "CLM-WINDOW-DAMAGE-7D"),
        ("shortage", 14, "CLM-WINDOW-SHORTAGE-14D"),
        ("wrong_item", 14, "CLM-WINDOW-SHORTAGE-14D"),
        ("quality", 30, "CLM-WINDOW-QUALITY-30D"),
    ],
)
def test_window_boundaries(claim_type: str, limit: int, rule_id: str) -> None:
    inside = ev(claims(claim_type=claim_type, reported_at=_days(limit)))  # exactly limit days
    assert inside.decision != "reject"
    assert rule_id not in inside.rule_ids
    outside = ev(claims(claim_type=claim_type, reported_at=_days(limit + 1)))
    assert outside.decision == "reject"
    assert rule_id in outside.rule_ids
    assert outside.reasons


def test_windows_do_not_apply_to_other_claim_types() -> None:
    assert ev(claims(claim_type="quality", reported_at=_days(20))).decision != "reject"
    assert ev(claims(claim_type="shortage", reported_at=_days(10))).decision != "reject"
    assert ev(claims(claim_type="damage", reported_at=_days(10))).decision == "reject"


def test_same_day_report_is_in_window() -> None:
    assert ev(claims(reported_at=DELIVERED)).decision == "auto_approve"


# --- evidence, sender -------------------------------------------------------------------------
def test_damage_without_photos_needs_info() -> None:
    v = ev(claims(evidence_photos_count=0))
    assert v.decision == "needs_info"
    assert "CLM-EVIDENCE-PHOTOS" in v.rule_ids
    assert set(v.ask_for) == {"photos_of_cartons", "photos_of_items", "shipping_marks"}


def test_other_claim_types_do_not_need_photos() -> None:
    v = ev(claims(claim_type="shortage", evidence_photos_count=0))
    assert v.decision != "needs_info"


def test_unverified_sender_escalates_first() -> None:
    v = ev(claims(sender_verified=False))
    assert v.decision == "escalate"
    assert v.rule_ids[0] == "CLM-SENDER-VERIFIED"


def test_unverified_sender_beats_window_and_photo_rules() -> None:
    v = ev(claims(sender_verified=False, reported_at=_days(40), evidence_photos_count=0))
    assert v.decision == "escalate"


def test_window_reject_beats_missing_photos() -> None:
    v = ev(claims(reported_at=_days(9), evidence_photos_count=0))
    assert v.decision == "reject"
    assert "CLM-WINDOW-DAMAGE-7D" in v.rule_ids


# --- bands (USD, fx 1) ------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("amount", "decision", "approvers"),
    [
        ("0.01", "auto_approve", set()),
        ("200.00", "auto_approve", set()),
        ("200.01", "needs_approval", {"supervisor"}),
        ("2000.00", "needs_approval", {"supervisor"}),
        ("2000.01", "needs_approval", {"finance", "supervisor"}),
        ("50000.00", "needs_approval", {"finance", "supervisor"}),
    ],
)
def test_amount_band_boundaries(amount: str, decision: str, approvers: set[str]) -> None:
    v = ev(usd_claim(amount))
    assert v.decision == decision
    assert v.approvers == frozenset(approvers)


def test_band_uses_fx_snapshot() -> None:
    # EUR 185.18 x 1.08 = USD 199.99 -> auto ; EUR 185.19 x 1.08 = USD 200.01 -> supervisor
    assert ev(claim_amount("185.18")).decision == "auto_approve"
    assert ev(claim_amount("185.19")).decision == "needs_approval"
    # same EUR amount, weaker EUR -> back in the auto band
    assert ev(claim_amount("185.19", fx_to_usd=Decimal("1.00"))).decision == "auto_approve"


# --- anti-splitting ---------------------------------------------------------------------------
def test_anti_splitting_30_day_cap() -> None:
    ok = ev(usd_claim("200.00", auto_approved_last_30d=usd("400.00")))  # exactly 600
    assert ok.decision == "auto_approve"
    over = ev(usd_claim("200.00", auto_approved_last_30d=usd("400.01")))
    assert over.decision == "needs_approval"
    assert over.approvers == frozenset({"supervisor"})
    assert "CLM-AUTO-BAND-USD200" not in over.rule_ids


def test_anti_splitting_in_eur_uses_usd_equivalent() -> None:
    # 150 EUR = 162 USD ; 400 EUR + 150 EUR = 550 EUR = 594 USD <= 600
    ok = ev(claim_amount("150.00", auto_approved_last_30d=eur("400.00")))
    assert ok.decision == "auto_approve"
    # 450 + 150 = 600 EUR = 648 USD > 600
    over = ev(claim_amount("150.00", auto_approved_last_30d=eur("450.00")))
    assert over.decision == "needs_approval"


# --- Q3: flags only add approvers -------------------------------------------------------------
@pytest.mark.parametrize(
    ("amount", "approvers", "level"),
    [
        ("1.00", {"finance"}, "finance"),
        ("200.00", {"finance"}, "finance"),
        ("200.01", {"finance", "supervisor"}, "finance+supervisor"),
        ("2000.00", {"finance", "supervisor"}, "finance+supervisor"),
        ("2000.01", {"finance", "supervisor"}, "finance+supervisor"),
        ("9000.00", {"finance", "supervisor"}, "finance+supervisor"),
    ],
)
def test_credit_hold_adds_finance_and_never_auto(
    amount: str, approvers: set[str], level: str
) -> None:
    v = ev(usd_claim(amount, buyer_flags=["credit_hold"]))
    assert v.decision == "needs_approval"
    assert v.approvers == frozenset(approvers)
    assert v.approval_level == level
    assert "REF-CREDIT-HOLD" in v.rule_ids


def test_credit_hold_over_anti_splitting_cap_has_both_keys() -> None:
    v = ev(usd_claim("100.00", auto_approved_last_30d=usd("550.00"), buyer_flags=["credit_hold"]))
    assert v.approvers == frozenset({"finance", "supervisor"})


def test_credit_hold_does_not_rescue_a_reject() -> None:
    v = ev(claims(reported_at=_days(30), buyer_flags=["credit_hold"]))
    assert v.decision == "reject"
    assert v.approvers == frozenset()


def test_unknown_and_vip_flags_do_not_change_the_verdict() -> None:
    base = ev(claims())
    flagged = ev(claims(buyer_flags=["vip", "something_else"]))
    assert (flagged.decision, flagged.approvers) == (base.decision, base.approvers)


def test_multiple_flags_are_unioned() -> None:
    v = ev(claims(buyer_flags=["vip", "credit_hold", "credit_hold"]))
    assert v.approvers == frozenset({"finance"})


# --- verdict shape ----------------------------------------------------------------------------
def test_verdict_shape_and_rule_order() -> None:
    v = ev(claim_amount("1150.00", buyer_flags=["credit_hold"]))
    assert v.policy_id == "claims_refunds"
    # F2 bumped the declared version (the new one is pinned in test_claims_refunds_no_claim)
    assert v.policy_version.startswith("2026.12.4+")  # bumped for the credit-note default (M5.2b)
    assert isinstance(v.rule_ids, tuple)
    assert isinstance(v.approvers, frozenset)
    # compute and modifier rules fire before the terminal band rule, in file order
    ids = list(v.rule_ids)
    assert ids.index("CLM-ELIGIBLE-AMOUNT") < ids.index("REF-CREDIT-HOLD")
    assert ids.index("REF-CREDIT-HOLD") < ids.index("REF-SUPERVISOR-BAND")
    assert isinstance(v.computed["eligible_amount"], Money)


def test_verdict_is_frozen() -> None:
    v = ev(claims())
    with pytest.raises((AttributeError, TypeError, ValueError)):
        v.decision = "reject"


def test_evaluation_is_deterministic_and_pure() -> None:
    f = claims(buyer_flags=["credit_hold"])
    assert ev(f) == ev(f)
    assert f.buyer_flags == ["credit_hold"]


def test_facts_require_fx_snapshot() -> None:
    from policy_testkit import FACTS
    from pydantic import ValidationError

    kwargs = claims().model_dump()
    del kwargs["fx_to_usd"]
    with pytest.raises(ValidationError):
        FACTS.ClaimsRefundsFacts(**kwargs)


def test_wrong_facts_type_is_policy_error() -> None:
    from policy_testkit import cancellation

    with pytest.raises(P.PolicyError):
        evaluate("claims_refunds", cancellation())
