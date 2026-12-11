from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from common import money as money_mod
from common.money import (
    CurrencyMismatchError,
    Money,
    PrecisionError,
    UnknownCurrencyError,
    convert,
    minor_units,
)

CURRENCIES = ["USD", "EUR", "GBP", "AUD", "CNY", "JPY", "KWD"]
amounts = st.integers(min_value=-(10**12), max_value=10**12)
currencies = st.sampled_from(CURRENCIES)


@st.composite
def moneys(draw: st.DrawFn, currency: str | None = None) -> Money:
    return Money(amount_minor=draw(amounts), currency=currency or draw(currencies))


@pytest.mark.parametrize(
    ("code", "exp"),
    [("USD", 2), ("EUR", 2), ("GBP", 2), ("AUD", 2), ("CNY", 2), ("JPY", 0), ("KWD", 3)],
)
def test_minor_units(code: str, exp: int) -> None:
    assert minor_units(code) == exp


@pytest.mark.parametrize("code", ["XXX1", "usd", "", "ZZZ"])
def test_minor_units_unknown(code: str) -> None:
    with pytest.raises(UnknownCurrencyError):
        minor_units(code)


def test_unknown_currency_is_value_error() -> None:
    assert issubclass(UnknownCurrencyError, ValueError)


def test_money_construct() -> None:
    m = Money(amount_minor=1999, currency="USD")
    assert m.amount_minor == 1999
    assert m.currency == "USD"


def test_money_negative_allowed() -> None:
    assert Money(amount_minor=-5, currency="EUR").amount_minor == -5


def test_money_frozen() -> None:
    m = Money(amount_minor=1, currency="USD")
    with pytest.raises(ValidationError):
        m.amount_minor = 2  # pyright: ignore[reportAttributeAccessIssue]


@pytest.mark.parametrize("bad", [1.5, 2.0, True, False, "100", "1.00"])
def test_money_amount_strict(bad: object) -> None:
    with pytest.raises(ValidationError):
        Money.model_validate({"amount_minor": bad, "currency": "USD"})


@pytest.mark.parametrize("bad", ["usd", "Usd", "XYZ", "", "US", "DOLLAR"])
def test_money_currency_invalid(bad: str) -> None:
    with pytest.raises(ValidationError):
        Money(amount_minor=1, currency=bad)


def test_zero() -> None:
    z = Money.zero("JPY")
    assert z == Money(amount_minor=0, currency="JPY")


def test_from_decimal_exact() -> None:
    assert Money.from_decimal("12.34", "USD").amount_minor == 1234
    assert Money.from_decimal(Decimal("12.3"), "USD").amount_minor == 1230
    assert Money.from_decimal("500", "JPY").amount_minor == 500
    assert Money.from_decimal("1.234", "KWD").amount_minor == 1234
    assert Money.from_decimal("-0.05", "EUR").amount_minor == -5


def test_from_decimal_trailing_zeros_ok() -> None:
    assert Money.from_decimal("1.500", "USD").amount_minor == 150


@pytest.mark.parametrize(("value", "cur"), [("1.234", "USD"), ("0.5", "JPY"), ("1.2345", "KWD")])
def test_from_decimal_precision_error(value: str, cur: str) -> None:
    with pytest.raises(PrecisionError):
        Money.from_decimal(value, cur)


def test_precision_error_is_value_error() -> None:
    assert issubclass(PrecisionError, ValueError)


def test_from_decimal_float_type_error() -> None:
    with pytest.raises(TypeError):
        Money.from_decimal(1.5, "USD")  # pyright: ignore[reportArgumentType]


def test_from_decimal_unknown_currency() -> None:
    with pytest.raises(UnknownCurrencyError):
        Money.from_decimal("1", "ZZZ")


def test_quantize_default_half_even() -> None:
    assert Money.quantize(Decimal("0.125"), "USD").amount_minor == 12
    assert Money.quantize(Decimal("0.135"), "USD").amount_minor == 14


def test_quantize_rounding_modes() -> None:
    assert Money.quantize(Decimal("0.125"), "USD", ROUND_HALF_UP).amount_minor == 13
    assert Money.quantize(Decimal("0.129"), "USD", ROUND_DOWN).amount_minor == 12
    assert Money.quantize(Decimal("10.5"), "JPY").amount_minor == 10


def test_to_decimal() -> None:
    assert Money(amount_minor=1234, currency="USD").to_decimal() == Decimal("12.34")
    assert Money(amount_minor=1234, currency="JPY").to_decimal() == Decimal("1234")
    assert Money(amount_minor=-1234, currency="KWD").to_decimal() == Decimal("-1.234")


def test_add_sub_neg() -> None:
    a = Money(amount_minor=500, currency="USD")
    b = Money(amount_minor=200, currency="USD")
    assert a + b == Money(amount_minor=700, currency="USD")
    assert a - b == Money(amount_minor=300, currency="USD")
    assert -a == Money(amount_minor=-500, currency="USD")


def test_comparisons() -> None:
    a = Money(amount_minor=1, currency="USD")
    b = Money(amount_minor=2, currency="USD")
    assert a < b
    assert a <= b
    assert b > a
    assert b >= a
    assert a <= a
    assert a >= a
    assert not a > b


