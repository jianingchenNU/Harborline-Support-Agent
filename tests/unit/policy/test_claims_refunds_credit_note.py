# ruff: noqa: PT018
"""claims_refunds 2026.12.4: a credit note is the default resolution of a claim below USD 500
(M5.2b; spec Q1 decided v1.1.2; owner 2026-12-17, ruling 2 of 2026-12-18).

Quoted rulings:
- plan M5.2b: "New claims_refunds rule (version 2026.12.4): for claim types other than
  overpayment with usd(eligible_amount) < 500, resolution: credit_note. The CLM SOPs then
  propose issue_credit_note, plus create_claim when there is no claim yet. The
  kb/statements.yaml entry becomes class engine, without pending."
- owner ruling 2 (2026-12-18): "Claims of USD 500 or more: propose what the buyer asked for (a
  credit note when they did not say)." The engine has no input for what the buyer asked for, so
  at USD 500 or more it states NO resolution (`resolution is None`): the choice belongs to the
  SOP (tests/integration/test_sop_claims.py), and the default is advisory
  (tests/unit/commerce_mcp/test_credit_note_default_advisory.py).

Decisions pinned here (see the report): the rule id is `CLM-CREDIT-NOTE-BELOW-USD500` (named
like `CLM-AUTO-BAND-USD200`; the statements register points at it) and it appears in the
verdict's `rule_ids` whenever it set the resolution; the bound is strict (exactly USD 500.00
is not below); the eligible amount is the verdict's own `computed["eligible_amount"]` and its
USD value is `amount / 10**exp * fx_to_usd` (exact decimal arithmetic, no rounding).
"""

from __future__ import annotations

import re
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from policy_testkit import DELIVERED, FX_EUR, claim_amount, claims, eur, evaluate, usd

from common.money import Money

RULE = "CLM-CREDIT-NOTE-BELOW-USD500"
NON_OVERPAYMENT = ["damage", "shortage", "wrong_item", "quality"]
SETTINGS = settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])


def ev(**over: Any) -> Any:
    return evaluate("claims_refunds", claims(**over))


def usd_claim(text: str, **over: Any) -> Any:
    """requested == affected == USD `text`, fx 1; paid large enough for the cumulative cap."""
    amount = usd(text)
    base: dict[str, Any] = {
        "requested_amount": amount,
        "affected_lines_value": amount,
        "paid_amount": usd("100000.00"),
        "already_refunded_or_credited": usd("0.00"),
        "auto_approved_last_30d": usd("0.00"),
        "fx_to_usd": Decimal(1),
    }
    base.update(over)
    return ev(**base)


def test_the_policy_version_is_2026_12_4() -> None:
    v = usd_claim("96.00")
    assert re.fullmatch(r"2026\.12\.4\+[0-9a-f]{12}", v.policy_version), v.policy_version


# --- the boundary ------------------------------------------------------------------------------
@pytest.mark.parametrize("claim_type", NON_OVERPAYMENT)
def test_a_claim_just_below_usd_500_resolves_to_a_credit_note(claim_type: str) -> None:
    v = usd_claim("499.99", claim_type=claim_type, evidence_photos_count=2)
    assert v.decision == "needs_approval" and v.approvers == {"supervisor"}
    assert v.resolution == "credit_note"
    assert RULE in v.rule_ids


@pytest.mark.parametrize("claim_type", NON_OVERPAYMENT)
def test_a_claim_of_exactly_usd_500_states_no_resolution(claim_type: str) -> None:
    v = usd_claim("500.00", claim_type=claim_type, evidence_photos_count=2)
    assert v.decision == "needs_approval" and v.approvers == {"supervisor"}
    assert v.resolution is None  # the buyer's request decides at the SOP, not the engine
    assert RULE not in v.rule_ids


