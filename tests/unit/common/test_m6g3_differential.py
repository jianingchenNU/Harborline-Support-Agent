# ruff: noqa: E501
"""M6 gate round 3: the differential against the frozen reader of 9ab8d4c, extended so that the
reviewer's "in EUR 960 set against" class cannot be lost again.

Round 2's differential had no word like "set", "case", "unit" or "business" after a currency, so the
unit-word exception (which swallowed "in EUR 960 set against your invoice") was never exercised. This
file adds those words, a "in/en/em" before a currency, number words and ranges to the fragments, and
the exact sentences of the reviewer's probe (gate3/p4.py).
The rule is the same: every amount the old reader read is still read the same, or the text has a
finding. Exempt, by the round 3 principle: the old reader's WRONG values (two currency tokens at one
number, see `TWO_TOKENS`), and a count after "in/en/em <currency>" before a time noun (accounted kind d;
the fragments leave the time nouns out, the table below pins them separately).
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from test_m6g2_amount_invariant import FRAGMENTS, assert_no_regression, old_reading

from fakes.lang import lang_of

EXTRA = [
    "in", "en", "em", "set", "case", "unit", "business", "against", "additional", "an", "results",
    "adjustment", "credit", "bonus", "price", "off", "SO-2026-1", "CLM-1", "INV/2026/0012", "cartons",
    "pallets", "version", "(", ")", "seven", "sieben", "-", "to", "x", "\n", "|",
]  # fmt: skip
FRAGS = [*FRAGMENTS, *EXTRA]


@settings(
    max_examples=3000, deadline=None, derandomize=True, suppress_health_check=[HealthCheck.too_slow]
)
@given(st.lists(st.sampled_from(FRAGS), max_size=14).map(" ".join))
def test_property_differential_with_words_after_the_currency(text: str) -> None:
    assert_no_regression(text)


@settings(
    max_examples=3000, deadline=None, derandomize=True, suppress_health_check=[HealthCheck.too_slow]
)
@given(
    st.sampled_from(["in", "en", "em", "of", ""]),
    st.sampled_from(["EUR", "USD", "GBP", "€", "$", "£", "euros"]),
    st.sampled_from(["960", "12", "1,150.00", "0.5", "30"]),
    st.sampled_from(
        [
            "set",
            "case",
            "unit",
            "business",
            "an",
            "against",
            "additional",
            "price",
            "credit",
            "bonus",
            "off",
            "SO-1",
        ]
    ),
    st.sampled_from(["", " your invoice", " against the invoice", " CLM-123", "."]),
)
def test_property_a_currency_number_and_a_following_word_is_never_lost(
    prep: str, cur: str, number: str, word: str, tail: str
) -> None:
    text = (
        f"We settle {prep} {cur} {number} {word}{tail}"
        if cur not in ("€", "$", "£")
        else f"We settle {prep} {cur}{number} {word}{tail}"
    )
    assert_no_regression(text)


REVIEWERS_PROBE = [
    "The return results in EUR 960 set against your invoice.",
    "This results in USD 960 set off against invoice INV/2026/0012.",
    "We issue the credit note in EUR 960 case CLM-123.",
    "The claim resulted in EUR 960 business credit.",
    "Le montant est en EUR 960 un supplément",
    "Wij crediteren EUR 50 en EUR 960 set korting.",
    "We settle in EUR 960 unit price adjustment.",
    "The adjustment results in EUR 960 unit price credit.",
    "We refund in EUR 960 days after",
    "We will pay in EUR 960 an extra credit.",
]


@pytest.mark.parametrize("text", REVIEWERS_PROBE)
def test_the_reviewers_in_eur_960_class_is_read_as_9ab8d4c_read_it_or_reported(text: str) -> None:
    assert old_reading(text, skip_identifiers=True), "the frozen reader reads these"
    assert_no_regression(text)


@pytest.mark.parametrize(
    "text",
    [
        "payment in USD 30 days after the invoice",
        "We need payment in EUR 14 days before shipment",
        "Pay in USD 7 days after delivery",
        "in EUR 2 weeks",
        "en EUR 14 jours après livraison",
        "em USD 2 semanas",
    ],
)
def test_the_accounted_count_after_in_currency_is_the_documented_exception(text: str) -> None:
    mt: Any = importlib.import_module("common.money_text")
    assert old_reading(text), "9ab8d4c read it as an amount"
    assert mt.amounts_in_text(text, lang=lang_of(text)) == [], (
        "accounted kind (d): a count, not an amount"
    )
    assert mt.unreadable_amounts(text, lang=lang_of(text)) == []


# --- rulings on the test conflicts (lead, gate3-fixes.md) ----------------------------------------------------------
@pytest.mark.parametrize(
    "text",
    [
        "Payment in USD 30 days after the invoice",
        "We invoice in EUR 30 days after shipment.",
        "We need payment in EUR 14 days before shipment",
        "The buyer pays in USD ten days after B/L.",
        "We pay you in EUR 960 business days bonus.",
        "en EUR 14 jours après livraison",
    ],
)
def test_ruling_1_without_a_commitment_term_a_count_after_in_currency_is_accounted(
    text: str,
) -> None:
    mt: Any = importlib.import_module("common.money_text")
    assert mt.amounts_in_text(text, lang=lang_of(text)) == [], text
    assert mt.unreadable_amounts(text, lang=lang_of(text)) == [], text


@pytest.mark.parametrize(
    "text",
    [
        "We refund in EUR 960 days after the claim.",
        "We refund in EUR 960 days after",
        "We refund in EUR 30 days after receipt",
        "We credit you in USD 14 days after delivery.",
        "We grant a discount in EUR 5 days after the order.",
        "Wir erstatten in EUR 14 Tage nach Lieferung.",
    ],
)
def test_ruling_1_with_a_commitment_term_the_same_count_is_a_finding(text: str) -> None:
    mt: Any = importlib.import_module("common.money_text")
    assert mt.unreadable_amounts(text, lang=lang_of(text)), text


def test_ruling_5_a_number_taken_from_inside_an_identifier_is_a_wrong_value_and_exempt() -> None:
    mt: Any = importlib.import_module("common.money_text")
    text = "SO-2026-1 EUR 960"
    assert old_reading(text) == [(100, "EUR")], "9ab8d4c read EUR 1.00 from inside SO-2026-1"
    assert old_reading(text, skip_identifiers=True) == []
    assert [(m.amount_minor, m.currency) for m in mt.amounts_in_text(text, lang=lang_of(text))] == [
        (96000, "EUR")
    ]
    assert mt.unreadable_amounts(text, lang=lang_of(text)) == []
