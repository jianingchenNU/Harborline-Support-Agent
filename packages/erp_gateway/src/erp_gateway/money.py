"""Exact conversion between Odoo monetary floats and `Money` (int minor units).

Odoo's JSON-2 API returns monetary fields as floats in currency units. `repr()` of a float is
the shortest string that round-trips, so `Decimal(repr(x))` recovers the value Odoo stored
(rounded to the currency) without binary noise; anything finer than the currency's minor unit
raises `PrecisionError` instead of being rounded silently.
"""

from __future__ import annotations

from decimal import Decimal

from common.money import Money, NonFiniteError

SEEDED_CURRENCIES: tuple[str, ...] = ("USD", "EUR", "GBP", "AUD", "JPY", "BHD")


def from_odoo(amount: float | int, currency: str) -> Money:
    if isinstance(amount, bool) or not isinstance(amount, (int, float)):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError(f"expected an Odoo float amount, got {type(amount).__name__}")
    value = float(amount)
    if value != value or value in (float("inf"), float("-inf")):
        raise NonFiniteError(f"non-finite amount {value!r}")
    return Money.from_decimal(Decimal(repr(value)), currency)


def to_odoo(money: Money) -> float:
    return float(money.to_decimal())


__all__ = ["SEEDED_CURRENCIES", "from_odoo", "to_odoo"]
