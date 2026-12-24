"""M7b.6: the sentence that says what an approval does and whether money moves."""

from __future__ import annotations

from typing import Any

import pytest

from api.console.effects import EFFECTS, approval_effect
from policy.actions import TIERS


def action(kind: str, minor: int | None = None, **more: Any) -> dict[str, Any]:
    amount = {} if minor is None else {"amount": {"amount_minor": minor, "currency": "GBP"}}
    return {"action_type": kind, "payload": amount, **more}


def test_every_action_type_has_a_sentence() -> None:
    assert set(EFFECTS) == set(TIERS)


FEE = {"computed": {"fee": {"amount_minor": 15000, "currency": "EUR"}}}


@pytest.mark.parametrize(
    ("proposed", "verdict", "keys", "after_claim", "text"),
    [
        (
            action("create_claim", follow_up="money"), None, 1, False,
            "Step 1 of 2: registers the claim, no money moves.",
        ),
        (
            action("issue_credit_note", 46944), None, 1, True,
            "Step 2 of 2: issues a credit note of GBP 469.44.",
        ),
        (
            action("issue_credit_note", 115000), None, 1, False,
            "Issues a credit note of GBP 1,150.00.",
        ),
        (
            action("issue_refund", 240000), None, 2, False,
            "Refunds GBP 2,400.00 to the buyer. Money moves only after the second approval.",
        ),
        (
            action("cancel_order"), FEE, 1, False,
            "Cancels the order and invoices a cancellation fee of EUR 150.00, no money moves.",
        ),
    ],
    ids=["claim", "money after the claim", "money alone", "two keys", "cancellation"],
)  # fmt: skip
def test_the_sentence(
    proposed: dict[str, Any], verdict: Any, keys: int, after_claim: bool, text: str
) -> None:
    assert approval_effect([proposed], [verdict], keys=keys, after_claim=after_claim) == text
