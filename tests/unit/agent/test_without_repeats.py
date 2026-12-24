"""M8.3: one wish read as two subtasks opens one claim and pays it out once."""

from __future__ import annotations

from typing import Any

from agent.sop.steps import without_repeats


def claim(description: str, qty: int = 12) -> dict[str, Any]:
    lines = [{"sku": "P-510", "qty_affected": qty}]
    payload = {"so_no": "SO-1", "type": "damage", "lines": lines, "description": description}
    return {"action_type": "create_claim", "sop_ordinal": len(description), "payload": payload}


def payout(kind: str, claim_id: str | None) -> dict[str, Any]:
    amount = {"amount_minor": 14400, "currency": "EUR"}
    return {
        "action_type": kind,
        "payload": {"so_no": "SO-1", "claim_id": claim_id, "amount": amount},
    }


def test_the_same_claim_and_its_payout_are_kept_once() -> None:
    first = claim("12 vases broken")
    assert without_repeats([first, claim("broken vases")]) == [first]
    credit = payout("issue_credit_note", "CLM-1")
    assert without_repeats([credit, payout("issue_refund", "CLM-1")]) == [credit]


def test_different_wishes_are_all_kept() -> None:
    wishes = [claim("a"), claim("b", qty=3), payout("issue_credit_note", "CLM-1")]
    wishes += [payout("issue_credit_note", "CLM-2"), payout("issue_refund", None)]
    assert without_repeats(wishes) == wishes
