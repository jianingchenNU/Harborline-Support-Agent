"""`common.identifiers` (M3.4): ISO 6346 container numbers and the sales-order reference format.

`iso6346_check_digit` / `is_valid_iso6346` move here from `data/transform_online_retail.py`
(which re-imports them); `SO_PATTERN` / `is_sales_order_ref` is the spec's `SO-\\d{4}-\\d{5}`
(FR-CLS-04). The expected values below are computed independently from the ISO 6346 rules
(letter values skip multiples of 11; position weight 2**i; sum mod 11; remainder 10 -> 0).
"""

from __future__ import annotations

import importlib
import json
import re
import string
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

ids: Any = importlib.import_module("common.identifiers")

ROOT = Path(__file__).resolve().parents[3]


def _letter_values() -> dict[str, int]:
    values: dict[str, int] = {}
    n = 10
    for ch in string.ascii_uppercase:
        if n % 11 == 0:
            n += 1
        values[ch] = n
        n += 1
    return values


LETTERS = _letter_values()


def remainder(first10: str) -> int:
    """sum(value * 2**i) mod 11, before the 10 -> 0 rule."""
    return sum((LETTERS[c] if c.isalpha() else int(c)) * 2**i for i, c in enumerate(first10)) % 11


def test_the_reference_letter_table_is_the_iso_one() -> None:
    assert (LETTERS["A"], LETTERS["K"], LETTERS["L"], LETTERS["V"], LETTERS["Z"]) == (
        10,
        21,
        23,
        34,
        38,
    )


VALID = [
    "MSKU1234565",  # features/02 "Entities are extracted and validated"
    "CSQU3054383",  # the ISO 6346 reference example
    "MSCU0000007",
    "TEMU6000003",
    "MSKU1108660",  # remainder 10 -> check digit 0
    "ABCU1234560",  # remainder 0 -> check digit 0
]
INVALID = [
    "MSKU1234560",  # features/02 "Invalid container numbers are not accepted as entities"
    "MSKU1234567",  # the container of tests/fixtures/erp/equipment.jsonl (check digit is 5)
    "MSKU123456",  # too short
    "MSKU12345655",  # too long
    "",
    "msku1234565",  # lower case
    "MSK12345655",  # three letters
    "MSKU12345 5",  # blank inside
    "MSKU123456X",  # the check digit is no digit
    " MSKU1234565",
    "MSKU1234565\n",
    "MSKU\uff11\uff12\uff13\uff14\uff15\uff16\uff15",  # full-width digits
]


@pytest.mark.parametrize("number", VALID)
def test_known_good_container_numbers(number: str) -> None:
    assert ids.is_valid_iso6346(number) is True
    assert ids.iso6346_check_digit(number[:10]) == int(number[10])


@pytest.mark.parametrize("number", INVALID)
def test_known_bad_container_numbers(number: str) -> None:
    assert ids.is_valid_iso6346(number) is False


def test_the_check_digit_matches_the_independent_computation() -> None:
    for first10 in ("MSKU123456", "CSQU305438", "MSKU110866", "ABCU123456", "TGHU750000"):
        assert ids.iso6346_check_digit(first10) == remainder(first10) % 10


def test_remainder_ten_maps_to_zero() -> None:
    assert remainder("MSKU110866") == 10
    assert ids.iso6346_check_digit("MSKU110866") == 0


@pytest.mark.parametrize(
    "bad", ["", "MSKU12345", "MSKU12345678", "msku123456", "1234MSKU12", "MSKU12345X"]
)
def test_check_digit_of_a_malformed_prefix_is_an_error(bad: str) -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        ids.iso6346_check_digit(bad)


def test_the_check_digit_is_an_int_not_a_float_or_a_string() -> None:
    digit = ids.iso6346_check_digit("MSKU123456")
    assert type(digit) is int


