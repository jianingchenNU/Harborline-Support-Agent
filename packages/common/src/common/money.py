"""Money as integer minor units + ISO-4217 currency. Never float (AGENTS.md, risks B5)."""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal
from typing import Self

from pydantic import BaseModel, ConfigDict, StrictInt, field_validator

# ISO-4217 minor-unit exponents for currencies we expect to handle. Extend deliberately.
_MINOR_UNITS: dict[str, int] = {
    **dict.fromkeys(
        [
            "USD",
            "EUR",
            "GBP",
            "AUD",
            "CAD",
            "CHF",
            "CNY",
            "HKD",
            "SGD",
            "NZD",
            "SEK",
            "NOK",
            "DKK",
            "PLN",
            "CZK",
            "HUF",
            "MXN",
            "BRL",
            "ZAR",
            "INR",
            "AED",
            "SAR",
            "TRY",
            "ILS",
            "THB",
            "MYR",
        ],
        2,
    ),
    **dict.fromkeys(["JPY", "KRW", "CLP", "VND", "ISK"], 0),
    **dict.fromkeys(["KWD", "BHD", "OMR", "JOD", "TND"], 3),
}


class UnknownCurrencyError(ValueError):
    """Currency code is not an upper-case ISO-4217 code we support."""


class PrecisionError(ValueError):
    """Value has more decimal places than the currency allows."""


class NonFiniteError(ValueError):
    """NaN or Infinity at the money boundary."""


class CurrencyMismatchError(ValueError):
    """Arithmetic or comparison across different currencies."""


def minor_units(currency: str) -> int:
    try:
        return _MINOR_UNITS[currency]
    except KeyError:
        raise UnknownCurrencyError(f"unknown currency {currency!r}") from None


def _require_decimal(value: object, what: str) -> Decimal:
    if isinstance(value, float):
        raise TypeError(f"{what} must not be float; use Decimal or str")
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, str):
        dec = Decimal(value)
    else:
        raise TypeError(f"{what} must be Decimal or str, got {type(value).__name__}")
    if not dec.is_finite():
        raise NonFiniteError(f"{what} must be finite, got {dec}")
    return dec


class Money(BaseModel):
    model_config = ConfigDict(frozen=True)

    amount_minor: StrictInt
    currency: str

    @field_validator("currency")
    @classmethod
    def _known_currency(cls, v: str) -> str:
        minor_units(v)
        return v

    # --- construction -------------------------------------------------------
    @classmethod
    def zero(cls, currency: str) -> Self:
        return cls(amount_minor=0, currency=currency)

    @classmethod
    def from_decimal(cls, value: Decimal | str, currency: str) -> Self:
        """Exact conversion; raises PrecisionError instead of rounding silently."""
        dec = _require_decimal(value, "value")
        scaled = dec.scaleb(minor_units(currency))
        if scaled != scaled.to_integral_value():
            raise PrecisionError(f"{dec} has more precision than {currency} allows")
        return cls(amount_minor=int(scaled), currency=currency)

    @classmethod
    def quantize(cls, value: Decimal, currency: str, rounding: str = ROUND_HALF_EVEN) -> Self:
        """Explicit rounding to the currency's minor unit (banker's rounding by default)."""
        dec = _require_decimal(value, "value")
        scaled = dec.scaleb(minor_units(currency)).quantize(Decimal(1), rounding=rounding)
        return cls(amount_minor=int(scaled), currency=currency)

    def to_decimal(self) -> Decimal:
        return Decimal(self.amount_minor).scaleb(-minor_units(self.currency))

    # --- arithmetic / comparison (same currency only) ------------------------
    def _check(self, other: Money) -> None:
        if self.currency != other.currency:
            raise CurrencyMismatchError(f"{self.currency} vs {other.currency}")

    def __add__(self, other: Money) -> Money:
        self._check(other)
        return Money(amount_minor=self.amount_minor + other.amount_minor, currency=self.currency)

    def __sub__(self, other: Money) -> Money:
        self._check(other)
        return Money(amount_minor=self.amount_minor - other.amount_minor, currency=self.currency)

    def __neg__(self) -> Money:
        return Money(amount_minor=-self.amount_minor, currency=self.currency)

    def __lt__(self, other: Money) -> bool:
        self._check(other)
        return self.amount_minor < other.amount_minor

    def __le__(self, other: Money) -> bool:
        self._check(other)
        return self.amount_minor <= other.amount_minor

    def __gt__(self, other: Money) -> bool:
        self._check(other)
        return self.amount_minor > other.amount_minor

    def __ge__(self, other: Money) -> bool:
        self._check(other)
        return self.amount_minor >= other.amount_minor


def convert(
    money: Money, rate: Decimal, to_currency: str, rounding: str = ROUND_HALF_EVEN
) -> Money:
    """Convert with a Decimal FX rate (units of `to_currency` per unit of `money.currency`)."""
    dec_rate = _require_decimal(rate, "rate")
    if dec_rate <= 0:
        raise ValueError("rate must be > 0")
    return Money.quantize(money.to_decimal() * dec_rate, to_currency, rounding)


__all__ = [
    "CurrencyMismatchError",
    "Money",
    "NonFiniteError",
    "PrecisionError",
    "UnknownCurrencyError",
    "convert",
    "minor_units",
]
