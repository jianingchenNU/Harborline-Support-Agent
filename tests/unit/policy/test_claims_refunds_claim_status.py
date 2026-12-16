"""claims_refunds: no payout on a rejected claim (M2 gate round 2, R1).

API assumption: `ClaimsRefundsFacts.claim_status: str | None = None` (the ERP's state of the
claim being paid out; None for an overpayment refund/credit that names no claim). The verdict for
claim_status "rejected" is `reject`; any other state leaves the verdict as it was."""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from policy_testkit import claims, evaluate

NOT_REJECTED = ["draft", "submitted", "approved", "resolved", None]


def ev(**over: Any) -> Any:
    return evaluate("claims_refunds", claims(**over))


def test_a_rejected_claim_cannot_be_paid_out() -> None:
    verdict = ev(claim_status="rejected")  # a small in-window damage claim: would auto-approve
    assert verdict.decision == "reject"
    assert verdict.approvers == frozenset()
    assert verdict.reasons  # says why


def test_a_rejected_claim_is_rejected_whatever_the_amount_or_the_flags() -> None:
    big = ev(claim_status="rejected", buyer_flags=["credit_hold"])
    assert big.decision == "reject"


@pytest.mark.parametrize("status", NOT_REJECTED)
def test_other_states_keep_the_verdict(status: str | None) -> None:
    assert ev(claim_status=status).decision == "auto_approve"
    assert ev(claim_status=status).rule_ids == ev().rule_ids


def test_the_status_is_optional() -> None:
    assert ev().decision == "auto_approve"  # existing callers do not pass it


@given(status=st.sampled_from(NOT_REJECTED))
def test_only_a_rejected_status_changes_the_verdict(status: str | None) -> None:
    assert ev(claim_status=status) == ev()