def test_the_data_transform_re_imports_the_same_functions() -> None:
    transform = importlib.import_module("transform_online_retail")
    assert transform.iso6346_check_digit is ids.iso6346_check_digit
    assert transform.is_valid_iso6346 is ids.is_valid_iso6346


owner = st.text(alphabet=string.ascii_uppercase, min_size=4, max_size=4)
serial = st.text(alphabet=string.digits, min_size=6, max_size=6)


@given(owner, serial)
def test_a_number_built_with_the_check_digit_is_valid(o: str, s: str) -> None:
    first10 = o + s
    assert ids.is_valid_iso6346(first10 + str(remainder(first10) % 10))


@given(owner, serial, st.integers(min_value=0, max_value=6), st.integers(min_value=1, max_value=9))
def test_changing_one_digit_makes_the_number_invalid_except_the_zero_ten_collision(
    o: str, s: str, position: int, delta: int
) -> None:
    """One of the 7 digits (6 serial digits and the check digit) changes. The weights 2**i are
    invertible mod 11, so the remainder always changes; the only way the check still passes is
    the class {remainder 0, remainder 10}, which both give check digit 0 (computed, not assumed).
    """
    first10 = o + s
    valid = first10 + str(remainder(first10) % 10)
    index = 4 + position  # 4..10
    digit = (int(valid[index]) + delta) % 10
    mutated = valid[:index] + str(digit) + valid[index + 1 :]
    assert mutated != valid
    if index == 10:  # the check digit itself: exactly one value is right
        assert ids.is_valid_iso6346(mutated) is False
        return
    before, after = remainder(first10), remainder(mutated[:10])
    assert before != after
    collision = {before, after} == {0, 10}
    assert ids.is_valid_iso6346(mutated) is collision


@given(st.text(max_size=20))
def test_is_valid_never_raises(text: str) -> None:
    assert ids.is_valid_iso6346(text) in (True, False)


# --- sales order reference ---------------------------------------------------------------------
SO_VALID = ["SO-2026-01842", "SO-0000-00000", "SO-9999-99999", "SO-2026-01500"]
SO_INVALID = [
    "SO-2026-1842",  # 4 digits at the end
    "SO-26-01842",
    "SO-2026-018420",
    "SO-20261-01842",
    "so-2026-01842",
    "SO 2026 01842",
    "SO-2026-0184x",
    "SO\u20132026-01842",  # en dash
    "XSO-2026-01842",
    "SO-2026-01842x",
    " SO-2026-01842",
    "SO-2026-01842 ",
    "SO-2026-01842\n",
    "SO-\uff12\uff10\uff12\uff16-01842",  # full-width digits are not \d{4} of the ERP's numbering
    "NH-4471",  # a PO number is not a sales order
    "",
]


@pytest.mark.parametrize("ref", SO_VALID)
def test_valid_sales_order_references(ref: str) -> None:
    assert ids.is_sales_order_ref(ref) is True


@pytest.mark.parametrize("ref", SO_INVALID)
def test_invalid_sales_order_references(ref: str) -> None:
    assert ids.is_sales_order_ref(ref) is False


def test_the_pattern_is_the_one_of_the_spec() -> None:
    pattern = getattr(ids.SO_PATTERN, "pattern", ids.SO_PATTERN)
    assert pattern in (r"SO-\d{4}-\d{5}", r"SO-[0-9]{4}-[0-9]{5}")  # FR-CLS-04


def test_every_sales_order_of_the_erp_fixtures_matches() -> None:
    rows = (ROOT / "tests/fixtures/erp/orders.jsonl").read_text().splitlines()
    refs = [json.loads(r)["so_no"] for r in rows if r.strip()]
    assert refs
    assert all(ids.is_sales_order_ref(r) for r in refs)


@given(st.text(max_size=30))
def test_is_sales_order_ref_agrees_with_an_ascii_regex(text: str) -> None:
    assert ids.is_sales_order_ref(text) is bool(re.fullmatch(r"SO-[0-9]{4}-[0-9]{5}", text))
