"""cancellation and order_change policies, sanctions screening."""

from __future__ import annotations

import importlib
from typing import Any

import pytest
import yaml
from policy_testkit import (
    ALL_STATUSES,
    cancellation,
    eur,
    evaluate,
    order_change,
    policies_dir,
)

SANCTIONS: Any = importlib.import_module("policy.sanctions")

LATE = ["READY_TO_SHIP", "SHIPPED", "ARRIVED", "DELIVERED"]


def cx(**over: Any) -> Any:
    return evaluate("cancellation", cancellation(**over))


def oc(**over: Any) -> Any:
    return evaluate("order_change", order_change(**over))


# --- cancellation -----------------------------------------------------------------------------
def test_cancel_unverified_sender_escalates_whatever_the_status() -> None:
    for status in ALL_STATUSES:
        assert cx(order_status=status, sender_verified=False).decision == "escalate"


@pytest.mark.parametrize("status", ["SHIPPED", "ARRIVED", "DELIVERED", "CANCELLED"])
def test_cancel_after_shipping_is_rejected(status: str) -> None:
    v = cx(order_status=status)
    assert v.decision == "reject"
    assert v.approvers == frozenset()
    assert v.reasons


def test_cancel_pending_deposit_is_free_and_auto_eligible() -> None:
    v = cx(order_status="PENDING_DEPOSIT")
    assert v.decision == "auto_approve"
    assert v.approvers == frozenset()
    assert v.approval_level is None
    assert v.computed["fee"] == eur("0.00")


@pytest.mark.parametrize("status", ["IN_PRODUCTION", "READY_TO_SHIP"])
def test_cancel_in_production_costs_15_percent_and_needs_supervisor(status: str) -> None:
    v = cx(order_status=status, affected_lines_value=eur("1000.00"))
    assert v.decision == "needs_approval"
    assert v.approvers == frozenset({"supervisor"})
    assert v.approval_level == "supervisor"
    assert v.computed["fee"] == eur("150.00")


def test_cancel_fee_rounds_half_up() -> None:
    v = cx(order_status="IN_PRODUCTION", affected_lines_value=eur("0.10"))
    assert v.computed["fee"] == eur("0.02")


def test_cancel_on_hold_needs_both_keys() -> None:
    v = cx(order_status="ON_HOLD")
    assert v.decision == "needs_approval"
    assert v.approvers == frozenset({"supervisor", "finance"})
    assert v.approval_level == "finance+supervisor"
    assert "fee" in v.computed


@pytest.mark.parametrize(
    ("status", "approvers"),
    [
        ("PENDING_DEPOSIT", {"finance"}),
        ("IN_PRODUCTION", {"finance", "supervisor"}),
        ("READY_TO_SHIP", {"finance", "supervisor"}),
        ("ON_HOLD", {"finance", "supervisor"}),
    ],
)
def test_cancel_credit_hold_adds_finance_and_blocks_auto(status: str, approvers: set[str]) -> None:
    v = cx(order_status=status, buyer_flags=["credit_hold"])
    assert v.decision == "needs_approval"
    assert v.approvers == frozenset(approvers)
    assert any("CREDIT-HOLD" in r for r in v.rule_ids)


def test_cancel_credit_hold_does_not_rescue_a_reject() -> None:
    assert cx(order_status="SHIPPED", buyer_flags=["credit_hold"]).decision == "reject"


@pytest.mark.parametrize("status", ["PENDING_DEPOSIT", "IN_PRODUCTION", "READY_TO_SHIP", "ON_HOLD"])
def test_cancel_fee_present_when_not_rejected(status: str) -> None:
    v = cx(order_status=status)
    assert "fee" in v.computed
    assert v.computed["fee"].currency == "EUR"


# --- order change -----------------------------------------------------------------------------
def test_change_unverified_escalates() -> None:
    assert oc(sender_verified=False).decision == "escalate"


@pytest.mark.parametrize("status", [*LATE, "CANCELLED"])
def test_change_too_late_is_rejected(status: str) -> None:
    v = oc(order_status=status)
    assert v.decision == "reject"
    assert v.reasons


@pytest.mark.parametrize("status", ["PENDING_DEPOSIT", "IN_PRODUCTION", "ON_HOLD"])
@pytest.mark.parametrize("kind", ["qty", "ship_to"])
def test_change_before_ready_needs_supervisor(status: str, kind: str) -> None:
    v = oc(order_status=status, change_kind=kind)
    assert v.decision == "needs_approval"
    assert v.approvers == frozenset({"supervisor"})
    assert v.approval_level == "supervisor"


def test_change_credit_hold_adds_finance() -> None:
    v = oc(buyer_flags=["credit_hold"])
    assert v.approvers == frozenset({"supervisor", "finance"})
    assert v.approval_level == "finance+supervisor"


def test_change_to_sanctioned_destination_escalates_with_reason() -> None:
    v = oc(change_kind="ship_to", destination_country="Restrictedland")
    assert v.decision == "escalate"
    assert any("sanctions_hit" in r for r in v.reasons)


def test_change_sanctions_screening_is_case_insensitive() -> None:
    for name in ["restrictedland", "RESTRICTEDLAND", "RestrictedLand"]:
        v = oc(change_kind="ship_to", destination_country=name)
        assert v.decision == "escalate", name


def test_change_to_ordinary_destination_is_not_sanctioned() -> None:
    v = oc(change_kind="ship_to", destination_country="Norway")
    assert v.decision == "needs_approval"
    assert not any("sanctions_hit" in r for r in v.reasons)


def test_change_without_destination_skips_screening() -> None:
    assert oc(change_kind="qty", destination_country=None).decision == "needs_approval"


def test_sanctions_hit_beats_credit_hold_modifier() -> None:
    v = oc(change_kind="ship_to", destination_country="Restrictedland", buyer_flags=["credit_hold"])
    assert v.decision == "escalate"


# --- sanctions module -------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["Restrictedland", "restrictedland", "RESTRICTEDLAND"])
def test_is_sanctioned_true_case_insensitive(name: str) -> None:
    assert SANCTIONS.is_sanctioned(name) is True


@pytest.mark.parametrize("name", ["Norway", "Germany", "", "Restricted"])
def test_is_sanctioned_false(name: str) -> None:
    assert SANCTIONS.is_sanctioned(name) is False


def test_sanctions_file_lists_the_test_destination() -> None:
    text = (policies_dir() / "sanctions.yaml").read_text()
    assert "restrictedland" in text.lower()
    assert yaml.safe_load(text) is not None
