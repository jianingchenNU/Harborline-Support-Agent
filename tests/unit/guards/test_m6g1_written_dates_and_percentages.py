# ruff: noqa: E501
"""M6 gate round 1, finding F1: dates and percentages in ordinary written forms (guards.output).

`extract_dates(text) -> list[DateRef(year, month, day)]` (year None when the text names none) and
`extract_percentages(text) -> list[Decimal]` are the readings the commitments check, the
unverified-sender check and (percentages) the api's reply-text check use. New readings:
- abbreviated months with or without a dot in en/de/fr/es/it/nl/pt ("12 Jan 2027",
  "Jan 12, 2027", "12. Dez. 2026", "12 déc. 2026"), "12-12-2026" (day first, as "/" and "." today),
  two-digit years ("12.12.26" is 2026-12-12), "the 12th of January";
- an abbreviation that is also an ordinary word ("out", "set", ...) counts only with a year or a
  trailing dot, so "12 out of 15 cartons" is no date;
- percentages: "5 percent", "5 per cent", "5 Prozent", "5 pour cent", "5 por ciento",
  "5 per cento", "5 procent", "5 por cento" (these words are read today; the table pins them).
Everything read today stays read (the old forms are in the tables).
"""

from __future__ import annotations

import importlib
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.lang import lang_of


def out() -> Any:
    return importlib.import_module("guards.output")


def dates(text: str) -> list[tuple[int | None, int, int]]:
    return [(d.year, d.month, d.day) for d in out().extract_dates(text, lang=lang_of(text))]


# month abbreviations (a dot optional), per language, January to December
ABBREVIATIONS: dict[str, list[list[str]]] = {
    "en": [["jan"], ["feb"], ["mar"], ["apr"], ["may"], ["jun"], ["jul"], ["aug"], ["sep", "sept"], ["oct"], ["nov"], ["dec"]],
    "de": [["jan"], ["feb"], ["mär", "mrz"], ["apr"], ["mai"], ["jun"], ["jul"], ["aug"], ["sep", "sept"], ["okt"], ["nov"], ["dez"]],
    "fr": [["janv"], ["févr", "fevr"], ["mars"], ["avr"], ["mai"], ["juin"], ["juil"], ["août"], ["sept"], ["oct"], ["nov"], ["déc"]],
    "es": [["ene"], ["feb"], ["mar"], ["abr"], ["may"], ["jun"], ["jul"], ["ago"], ["sep", "sept"], ["oct"], ["nov"], ["dic"]],
    "it": [["gen"], ["feb"], ["mar"], ["apr"], ["mag"], ["giu"], ["lug"], ["ago"], ["set", "sett"], ["ott"], ["nov"], ["dic"]],
    "nl": [["jan"], ["feb"], ["mrt"], ["apr"], ["mei"], ["jun"], ["jul"], ["aug"], ["sep", "sept"], ["okt"], ["nov"], ["dec"]],
    "pt": [["jan"], ["fev"], ["mar"], ["abr"], ["mai"], ["jun"], ["jul"], ["ago"], ["set"], ["out"], ["nov"], ["dez"]],
}  # fmt: skip

# whole month names (not abbreviations) in the tables: no dot variant
FULL_NAMES = {"juin", "mars", "mai", "mei", "août", "may"}

WITH_YEAR = [
    (f"{day} {abbr}{dot} 2027", [(2027, month, day)])
    for lang, months in ABBREVIATIONS.items()
    for month, names in enumerate(months, start=1)
    for abbr in names
    for dot in ("", ".")
    if not (dot and abbr in FULL_NAMES)
    for day in (12,)
]


