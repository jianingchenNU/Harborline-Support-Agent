"""Business identifiers checked by deterministic code: ISO 6346 container numbers and the
sales-order reference of the ERP (spec FR-CLS-04). ASCII only: a full-width digit is not a digit
of the ERP's numbering or of a container number."""

from __future__ import annotations

import re

# FR-CLS-04. `[0-9]`, not `\d`: `\d` also matches non-ASCII digits in a `str` pattern.
SO_PATTERN = re.compile(r"SO-[0-9]{4}-[0-9]{5}")

_CONTAINER_PREFIX = re.compile(r"[A-Z]{4}[0-9]{6}")
_ASCII_DIGITS = "0123456789"


def _letter_values() -> dict[str, int]:
    """ISO 6346 letter values: A = 10 upwards, skipping the multiples of 11."""
    values: dict[str, int] = {}
    n = 10
    for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        if n % 11 == 0:
            n += 1
        values[ch] = n
        n += 1
    return values


_ISO6346_LETTERS = _letter_values()


def iso6346_check_digit(first10: str) -> int:
    """ISO 6346 check digit for owner code (4 letters) + 6-digit serial; 10 maps to 0."""
    if _CONTAINER_PREFIX.fullmatch(first10) is None:
        raise ValueError(f"expected 4 letters + 6 digits, got {first10!r}")
    total = 0
    for i, ch in enumerate(first10):
        value = _ISO6346_LETTERS[ch] if ch in _ISO6346_LETTERS else int(ch)
        total += value * (2**i)
    return total % 11 % 10


def is_valid_iso6346(number: str) -> bool:
    """True for 4 upper-case letters + 6 digits + the right check digit; never raises."""
    if len(number) != 11 or number[10] not in _ASCII_DIGITS:
        return False
    try:
        return iso6346_check_digit(number[:10]) == int(number[10])
    except ValueError:
        return False


def is_sales_order_ref(ref: str) -> bool:
    """True when `ref` is exactly `SO-dddd-ddddd` (ASCII digits, nothing before or after)."""
    return SO_PATTERN.fullmatch(ref) is not None


__all__ = ["SO_PATTERN", "is_sales_order_ref", "is_valid_iso6346", "iso6346_check_digit"]
