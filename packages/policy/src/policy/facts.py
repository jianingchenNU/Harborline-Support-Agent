"""Typed policy inputs. Facts come from gateway reads (ERP data), never from email text or the
request payload; amounts are Money (int minor units), the FX snapshot is a Decimal."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, field_validator

from common.money import Money


class _Facts(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    order_status: str
    buyer_flags: list[str]
    sender_verified: bool
    # USD per 1 unit of the order currency, snapshotted at decision time (currency_basis USD).
    fx_to_usd: Decimal

    @field_validator("fx_to_usd", mode="before")
    @classmethod
    def _fx_not_float(cls, v: object) -> object:
        if isinstance(v, float):
            raise ValueError("fx_to_usd must be Decimal or str, never float")
        return v

    @field_validator("fx_to_usd")
    @classmethod
    def _fx_positive(cls, v: Decimal) -> Decimal:
        if not v.is_finite() or v <= 0:
            raise ValueError("fx_to_usd must be a finite positive number")
        return v


class ClaimsRefundsFacts(_Facts):
    claim_type: str  # damage | shortage | wrong_item | quality | overpayment
    delivered_at: date | None  # None for claims that do not depend on delivery (overpayment)
    reported_at: date
    evidence_photos_count: int
    requested_amount: Money
    affected_lines_value: Money  # from order lines (SOP), never from email text
    paid_amount: Money
    already_refunded_or_credited: Money  # cumulative
    auto_approved_last_30d: Money  # cumulative per buyer (anti-splitting)
    # The ERP state of the claim being paid out (draft | submitted | approved | resolved |
    # rejected); None for an overpayment/settlement refund or credit that names no claim.
    claim_status: str | None = None


class CancellationFacts(_Facts):
    affected_lines_value: Money


class OrderChangeFacts(_Facts):
    change_kind: str  # qty | ship_to | ...
    value_delta: Money
    destination_country: str | None


FACTS_BY_POLICY: dict[str, type[_Facts]] = {
    "claims_refunds": ClaimsRefundsFacts,
    "cancellation": CancellationFacts,
    "order_change": OrderChangeFacts,
}

PolicyFacts = _Facts

__all__ = [
    "FACTS_BY_POLICY",
    "CancellationFacts",
    "ClaimsRefundsFacts",
    "OrderChangeFacts",
    "PolicyFacts",
]