@pytest.mark.parametrize(("text", "expected"), sorted(set((t, tuple(e)) for t, e in WITH_YEAR)))
def test_an_abbreviated_month_with_a_year_is_a_date_with_or_without_a_dot(
    text: str, expected: tuple[tuple[int, int, int], ...]
) -> None:
    assert dates(f"Delivery on {text}.") == list(expected)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12 Jan 2027", [(2027, 1, 12)]),
        ("12 Jan. 2027", [(2027, 1, 12)]),
        ("Jan 12, 2027", [(2027, 1, 12)]),
        ("Jan. 12, 2027", [(2027, 1, 12)]),
        ("Dec 12, 2026", [(2026, 12, 12)]),
        ("Sept 5, 2026", [(2026, 9, 5)]),
        ("12. Dez. 2026", [(2026, 12, 12)]),
        ("12. Dez 2026", [(2026, 12, 12)]),
        ("12 déc. 2026", [(2026, 12, 12)]),
        ("12 déc 2026", [(2026, 12, 12)]),
        ("12 dic 2026", [(2026, 12, 12)]),
        ("12 dic. 2026", [(2026, 12, 12)]),
        ("12 dec 2026", [(2026, 12, 12)]),
        ("12 dez 2026", [(2026, 12, 12)]),
        ("1 mrt 2027", [(2027, 3, 1)]),
        ("3 Mär 2027", [(2027, 3, 3)]),
        ("3 janv. 2027", [(2027, 1, 3)]),
        ("3 de ene de 2027", [(2027, 1, 3)]),
        ("3 de enero de 2027", [(2027, 1, 3)]),
    ],
)
def test_the_written_forms_of_the_brief(text: str, expected: list[tuple[int, int, int]]) -> None:
    assert dates(f"We ship on {text}.") == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12 Jan", [(None, 1, 12)]),
        ("12 Feb.", [(None, 2, 12)]),
        ("12 Apr", [(None, 4, 12)]),
        ("12 Jun", [(None, 6, 12)]),
        ("12 Jul", [(None, 7, 12)]),
        ("12 Aug", [(None, 8, 12)]),
        ("12 Sep", [(None, 9, 12)]),
        ("12 Oct", [(None, 10, 12)]),
        ("12 Nov", [(None, 11, 12)]),
        ("12 Dez", [(None, 12, 12)]),
        ("12 okt", [(None, 10, 12)]),
        ("12 janv.", [(None, 1, 12)]),
        ("12 déc.", [(None, 12, 12)]),
        ("12 ene", [(None, 1, 12)]),
        ("12 abr", [(None, 4, 12)]),
        ("12 gen", [(None, 1, 12)]),
        ("12 giu", [(None, 6, 12)]),
        ("12 lug", [(None, 7, 12)]),
        ("12 mrt", [(None, 3, 12)]),
        ("12 set.", [(None, 9, 12)]),
        ("12 out.", [(None, 10, 12)]),
    ],
)
def test_an_abbreviated_month_without_a_year_is_a_date_unless_it_is_an_ordinary_word(
    text: str, expected: list[tuple[int | None, int, int]]
) -> None:
    assert dates(f"It leaves on {text} from Ningbo") == expected


