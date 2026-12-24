"""Which amounts a person may confirm in a reply (M7b.2): together up to a fixed limit in US
dollars, converted with the small dated table `data/reply_amounts.yaml`. Pure; no ERP call."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from fractions import Fraction
from functools import cache
from pathlib import Path

from common.money import Money
from policy._yaml import as_mapping, as_str, read_yaml

_FILE = Path(__file__).parent / "data" / "reply_amounts.yaml"


@cache
def _table() -> tuple[Decimal, dict[str, Decimal]]:
    data = as_mapping(read_yaml(_FILE)[0], _FILE.name)
    rates = as_mapping(data.get("units_per_usd"), f"{_FILE.name}: units_per_usd")
    limit = Decimal(as_str(data.get("limit_usd"), f"{_FILE.name}: limit_usd"))
    return limit, {code: Decimal(as_str(rate, code)) for code, rate in rates.items()}


def confirmable(amounts: Sequence[Money]) -> bool:
    """`amounts`, every one a reply promises, are together up to the limit; never with one in a
    currency without a rate."""
    limit, rates = _table()
    if any(a.currency not in rates for a in amounts):
        return False
    usd = sum(Fraction(a.to_decimal()) / Fraction(rates[a.currency]) for a in amounts)
    return usd <= limit


__all__ = ["confirmable"]