def test_the_bound_is_in_usd_not_in_the_order_currency() -> None:
    # EUR 462.96 x 1.08 = USD 499.9968 (below); EUR 462.97 x 1.08 = USD 500.0076 (not below)
    below = ev(**dict(requested_amount=eur("462.96"), affected_lines_value=eur("462.96")))
    at_or_above = ev(**dict(requested_amount=eur("462.97"), affected_lines_value=eur("462.97")))
    assert below.resolution == "credit_note" and RULE in below.rule_ids
    assert at_or_above.resolution is None and RULE not in at_or_above.rule_ids
    # EUR 500 is USD 540: well above although the number is 500
    assert (
        ev(**dict(requested_amount=eur("500.00"), affected_lines_value=eur("500.00"))).resolution
        is None
    )


def test_the_eligible_amount_decides_not_the_requested_one() -> None:
    # asked for USD 900 but only USD 300 of lines were affected: eligible = min = USD 300
    v = usd_claim("300.00", requested_amount=usd("900.00"))
    assert v.computed["eligible_amount"] == usd("300.00")
    assert v.resolution == "credit_note"
    # asked for USD 300 of USD 900 affected lines: eligible = 300
    w = usd_claim("900.00", requested_amount=usd("300.00"))
    assert w.computed["eligible_amount"] == usd("300.00") and w.resolution == "credit_note"


# --- the auto band and the modifiers keep their verdicts -------------------------------------
def test_an_auto_approved_small_claim_is_a_credit_note() -> None:
    v = ev()  # the shared fixture: damage EUR 96, in window, 2 photos
    assert v.decision == "auto_approve" and v.resolution == "credit_note"
    assert "CLM-AUTO-BAND-USD200" in v.rule_ids and RULE in v.rule_ids


def test_a_small_claim_that_cannot_be_auto_approved_is_still_a_credit_note() -> None:
    # the anti-splitting cap blocks the auto band (USD 600 already auto-approved in 30 days)
    v = ev(auto_approved_last_30d=eur("600.00"))
    assert v.decision == "needs_approval" and v.approvers == {"supervisor"}
    assert "CLM-AUTO-BAND-USD200" not in v.rule_ids
    assert v.resolution == "credit_note" and RULE in v.rule_ids


def test_credit_hold_adds_finance_to_the_supervisor_and_the_resolution_is_unchanged() -> None:
    v = claim_amount("250.00", buyer_flags=["credit_hold"])
    out = evaluate("claims_refunds", v)
    # EUR 250 = USD 270 is above the USD 200 auto band: supervisor band + credit hold = both keys
    assert out.decision == "needs_approval" and out.approvers == {"finance", "supervisor"}
    assert out.resolution == "credit_note"


def test_no_resolution_without_an_approve_or_auto_decision() -> None:
    # a rejected claim (cap, window, rejected status) carries no resolution to propose
    v = ev(claim_status="rejected")
    assert v.decision == "reject" and v.resolution is None
    late = ev(reported_at=DELIVERED + timedelta(days=9))
    assert late.decision == "reject" and late.resolution is None
    capped = ev(already_refunded_or_credited=eur("18400.00"))
    assert capped.decision == "reject" and capped.resolution is None
    unverified = ev(sender_verified=False)
    assert unverified.decision == "escalate" and unverified.resolution is None


def test_the_credit_note_rule_comes_after_the_rejecting_rules() -> None:
    v = ev(requested_amount=eur("96.00"), affected_lines_value=eur("96.00"))
    ids = list(v.rule_ids)
    assert ids.index("CLM-ELIGIBLE-AMOUNT") < ids.index(RULE)


# --- an overpayment is unaffected ----------------------------------------------------------------
@pytest.mark.parametrize("minor", [9_600, 49_999, 50_000, 120_000])
def test_an_overpayment_never_gets_the_credit_note_default(minor: int) -> None:
    amount = Money(amount_minor=minor, currency="USD")
    v = ev(
        claim_type="overpayment",
        delivered_at=None,
        evidence_photos_count=0,
        requested_amount=amount,
        affected_lines_value=amount,
        paid_amount=usd("100000.00"),
        already_refunded_or_credited=usd("0.00"),
        auto_approved_last_30d=usd("0.00"),
        fx_to_usd=Decimal(1),
    )
    assert v.decision == "needs_approval" and v.approvers == {"supervisor"}
    assert v.resolution is None and RULE not in v.rule_ids


