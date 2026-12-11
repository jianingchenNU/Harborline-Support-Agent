"""erp_gateway.money: exact float<->minor-unit conversion at the Odoo boundary (M1.5)."""

from __future__ import annotations

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from common.money import Money, NonFiniteError, PrecisionError
from erp_gateway.money import SEEDED_CURRENCIES, from_odoo, to_odoo


def test_seeded_currencies_cover_zero_two_and_three_decimal_currencies() -> None:
    assert set(SEEDED_CURRENCIES) == {"USD", "EUR", "GBP", "AUD", "JPY", "BHD"}


@pytest.mark.parametrize(
    ("amount", "currency", "minor"),
    [
        (1150.0, "EUR", 115000),
        (1150, "EUR", 115000),
        (0.1, "USD", 10),
        (19.99, "GBP", 1999),
        (12, "JPY", 12),
        (1.234, "BHD", 1234),
        (-5.5, "AUD", -550),
        (0, "EUR", 0),
    ],
)
def test_from_odoo_is_exact(amount: float, currency: str, minor: int) -> None:
    assert from_odoo(amount, currency) == Money(amount_minor=minor, currency=currency)


@pytest.mark.parametrize(("amount", "currency"), [(12.5, "JPY"), (1.234, "EUR"), (0.0001, "USD")])
def test_from_odoo_rejects_excess_precision(amount: float, currency: str) -> None:
    with pytest.raises(PrecisionError):
        from_odoo(amount, currency)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_from_odoo_rejects_non_finite(bad: float) -> None:
    with pytest.raises(NonFiniteError):
        from_odoo(bad, "EUR")


def test_from_odoo_rejects_bool() -> None:
    with pytest.raises(TypeError):
        from_odoo(True, "EUR")


def test_to_odoo_returns_float() -> None:
    out = to_odoo(Money(amount_minor=115000, currency="EUR"))
    assert isinstance(out, float)
    assert out == 1150.0
    assert to_odoo(Money(amount_minor=1234, currency="BHD")) == 1.234


@given(
    currency=st.sampled_from(SEEDED_CURRENCIES),
    minor=st.integers(min_value=-(10**12), max_value=10**12),
)
def test_round_trip_is_identity_for_every_seeded_currency(currency: str, minor: int) -> None:
    m = Money(amount_minor=minor, currency=currency)
    assert from_odoo(to_odoo(m), currency) == m