def test_equality_includes_currency() -> None:
    assert Money(amount_minor=100, currency="USD") != Money(amount_minor=100, currency="EUR")
    assert Money(amount_minor=100, currency="USD") == Money(amount_minor=100, currency="USD")


def test_mismatch_raises() -> None:
    usd = Money(amount_minor=1, currency="USD")
    eur = Money(amount_minor=1, currency="EUR")
    for op in (
        lambda: usd + eur,
        lambda: usd - eur,
        lambda: usd < eur,
        lambda: usd <= eur,
        lambda: usd > eur,
        lambda: usd >= eur,
    ):
        with pytest.raises(CurrencyMismatchError):
            op()


def test_mismatch_is_value_error() -> None:
    assert issubclass(CurrencyMismatchError, ValueError)


def test_convert_basic() -> None:
    m = Money(amount_minor=1000, currency="USD")
    out = convert(m, Decimal("7.25"), "CNY")
    assert out == Money(amount_minor=7250, currency="CNY")


def test_convert_to_zero_exponent() -> None:
    m = Money(amount_minor=1000, currency="USD")  # 10.00 USD
    assert convert(m, Decimal("150"), "JPY") == Money(amount_minor=1500, currency="JPY")


def test_convert_rounding() -> None:
    m = Money(amount_minor=1, currency="USD")  # 0.01
    assert convert(m, Decimal("0.5"), "EUR").amount_minor == 0  # 0.005 half-even
    assert convert(m, Decimal("0.5"), "EUR", ROUND_HALF_UP).amount_minor == 1


def test_convert_float_rate() -> None:
    with pytest.raises(TypeError):
        convert(Money.zero("USD"), 1.1, "EUR")  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("rate", [Decimal(0), Decimal("-1.5")])
def test_convert_bad_rate(rate: Decimal) -> None:
    with pytest.raises(ValueError, match=r".*"):
        convert(Money.zero("USD"), rate, "EUR")


@given(moneys())
def test_prop_decimal_roundtrip(m: Money) -> None:
    assert Money.from_decimal(m.to_decimal(), m.currency) == m


@given(st.data())
def test_prop_add_sub_inverse(data: st.DataObject) -> None:
    cur = data.draw(currencies)
    a, b = data.draw(moneys(cur)), data.draw(moneys(cur))
    assert (a + b) - b == a
    assert (a - b) + b == a


@given(st.data())
def test_prop_add_associative_commutative(data: st.DataObject) -> None:
    cur = data.draw(currencies)
    a, b, c = (data.draw(moneys(cur)) for _ in range(3))
    assert (a + b) + c == a + (b + c)
    assert a + b == b + a


@given(moneys(), moneys())
def test_prop_mixed_currency_raises(a: Money, b: Money) -> None:
    if a.currency != b.currency:
        with pytest.raises(CurrencyMismatchError):
            _ = a + b
        with pytest.raises(CurrencyMismatchError):
            _ = a < b


@given(moneys("USD"), st.sampled_from(["USD", "EUR", "GBP", "AUD", "CNY"]))
def test_prop_rate_one_preserves(m: Money, to: str) -> None:
    assert convert(m, Decimal(1), to).amount_minor == m.amount_minor


@given(
    amounts,
    amounts,
    st.decimals(min_value=Decimal("0.0001"), max_value=Decimal(1000), places=4),
    currencies,
    currencies,
)
def test_prop_convert_monotone(x: int, y: int, rate: Decimal, frm: str, to: str) -> None:
    lo, hi = sorted((x, y))
    a = convert(Money(amount_minor=lo, currency=frm), rate, to)
    b = convert(Money(amount_minor=hi, currency=frm), rate, to)
    assert a.amount_minor <= b.amount_minor


@given(moneys())
def test_prop_neg_involution(m: Money) -> None:
    assert (-m).__neg__() == m
    assert m + (-m) == Money.zero(m.currency)


# --- M0.7: non-finite inputs ---------------------------------------------------------------
NON_FINITE = ["NaN", "sNaN", "Infinity", "-Infinity"]


@pytest.mark.parametrize("raw", NON_FINITE)
def test_from_decimal_non_finite_decimal(raw: str) -> None:
    with pytest.raises(money_mod.NonFiniteError):
        Money.from_decimal(Decimal(raw), "USD")


@pytest.mark.parametrize("raw", NON_FINITE)
def test_from_decimal_non_finite_str(raw: str) -> None:
    with pytest.raises(money_mod.NonFiniteError):
        Money.from_decimal(raw, "USD")


@pytest.mark.parametrize("raw", NON_FINITE)
def test_quantize_non_finite(raw: str) -> None:
    with pytest.raises(money_mod.NonFiniteError):
        Money.quantize(Decimal(raw), "USD")


@pytest.mark.parametrize("raw", NON_FINITE)
def test_convert_non_finite_rate(raw: str) -> None:
    with pytest.raises(money_mod.NonFiniteError):
        convert(Money(amount_minor=100, currency="USD"), Decimal(raw), "EUR")


def test_non_finite_error_is_value_error() -> None:
    assert issubclass(money_mod.NonFiniteError, ValueError)
