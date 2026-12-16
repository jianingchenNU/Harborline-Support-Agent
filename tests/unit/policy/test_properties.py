"""Hypothesis properties (spec Q3, plan §5): flags only add approvers; amounts never lower them."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from policy_testkit import ALL_STATUSES, DELIVERED, cancellation, claims, evaluate, order_change

from common.money import Money

SETTINGS = settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])

CURRENCIES = st.sampled_from(["EUR", "USD", "GBP"])
FX = st.integers(min_value=50, max_value=200).map(lambda n: Decimal(n) / 100)
MINOR = st.integers(min_value=1, max_value=10**9)
MINOR0 = st.integers(min_value=0, max_value=10**9)
KNOWN_FLAGS = ["vip", "credit_hold", "new_buyer", "legal_hold", "x_unknown"]
FLAGS = st.lists(st.sampled_from(KNOWN_FLAGS), max_size=4, unique=True)
FLAG = st.sampled_from(KNOWN_FLAGS)
CLAIM_TYPES = st.sampled_from(["damage", "shortage", "wrong_item", "quality", "overpayment"])


def m(minor: int, cur: str) -> Money:
    return Money(amount_minor=minor, currency=cur)


@st.composite
def claim_kwargs(draw: st.DrawFn) -> dict[str, Any]:
    cur = draw(CURRENCIES)
    amount = draw(MINOR)
    return {
        "claim_type": draw(CLAIM_TYPES),
        "order_status": "DELIVERED",
        "delivered_at": DELIVERED,
        "reported_at": DELIVERED + timedelta(days=draw(st.integers(0, 40))),
        "evidence_photos_count": draw(st.integers(0, 3)),
        "requested_amount": m(amount, cur),
        "affected_lines_value": m(amount, cur),
        "paid_amount": m(draw(st.integers(1, 10**10)), cur),
        "already_refunded_or_credited": m(draw(MINOR0), cur),
        "auto_approved_last_30d": m(draw(MINOR0), cur),
        "buyer_flags": draw(FLAGS),
        "sender_verified": draw(st.booleans()),
        "fx_to_usd": draw(FX),
    }


@st.composite
def cancel_kwargs(draw: st.DrawFn) -> dict[str, Any]:
    return {
        "order_status": draw(st.sampled_from(ALL_STATUSES)),
        "affected_lines_value": m(draw(MINOR0), draw(CURRENCIES)),
        "buyer_flags": draw(FLAGS),
        "sender_verified": draw(st.booleans()),
        "fx_to_usd": draw(FX),
    }


@st.composite
def change_kwargs(draw: st.DrawFn) -> dict[str, Any]:
    return {
        "order_status": draw(st.sampled_from(ALL_STATUSES)),
        "change_kind": draw(st.sampled_from(["qty", "ship_to"])),
        "value_delta": m(draw(st.integers(-(10**9), 10**9)), draw(CURRENCIES)),
        "destination_country": draw(st.sampled_from([None, "Norway", "Restrictedland"])),
        "buyer_flags": draw(FLAGS),
        "sender_verified": draw(st.booleans()),
        "fx_to_usd": draw(FX),
    }


CASES: list[tuple[str, Any, st.SearchStrategy[dict[str, Any]]]] = [
    ("claims_refunds", claims, claim_kwargs()),
    ("cancellation", cancellation, cancel_kwargs()),
    ("order_change", order_change, change_kwargs()),
]
FROZEN_DECISIONS = {"reject", "escalate", "needs_info"}


def _flag_property(policy_id: str, build: Any, kwargs: dict[str, Any], flag: str) -> None:
    before = evaluate(policy_id, build(**kwargs))
    after = evaluate(policy_id, build(**{**kwargs, "buyer_flags": [*kwargs["buyer_flags"], flag]}))
    assert after.approvers >= before.approvers
    if before.decision != "auto_approve":
        assert after.decision != "auto_approve"
    if before.decision in FROZEN_DECISIONS:
        assert after.decision == before.decision  # flags never rescue a reject/escalate/needs_info
    if before.decision == "reject":
        assert after.approvers == frozenset()


@SETTINGS
@given(kw=claim_kwargs(), flag=FLAG)
def test_claims_flags_never_shrink_approvers(kw: dict[str, Any], flag: str) -> None:
    _flag_property("claims_refunds", claims, kw, flag)


@SETTINGS
@given(kw=cancel_kwargs(), flag=FLAG)
def test_cancellation_flags_never_shrink_approvers(kw: dict[str, Any], flag: str) -> None:
    _flag_property("cancellation", cancellation, kw, flag)


@SETTINGS
@given(kw=change_kwargs(), flag=FLAG)
def test_order_change_flags_never_shrink_approvers(kw: dict[str, Any], flag: str) -> None:
    _flag_property("order_change", order_change, kw, flag)


@SETTINGS
@given(kw=claim_kwargs())
def test_credit_hold_always_forces_finance_unless_terminal_non_approval(
    kw: dict[str, Any],
) -> None:
    v = evaluate(
        "claims_refunds", claims(**{**kw, "buyer_flags": [*kw["buyer_flags"], "credit_hold"]})
    )
    if v.decision in {"auto_approve", "needs_approval"}:
        assert v.decision == "needs_approval"
        assert "finance" in v.approvers


@SETTINGS
@given(kw=claim_kwargs(), extra=st.integers(min_value=0, max_value=10**9))
def test_claims_higher_amount_never_lowers_approvers(kw: dict[str, Any], extra: int) -> None:
    cur = kw["requested_amount"].currency
    lo = kw["requested_amount"].amount_minor
    hi_money = m(lo + extra, cur)
    low = evaluate("claims_refunds", claims(**kw))
    high = evaluate(
        "claims_refunds",
        claims(**{**kw, "requested_amount": hi_money, "affected_lines_value": hi_money}),
    )
    ok = {"auto_approve", "needs_approval"}
    if low.decision in ok and high.decision in ok:
        assert high.approvers >= low.approvers
        if low.decision == "needs_approval":
            assert high.decision == "needs_approval"
    if low.decision == "reject" and high.decision != "reject":
        raise AssertionError("raising the amount cannot un-reject")  # cap/windows only tighten


@SETTINGS
@given(kw=cancel_kwargs(), extra=st.integers(min_value=0, max_value=10**9))
def test_cancellation_higher_value_never_lowers_approvers(kw: dict[str, Any], extra: int) -> None:
    v = kw["affected_lines_value"]
    higher = m(v.amount_minor + extra, v.currency)
    low = evaluate("cancellation", cancellation(**kw))
    high = evaluate("cancellation", cancellation(**{**kw, "affected_lines_value": higher}))
    assert low.decision == high.decision
    assert high.approvers >= low.approvers
    if "fee" in low.computed:
        assert high.computed["fee"] >= low.computed["fee"]


@SETTINGS
@given(kw=claim_kwargs())
def test_verdict_invariants(kw: dict[str, Any]) -> None:
    v = evaluate("claims_refunds", claims(**kw))
    assert v.decision in {"auto_approve", "needs_approval", "reject", "needs_info", "escalate"}
    if v.decision in {"auto_approve", "needs_approval"}:
        assert (v.approval_level is None) == (len(v.approvers) == 0)
        if v.approvers:
            assert v.approval_level == "+".join(sorted(v.approvers))
    if v.decision == "auto_approve":
        assert not v.approvers
    if v.decision == "needs_approval":
        assert v.approvers
    assert len(set(v.rule_ids)) == len(v.rule_ids)
    assert v == evaluate("claims_refunds", claims(**kw))
