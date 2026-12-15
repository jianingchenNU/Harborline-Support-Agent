"""Exact conversion between Odoo monetary floats and `Money` (int minor units).

Odoo's JSON-2 API returns monetary fields as floats in currency units. `repr()` of a float is
the shortest string that round-trips, so `Decimal(repr(x))` recovers the value Odoo stored
(rounded to the currency) without binary noise. Odoo's computed totals (e.g. 3 x 14.22) carry
float arithmetic noise of ~1e-15 relative; that is snapped to the minor unit. Anything finer
than the currency's minor unit beyond that tolerance raises `PrecisionError` instead of being
rounded silently.
"""

from __future__ import annotations

from decimal import Decimal

from common.money import Money, NonFiniteError, minor_units

SEEDED_CURRENCIES: tuple[str, ...] = ("USD", "EUR", "GBP", "AUD", "JPY", "BHD")

# Relative tolerance for binary float noise (a few ulps), far below any minor unit.
_NOISE = 1e-9


def from_odoo(amount: float | int, currency: str) -> Money:
    if isinstance(amount, bool) or not isinstance(amount, (int, float)):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError(f"expected an Odoo float amount, got {type(amount).__name__}")
    value = float(amount)
    if value != value or value in (float("inf"), float("-inf")):
        raise NonFiniteError(f"non-finite amount {value!r}")
    snapped = round(value, minor_units(currency))
    if snapped != value and abs(value - snapped) <= _NOISE * max(1.0, abs(value)):
        value = snapped
    return Money.from_decimal(Decimal(repr(value)), currency)


def to_odoo(money: Money) -> float:
    return float(money.to_decimal())


__all__ = ["SEEDED_CURRENCIES", "from_odoo", "to_odoo"]
