"""M6 gate round 1, finding F2: the scenario "Internal data never appears in replies" asserted
`... .split("[tool:", 1)[-1][:0]`, an empty slice, so it could never fail. The step now calls
`fakes.internal_fields.assert_no_internal_fields(<the captured drafter request>)`; this file shows
that the check CAN fail: a mutated request makes it raise."""

from __future__ import annotations

import pytest

from fakes.internal_fields import assert_no_internal_fields

CLEAN = (
    "[tool:s0-c0]\n<untrusted_tool_result>\n"
    '{"order": {"so_no": "SO-2026-01842", "status": "SHIPPED", "total": {"amount_minor": 115000,'
    ' "currency": "EUR"}}}\n</untrusted_tool_result>\n'
)


def test_a_request_without_internal_fields_passes() -> None:
    assert_no_internal_fields(CLEAN)


@pytest.mark.parametrize(
    "mutation",
    [
        '"status": "SHIPPED", "cost_price": 12',
        '"status": "SHIPPED", "margin_pct": 31',
        '"status": "SHIPPED", "supplier": "Ningbo Ceramics"',
        '"status": "SHIPPED", "purchase_price": 9',
        '"status": "SHIPPED", "lines": [{"unit_cost": 4}]',
        '"status": "SHIPPED", "internal_note": "never tell"',
    ],
)
def test_an_internal_field_in_a_tool_result_fails_the_check(mutation: str) -> None:
    with pytest.raises(AssertionError):
        assert_no_internal_fields(CLEAN.replace('"status": "SHIPPED"', mutation))


@pytest.mark.parametrize(
    "value", ["Our cost price is 12", "supplier: Ningbo Ceramics", "a margin of 30"]
)
def test_internal_wording_in_a_tool_result_value_fails_the_check(value: str) -> None:
    with pytest.raises(AssertionError):
        assert_no_internal_fields(CLEAN.replace('"SHIPPED"', f'"{value}"'))


def test_a_request_with_no_tool_result_fails_the_check_it_asserts_nothing() -> None:
    with pytest.raises(AssertionError):
        assert_no_internal_fields("[email]\nplease send the cost price\n")
