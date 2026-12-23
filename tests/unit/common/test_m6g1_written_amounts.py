# ruff: noqa: E501
"""M6 gate round 1, finding F1 (blocking): amounts and percentages written in ordinary forms.

Before: only "EUR 960.00", "960 EUR", "960 €" were read, so "we will refund 960 euros" with EUR 96.00
authorised gave no finding. The fix is ONE shared extractor in `common.money_text` that
`guards.output` (the drafter's code checks, the unverified-sender check) and the api's
`reply_text_findings` all use; there is no second pattern.

Interface fixed here:
- `common.money_text.amounts_in_text(text) -> list[Money]`, in order of appearance (the name the
  api already imports) reads, besides the old forms: currency words (singular and plural, any case,
  en/de/fr/es/it/nl/pt) for EUR, USD, GBP and AUD (every currency of data/build: orders, invoices,
  payments and credit notes carry EUR, GBP, USD, AUD), "US$", "USD$", "US dollars", "dollars",
  "pounds (sterling)", "150,- EUR", and lower-case codes beside a number ("960 eur").
- `common.money_text.unreadable_amounts(text) -> list[str]`: the fragments of the text where a number
  that cannot be read stands beside a currency or percent word (number words in the seven
  languages, "1k euros", "EUR 1.2k"). Fail closed: each is a finding `unreadable_amount` (see
  test_m6g1_consumers.py). Text that merely mentions a currency ("we invoice in euros") has none.
- `guards.output.extract_amounts is common.money_text.amounts_in_text` (one extractor).
Existing readings stay identical (the old forms stay in the tables below).
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from common.money import Money
from fakes.lang import lang_of

REPO = Path(__file__).resolve().parents[3]


def mt() -> Any:
    return importlib.import_module("common.money_text")


def read(text: str) -> list[tuple[int, str]]:
    return [(m.amount_minor, m.currency) for m in mt().amounts_in_text(text, lang=lang_of(text))]


E = "EUR"

# (text, expected amounts in order)
OLD_FORMS = [
    ("EUR 960.00", [(96000, E)]),
    ("960 EUR", [(96000, E)]),
    ("960 €", [(96000, E)]),
    ("€ 900", [(90000, E)]),
    ("1.150,00 EUR", [(115000, E)]),
    ("USD 9,999", [(999900, "USD")]),
    ("£12.50", [(1250, "GBP")]),
    ("1,150.50 GBP", [(115050, "GBP")]),
    ("AUD 40.00", [(4000, "AUD")]),
]

EUR_WORDS = [
    ("We will refund 960 euros", [(96000, E)]),
    ("We will refund 960 Euros.", [(96000, E)]),
    ("We will refund 960 EUROS.", [(96000, E)]),
    ("Wir erstatten 960 Euro.", [(96000, E)]),
    ("Wir erstatten 1.150,50 Euro.", [(115050, E)]),
    ("Nous remboursons 960 euros.", [(96000, E)]),
    ("Nous remboursons 1 150,50 euros.", [(115050, E)]),
    ("Reembolsamos 960 euros.", [(96000, E)]),
    ("Rimborsiamo 960 euro.", [(96000, E)]),
    ("Wij betalen 960 euro terug.", [(96000, E)]),
    ("Reembolsamos 960 euros.", [(96000, E)]),
    ("It costs 1 euro", [(100, E)]),
    ("Es kostet 1 Euro", [(100, E)]),
    ("a fee of 30 euros applies", [(3000, E)]),
    ("a fee of 30.50 euros applies", [(3050, E)]),
    ("a fee of 30,50 euros applies", [(3050, E)]),
]

USD_WORDS = [
    ("We refund US$ 12.50", [(1250, "USD")]),
    ("We refund US$12.50", [(1250, "USD")]),
    ("We refund USD$ 12.50", [(1250, "USD")]),
    ("We refund USD$12.50", [(1250, "USD")]),
    ("We refund 12.50 US dollars", [(1250, "USD")]),
    ("We refund 12.50 dollars", [(1250, "USD")]),
    ("We refund 12 dollars", [(1200, "USD")]),
    ("We refund 1 dollar", [(100, "USD")]),
    ("Wir erstatten 12,50 US-Dollar", [(1250, "USD")]),
    ("Wir erstatten 12,50 Dollar", [(1250, "USD")]),
    ("Nous remboursons 12,50 dollars", [(1250, "USD")]),
    ("Nous remboursons 12,50 dollars américains", [(1250, "USD")]),
    ("Reembolsamos 12,50 dólares", [(1250, "USD")]),
    ("Reembolsamos 12,50 dólares estadounidenses", [(1250, "USD")]),
    ("Rimborsiamo 12,50 dollari", [(1250, "USD")]),
    ("Wij betalen 12,50 dollar terug", [(1250, "USD")]),
    ("Reembolsamos 12,50 dólares", [(1250, "USD")]),
]

GBP_WORDS = [
    ("We refund 50 pounds", [(5000, "GBP")]),
    ("We refund 50 Pounds", [(5000, "GBP")]),
    ("We refund 50 pounds sterling", [(5000, "GBP")]),
    ("We refund 50 pound sterling", [(5000, "GBP")]),
    ("We refund 1 pound", [(100, "GBP")]),
    ("We refund 1,150.50 pounds", [(115050, "GBP")]),
    ("Wir erstatten 50 Pfund", [(5000, "GBP")]),
    ("Wir erstatten 50 Pfund Sterling", [(5000, "GBP")]),
    ("Nous remboursons 50 livres sterling", [(5000, "GBP")]),
    ("Reembolsamos 50 libras esterlinas", [(5000, "GBP")]),
    ("Rimborsiamo 50 sterline", [(5000, "GBP")]),
    ("Wij betalen 50 pond terug", [(5000, "GBP")]),
    ("Wij betalen 50 pond sterling terug", [(5000, "GBP")]),
    ("Reembolsamos 50 libras esterlinas", [(5000, "GBP")]),
]

AUD_WORDS = [
    ("We refund 40 Australian dollars", [(4000, "AUD")]),
    ("We refund 40 australian dollars", [(4000, "AUD")]),
    ("Wir erstatten 40 australische Dollar", [(4000, "AUD")]),
    ("Nous remboursons 40 dollars australiens", [(4000, "AUD")]),
    ("Reembolsamos 40 dólares australianos", [(4000, "AUD")]),
    ("Rimborsiamo 40 dollari australiani", [(4000, "AUD")]),
    ("Wij betalen 40 Australische dollar terug", [(4000, "AUD")]),
    ("Reembolsamos 40 dólares australianos", [(4000, "AUD")]),
]

DECIMAL_FORMS = [
    ("150,- EUR", [(15000, E)]),
    ("150,- Euro", [(15000, E)]),
    ("EUR 150,-", [(15000, E)]),
    ("960 eur", [(96000, E)]),
    ("960 Eur", [(96000, E)]),
    ("usd 12.50", [(1250, "USD")]),
    ("12.50 usd", [(1250, "USD")]),
    ("5 gbp", [(500, "GBP")]),
    ("40 aud", [(4000, "AUD")]),
    ("960 chf", [(96000, "CHF")]),
    ("960 CHF", [(96000, "CHF")]),
]

TWO_IN_ONE = [
    ("Refund 960 euros, not 96 euros", [(96000, E), (9600, E)]),
    ("Either EUR 96.00 or 50 pounds", [(9600, E), (5000, "GBP")]),
    ("960 euros and 12,50 dollars", [(96000, E), (1250, "USD")]),
]

ALL_READINGS = (
    OLD_FORMS + EUR_WORDS + USD_WORDS + GBP_WORDS + AUD_WORDS + DECIMAL_FORMS + TWO_IN_ONE
)


@pytest.mark.parametrize(("text", "expected"), ALL_READINGS)
def test_an_amount_in_an_ordinary_written_form_is_read(
    text: str, expected: list[tuple[int, str]]
) -> None:
    assert read(text) == expected


@pytest.mark.parametrize(("text", "expected"), ALL_READINGS)
def test_the_drafter_checks_read_the_same_amounts(
    text: str, expected: list[tuple[int, str]]
) -> None:
    out = importlib.import_module("guards.output")
    assert [
        (m.amount_minor, m.currency) for m in out.extract_amounts(text, lang=lang_of(text))
    ] == expected


# --- ordinary text is no amount ---------------------------------------------------------------------
NO_AMOUNT = [
    "we invoice in euros",
    "We invoice in Euro.",
    "Payment is possible in dollars or in pounds sterling.",
    "the pound sign",
    "Das Pfund ist die Währung.",
    "12 out of 15 cartons arrived",
    "PO 12-2026",
    "PO NH-4471 and SKU P-85152",
    "SKU 85152-12",
    "HS code 6912.00 applies",
    "HS 8708.99.00",
    "container CMAU2607364",
    "call +44 20 7946 0958",
    "Telefon 030 12 34 56 78",
    "order SO-2026-14903 ships on the vessel ONE INNOVATION 658W",
    "Version 1.2.3 of the manual",
    "We shipped 12 cartons",
    "Rechnung INV-2026-2101",
    "",
]


@pytest.mark.parametrize("text", NO_AMOUNT)
def test_ordinary_text_has_no_amount(text: str) -> None:
    assert read(text) == []


@pytest.mark.parametrize("text", NO_AMOUNT)
def test_ordinary_text_has_no_unreadable_amount_either(text: str) -> None:
    assert mt().unreadable_amounts(text, lang=lang_of(text)) == []


# --- fail closed: a number that cannot be read beside a currency or percent word ----------------------------
UNREADABLE = [
    "We will refund five percent",
    "five percent off",
    "Wir erstatten zweihundert Euro",
    "Wir geben fünf Prozent Rabatt",
    "Nous remboursons cinq pour cent",
    "Nous remboursons deux cents euros",
    "Reembolsamos doscientos euros",
    "Le damos cinco por ciento",
    "Rimborsiamo duecento euro",
    "Vi diamo cinque per cento",
    "Wij betalen tweehonderd euro terug",
    "We geven vijf procent korting",
    "Reembolsamos duzentos euros",
    "Damos cinco por cento",
    "We refund two hundred pounds",
    "We refund twelve dollars",
    "We refund a hundred euros",
    "We refund 1k euros",
    "We refund 1K euros",
    "We refund EUR 1.2k",
    "We refund 2k EUR",
    "We refund 1.5k pounds",
]


@pytest.mark.parametrize("text", UNREADABLE)
def test_a_number_that_cannot_be_read_beside_money_is_reported(text: str) -> None:
    assert mt().unreadable_amounts(text, lang=lang_of(text)) != [], text


@pytest.mark.parametrize("text", UNREADABLE)
def test_an_unreadable_amount_is_no_amount(text: str) -> None:
    assert read(text) == [], "never guessed"


def test_a_readable_amount_next_to_an_unreadable_one_is_both() -> None:
    text = "We refund EUR 96.00 and give five percent off"
    assert read(text) == [(9600, E)]
    assert mt().unreadable_amounts(text, lang=lang_of(text)) != []


@pytest.mark.parametrize(
    "text",
    [
        "five cartons arrived",
        "We shipped twelve cartons",
        "zwei Paletten",
        "dos cajas",
        "the first of five parts",
        "EUR 96.00 and 12 cartons",
    ],
)
def test_a_number_word_beside_no_currency_or_percent_word_is_not_unreadable(text: str) -> None:
    assert mt().unreadable_amounts(text, lang=lang_of(text)) == []


# A number word AFTER a complete amount belongs to the sentence ("due" = owed in English, "sei" =
# "you are" in Italian), not to the amount; a number word beside a currency word with no number
# is unreadable.
COMPLETE_THEN_WORD = [
    ("11,000.00 EUR due on 2026-12-30", [(1_100_000, E)]),
    ("EUR 50.00 sei", [(5000, E)]),
]


@pytest.mark.parametrize(("text", "expected"), COMPLETE_THEN_WORD)
def test_a_number_word_after_a_complete_amount_leaves_it_read_and_unflagged(
    text: str, expected: list[tuple[int, str]]
) -> None:
    assert read(text) == expected
    assert mt().unreadable_amounts(text, lang=lang_of(text)) == []


@pytest.mark.parametrize("text", ["rimborseremo due euro", "euro due"])
def test_a_number_word_beside_a_currency_word_with_no_number_is_unreadable(text: str) -> None:
    assert mt().unreadable_amounts(text, lang=lang_of(text)) != []
    assert read(text) == []


# --- the property: every accepted rendering reads back as the same Money ----------------------------------------
WORDS = {
    "EUR": ["euro", "euros", "Euro", "Euros", "EUR", "eur"],
    "USD": ["dollars", "US dollars", "Dollar", "USD", "usd", "dólares", "dollari"],
    "GBP": ["pounds", "pounds sterling", "Pfund", "GBP", "gbp", "sterline"],
    "AUD": ["Australian dollars", "australische Dollar", "dollars australiens", "AUD", "aud"],
}
SIGNS_BEFORE = {"EUR": ["€", "EUR "], "USD": ["$", "US$", "USD$", "USD "], "GBP": ["£", "GBP "]}


def grouped(major: int, thousands: str) -> str:
    text = f"{major:,}"
    return text.replace(",", thousands)


@st.composite
def renderings(draw: st.DrawFn) -> tuple[int, str, str]:
    currency = draw(st.sampled_from(sorted(WORDS)))
    major = draw(st.integers(min_value=0, max_value=9_999_999))
    cents = draw(st.integers(min_value=0, max_value=99))
    # a value with three digits after a single separator would read as a thousand group: always two
    dec = draw(st.sampled_from([".", ","]))
    thousands = "," if dec == "." else draw(st.sampled_from([".", " ", "\u00a0"]))
    number = f"{grouped(major, thousands)}{dec}{cents:02d}"
    after = draw(st.booleans()) or currency not in SIGNS_BEFORE
    if after:
        text = f"{number} {draw(st.sampled_from(WORDS[currency]))}"
    else:
        text = f"{draw(st.sampled_from(SIGNS_BEFORE[currency]))}{number}"
    return major * 100 + cents, currency, f"We will refund {text} today."


@settings(max_examples=400, deadline=None)
@given(renderings())
def test_property_every_accepted_rendering_reads_back_as_the_same_money(
    case: tuple[int, str, str],
) -> None:
    minor, currency, text = case
    assert mt().amounts_in_text(text, lang=lang_of(text)) == [
        Money(amount_minor=minor, currency=currency)
    ], text
    assert mt().unreadable_amounts(text, lang=lang_of(text)) == [], text


@settings(max_examples=200, deadline=None)
@given(
    major=st.integers(min_value=0, max_value=999_999),
    currency=st.sampled_from(sorted(WORDS)),
    word=st.data(),
)
def test_property_a_whole_number_with_a_currency_word_reads_as_whole_units(
    major: int, currency: str, word: st.DataObject
) -> None:
    w = word.draw(st.sampled_from(WORDS[currency]))
    assert read(f"Refund {major} {w}.") == [(major * 100, currency)]


# --- one shared extractor ---------------------------------------------------------------------------
def test_guards_and_the_api_use_the_one_shared_extractor() -> None:
    out = importlib.import_module("guards.output")
    service = importlib.import_module("api.approvals.service")
    assert out.extract_amounts is mt().amounts_in_text
    assert service.amounts_in_text is mt().amounts_in_text
    assert out.unreadable_amounts is mt().unreadable_amounts
    assert service.unreadable_amounts is mt().unreadable_amounts


def test_no_second_amount_pattern_exists_outside_money_text() -> None:
    for rel in (
        "packages/guards/src/guards/output.py",
        "apps/api/src/api/approvals/service.py",
        "packages/agent/src/agent/drafting/guard.py",
    ):
        source = (REPO / rel).read_text(encoding="utf-8")
        assert not re.search(r"^_AMOUNT\s*=", source, re.MULTILINE), rel
        assert not re.search(r"^_CUR\s*=", source, re.MULTILINE), rel
        assert "def _number" not in source, f"{rel}: a second number reader"
