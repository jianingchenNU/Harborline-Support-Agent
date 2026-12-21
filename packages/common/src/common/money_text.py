"""Money amounts written in a text (M6.1 change F: an approver's reply text is checked by code
against the amounts the approved actions carry; M6.2b's commitment check reads drafts the same
way). Never float: the written number becomes a `Decimal`, then `Money` minor units.

An amount is a currency (ISO-4217 code, or the sign `€`, `$`, `£`) next to a number, before or
after it: "EUR 1,150.00", "1.150,00 EUR", "€ 900", "USD 9,999". In the number, when both `,`
and `.` occur the last one is the decimal mark; when one of them occurs once and is followed by
as many digits as the currency's minor units, it is the decimal mark; otherwise it groups
thousands. A currency code we do not know, or a number with more decimals than the currency
allows, is no amount (it cannot be compared).
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from common.money import Money, minor_units

SIGNS: dict[str, str] = {"€": "EUR", "$": "USD", "£": "GBP"}
_CUR = r"(?:[A-Z]{3}|[€$£])"
_NUM = r"\d(?:[\d.,'\u00a0\u202f ]*\d)?"
_AMOUNT = re.compile(
    rf"(?<![A-Za-z0-9])(?:(?P<c1>{_CUR})\s?(?P<n1>{_NUM})|(?P<n2>{_NUM})\s?(?P<c2>{_CUR}))"
    r"(?![A-Za-z0-9])"
)


def _number(raw: str, decimals: int) -> Decimal | None:
    text = re.sub(r"['\u00a0\u202f ]", "", raw)
    commas, dots = text.count(","), text.count(".")
    if commas and dots:
        decimal_mark = "," if text.rfind(",") > text.rfind(".") else "."
    elif commas + dots == 1:
        mark = "," if commas else "."
        tail = text.rsplit(mark, 1)[1]
        decimal_mark = mark if 0 < len(tail) <= max(decimals, 2) and len(tail) != 3 else ""
    else:
        decimal_mark = ""
    if decimal_mark:
        whole, _, frac = text.rpartition(decimal_mark)
        whole = whole.replace(",", "").replace(".", "")
        text = f"{whole}.{frac}"
    else:
        text = text.replace(",", "").replace(".", "")
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def amounts_in_text(text: str) -> list[Money]:
    """Every amount of `text`, in order of appearance."""
    found: list[Money] = []
    for match in _AMOUNT.finditer(text):
        sign = match.group("c1") or match.group("c2") or ""
        currency = SIGNS.get(sign, sign)
        try:
            decimals = minor_units(currency)
        except ValueError:
            continue
        value = _number(match.group("n1") or match.group("n2") or "", decimals)
        if value is None:
            continue
        try:
            found.append(Money.from_decimal(value, currency))
        except ValueError:
            continue
    return found


__all__ = ["SIGNS", "amounts_in_text"]