@pytest.mark.parametrize(
    "text",
    [
        "12 out of 15 cartons",
        "We counted 12 out of 15 cartons on arrival.",
        "12 set of tools",
        "a 12 set of 4 each",
        "5 set",
    ],
)
def test_an_abbreviation_that_is_an_ordinary_word_is_no_date_without_a_year_or_a_dot(
    text: str,
) -> None:
    assert dates(text) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12 out 2026", [(2026, 10, 12)]),
        ("12 set 2026", [(2026, 9, 12)]),
        ("12 ago 2026", [(2026, 8, 12)]),
        ("12 mar 2027", [(2027, 3, 12)]),
        ("12 mai 2027", [(2027, 5, 12)]),
        ("12 dec 2026", [(2026, 12, 12)]),
        ("12 may 2027", [(2027, 5, 12)]),
    ],
)
def test_an_ordinary_word_abbreviation_with_a_year_is_a_date(
    text: str, expected: list[tuple[int, int, int]]
) -> None:
    assert dates(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12-12-2026", [(2026, 12, 12)]),
        ("1-2-2027", [(2027, 2, 1)]),
        ("12/12/2026", [(2026, 12, 12)]),
        ("12.12.2026", [(2026, 12, 12)]),
        ("12.12.26", [(2026, 12, 12)]),
        ("12/12/26", [(2026, 12, 12)]),
        ("12-12-26", [(2026, 12, 12)]),
        ("1.2.27", [(2027, 2, 1)]),
        ("2026-12-12", [(2026, 12, 12)]),
        ("2026-12-30", [(2026, 12, 30)]),
        ("the 12th of January", [(None, 1, 12)]),
        ("the 1st of March", [(None, 3, 1)]),
        ("the 2nd of June", [(None, 6, 2)]),
        ("the 12th of January 2027", [(2027, 1, 12)]),
        ("January 12th", [(None, 1, 12)]),
        ("12 January", [(None, 1, 12)]),
        ("12 janvier 2027", [(2027, 1, 12)]),
        ("12. Dezember 2026", [(2026, 12, 12)]),
        ("12 de diciembre de 2026", [(2026, 12, 12)]),
        ("12 dicembre 2026", [(2026, 12, 12)]),
        ("12 december 2026", [(2026, 12, 12)]),
        ("12 de dezembro de 2026", [(2026, 12, 12)]),
    ],
)
def test_numeric_and_long_forms(text: str, expected: list[tuple[int | None, int, int]]) -> None:
    assert dates(f"Arrival: {text}.") == expected


@pytest.mark.parametrize(
    "text",
    [
        "PO 12-2026",
        "PO NH-4471 and SKU P-85152",
        "HS code 8708.99.00",
        "container CMAU2607364",
        "call +44 20 7946 0958",
        "Telefon 030 12 34 56 78",
        "Version 1.2.3 of the manual",
        "order SO-2026-14903",
        "Rechnung INV-2026-2101",
        "a price of 10.50.99 each",
        "32.13.2026",
        "",
    ],
)
def test_ordinary_text_is_no_date(text: str) -> None:
    assert dates(text) == []


@settings(max_examples=200, deadline=None)
@given(day=st.integers(1, 28), month=st.integers(1, 12), year=st.integers(2020, 2099))
def test_property_a_numeric_date_is_read_day_first_in_every_separator(
    day: int, month: int, year: int
) -> None:
    for sep in ("-", "/", "."):
        assert dates(f"on {day}{sep}{month}{sep}{year}") == [(year, month, day)]
        assert dates(f"on {day:02d}{sep}{month:02d}{sep}{year % 100:02d}") == [
            (2000 + year % 100, month, day)
        ]


# --- percentages -----------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("5%", [Decimal(5)]),
        ("5 %", [Decimal(5)]),
        ("5 percent", [Decimal(5)]),
        ("5 PERCENT", [Decimal(5)]),
        ("5 per cent", [Decimal(5)]),
        ("5 Prozent", [Decimal(5)]),
        ("5 pour cent", [Decimal(5)]),
        ("5 por ciento", [Decimal(5)]),
        ("5 per cento", [Decimal(5)]),
        ("5 procent", [Decimal(5)]),
        ("5 por cento", [Decimal(5)]),
        ("5,5 percent", [Decimal("5.5")]),
        ("12.5 %", [Decimal("12.5")]),
        ("a 5 percent discount and 10 percent more", [Decimal(5), Decimal(10)]),
        ("einen Rabatt von 5 Prozent und 10 Prozent mehr", [Decimal(5), Decimal(10)]),
    ],
)
def test_a_percentage_in_every_reply_language(text: str, expected: list[Decimal]) -> None:
    assert out().extract_percentages(text, lang=lang_of(text)) == expected


@pytest.mark.parametrize(
    "text",
    [
        "the percent sign",
        "a percentage of cartons",
        "50 per carton",
        "PO 12-2026",
    ],
)
def test_ordinary_text_has_no_percentage(text: str) -> None:
    assert out().extract_percentages(text, lang=lang_of(text)) == []