# --- properties over amounts, currencies and the FX snapshot ------------------------------------
CURRENCIES = st.sampled_from(["EUR", "USD", "GBP"])
FX = st.integers(min_value=50, max_value=200).map(lambda n: Decimal(n) / 100)
BOUNDARY = st.sampled_from([49_998, 49_999, 50_000, 50_001, 50_002])  # USD cents around 500.00


def usd_value(minor: int, fx: Decimal) -> Decimal:
    return Decimal(minor).scaleb(-2) * fx


def claim_facts(minor: int, currency: str, fx: Decimal, claim_type: str, flags: list[str]) -> Any:
    amount = Money(amount_minor=minor, currency=currency)
    return claims(
        claim_type=claim_type,
        evidence_photos_count=2,
        requested_amount=amount,
        affected_lines_value=amount,
        paid_amount=Money(amount_minor=minor * 10 + 10**9, currency=currency),
        already_refunded_or_credited=Money(amount_minor=0, currency=currency),
        auto_approved_last_30d=Money(amount_minor=0, currency=currency),
        buyer_flags=flags,
        fx_to_usd=fx,
        reported_at=DELIVERED + timedelta(days=1),
    )


@SETTINGS
@given(
    minor=st.integers(min_value=1, max_value=10**8),
    currency=CURRENCIES,
    fx=FX,
    claim_type=st.sampled_from(NON_OVERPAYMENT),
    flags=st.sampled_from([[], ["credit_hold"]]),
)
def test_below_usd_500_is_a_credit_note_and_at_or_above_states_none(
    minor: int, currency: str, fx: Decimal, claim_type: str, flags: list[str]
) -> None:
    v = evaluate("claims_refunds", claim_facts(minor, currency, fx, claim_type, flags))
    assert v.decision in {"auto_approve", "needs_approval"}  # in window, paid, verified
    value = usd_value(minor, fx)
    if value < 500:
        assert v.resolution == "credit_note" and RULE in v.rule_ids
    else:
        assert v.resolution is None and RULE not in v.rule_ids


@SETTINGS
@given(cents=BOUNDARY, flags=st.sampled_from([[], ["credit_hold"]]))
def test_the_boundary_is_exactly_usd_500_00(cents: int, flags: list[str]) -> None:
    v = evaluate("claims_refunds", claim_facts(cents, "USD", Decimal(1), "damage", flags))
    assert (v.resolution == "credit_note") is (cents < 50_000)


@SETTINGS
@given(
    minor=st.integers(min_value=1, max_value=10**8),
    currency=CURRENCIES,
    fx=FX,
    flags=st.sampled_from([[], ["credit_hold"]]),
)
def test_an_overpayment_never_resolves_by_the_default(
    minor: int, currency: str, fx: Decimal, flags: list[str]
) -> None:
    amount = Money(amount_minor=minor, currency=currency)
    facts = claims(
        claim_type="overpayment",
        delivered_at=None,
        evidence_photos_count=0,
        requested_amount=amount,
        affected_lines_value=amount,
        paid_amount=Money(amount_minor=minor * 10 + 10**9, currency=currency),
        already_refunded_or_credited=Money(amount_minor=0, currency=currency),
        auto_approved_last_30d=Money(amount_minor=0, currency=currency),
        buyer_flags=flags,
        fx_to_usd=fx,
    )
    v = evaluate("claims_refunds", facts)
    assert v.resolution is None and RULE not in v.rule_ids


def test_the_shared_fx_fixture_is_the_one_these_numbers_assume() -> None:
    assert Decimal("1.08") == FX_EUR
