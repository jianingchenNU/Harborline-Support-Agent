"""Shared helpers for the policy tests. `policy` is imported dynamically so the tests fail with
ImportError/AttributeError (not type errors) while the implementation is missing (M2.2).

Assumed API (see the M2.2 test report): policy.{load_policy, PolicyRegistry, default_registry,
evaluate, PolicyError, PolicyVerdict}, policy.facts.{ClaimsRefundsFacts, CancellationFacts,
OrderChangeFacts}, policy.sanctions.is_sanctioned."""

from __future__ import annotations

import importlib
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from common.money import Money

P: Any = importlib.import_module("policy")
FACTS: Any = importlib.import_module("policy.facts")

DELIVERED = date(2026, 12, 5)
REPORTED = date(2026, 12, 8)
FX_EUR = Decimal("1.08")
ALL_STATUSES = [
    "PENDING_DEPOSIT",
    "IN_PRODUCTION",
    "READY_TO_SHIP",
    "ON_HOLD",
    "SHIPPED",
    "ARRIVED",
    "DELIVERED",
    "CANCELLED",
]


def eur(text: str) -> Money:
    return Money.from_decimal(text, "EUR")


def usd(text: str) -> Money:
    return Money.from_decimal(text, "USD")


def policies_dir() -> Path:
    return Path(P.__file__).resolve().parent / "policies"


def claims(**over: Any) -> Any:
    base: dict[str, Any] = {
        "claim_type": "damage",
        "order_status": "DELIVERED",
        "delivered_at": DELIVERED,
        "reported_at": REPORTED,
        "evidence_photos_count": 2,
        "requested_amount": eur("96.00"),
        "affected_lines_value": eur("96.00"),
        "paid_amount": eur("18400.00"),
        "already_refunded_or_credited": eur("0.00"),
        "auto_approved_last_30d": eur("0.00"),
        "buyer_flags": [],
        "sender_verified": True,
        "fx_to_usd": FX_EUR,
    }
    base.update(over)
    return FACTS.ClaimsRefundsFacts(**base)


def claim_amount(text: str, **over: Any) -> Any:
    """Claim where requested == affected == EUR `text`."""
    return claims(requested_amount=eur(text), affected_lines_value=eur(text), **over)


def cancellation(**over: Any) -> Any:
    base: dict[str, Any] = {
        "order_status": "IN_PRODUCTION",
        "affected_lines_value": eur("1000.00"),
        "buyer_flags": [],
        "sender_verified": True,
        "fx_to_usd": FX_EUR,
    }
    base.update(over)
    return FACTS.CancellationFacts(**base)


def order_change(**over: Any) -> Any:
    base: dict[str, Any] = {
        "order_status": "IN_PRODUCTION",
        "change_kind": "qty",
        "value_delta": eur("100.00"),
        "destination_country": None,
        "buyer_flags": [],
        "sender_verified": True,
        "fx_to_usd": FX_EUR,
    }
    base.update(over)
    return FACTS.OrderChangeFacts(**base)


def evaluate(policy_id: str, facts: Any, **kw: Any) -> Any:
    return P.evaluate(policy_id, facts, **kw)


def write_policy(
    path: Path,
    rules: str,
    *,
    policy_id: str = "cancellation",
    version: str = "t.1",
    extra_top: str = "",
    evaluation: str = "first_terminal_match",
    tests: str = "",
) -> Path:
    """Write a small policy file. `rules` is the YAML list body (already indented by 2)."""
    text = (
        f"policy_id: {policy_id}\n"
        f'version: "{version}"\n'
        "currency_basis: USD\n"
        f"{extra_top}"
        f"rules:\n{rules}\n"
        f"evaluation: {evaluation}\n"
        f"{tests}"
    )
    path.write_text(text)
    return path


FALLBACK = (
    "  - id: R-FALLBACK\n"
    "    when: \"order_status == 'PENDING_DEPOSIT' or order_status != 'PENDING_DEPOSIT'\"\n"
    "    then: { decision: needs_info, ask_for: [x] }\n"
)


def rule(rule_id: str, when: str, then: str = "{ decision: reject, reason: r }") -> str:
    return f'  - id: {rule_id}\n    when: "{when}"\n    then: {then}\n'


def compute_rule(rule_id: str, **names: str) -> str:
    body = "".join(f'      {k}: "{v}"\n' for k, v in names.items())
    return f"  - id: {rule_id}\n    compute:\n{body}"
