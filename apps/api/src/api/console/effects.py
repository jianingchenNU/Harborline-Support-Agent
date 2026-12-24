"""What an approval does, in one sentence for the person who decides (M7b.6)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from common.money import Money

Action = Mapping[str, Any]
Verdict = Mapping[str, Any]
MONEY_ACTIONS = frozenset({"issue_credit_note", "issue_refund"})
CLAIM = "create_claim"


def _money(value: Any) -> str:
    amount = Money.model_validate(value)
    return f"{amount.currency} {amount.to_decimal():,f}"


def _cancel(_action: Action, verdict: Verdict) -> str:
    fee = (verdict.get("computed") or {}).get("fee")
    if not isinstance(fee, Mapping):
        return "cancels the order; the cancellation policy sets the fee"
    if Money.model_validate(fee).amount_minor == 0:
        return "cancels the order without a fee"
    return f"cancels the order and invoices a cancellation fee of {_money(fee)}"


EFFECTS: dict[str, Callable[[Action, Verdict], str]] = {
    "send_document": lambda _a, _v: "sends a document of the order to the buyer",
    CLAIM: lambda _a, _v: "registers the claim",
    "request_order_change": lambda _a, _v: "changes the order",
    "cancel_order": _cancel,
    "create_rma": lambda _a, _v: "registers the return of the goods",
    "update_contact": lambda _a, _v: "changes the data of a contact",
    "issue_credit_note": lambda a, _v: f"issues a credit note of {_money(a['payload']['amount'])}",
    "issue_refund": lambda a, _v: f"refunds {_money(a['payload']['amount'])} to the buyer",
}


def approval_effect(
    actions: Sequence[Action],
    verdicts: Sequence[Verdict | None],
    *,
    keys: int,
    after_claim: bool,
) -> str:
    """`keys`: how many approvals the request needs. `after_claim`: an earlier request of the same
    message registered the claim that this money belongs to."""
    parts = [
        EFFECTS[a["action_type"]](a, (verdicts[i] if i < len(verdicts) else None) or {})
        for i, a in enumerate(actions)
    ]
    text = " and ".join(parts)
    moves_money = any(a["action_type"] in MONEY_ACTIONS for a in actions)
    if not moves_money and "invoices" not in text:  # a fee is billed: that is not "no money"
        text += ", no money moves"
    if any(a.get("follow_up") for a in actions):
        text = f"Step 1 of 2: {text}"
    elif moves_money and after_claim:
        text = f"Step 2 of 2: {text}"
    else:
        text = text[:1].upper() + text[1:]
    if moves_money and keys > 1:
        text += ". Money moves only after the second approval"
    return f"{text}."


def registered_claim(earlier: Sequence[Sequence[Action]], actions: Sequence[Action]) -> bool:
    """Whether one of the `earlier` requests, all carried out, was step 1 for these `actions`."""
    orders = {a.get("so_no") for a in actions if a["action_type"] in MONEY_ACTIONS}
    return any(a.get("follow_up") and a.get("so_no") in orders for done in earlier for a in done)


__all__ = ["EFFECTS", "approval_effect", "registered_claim"]
