# ruff: noqa: E501
"""M6 gate round 2, second rulings on G2: punctuation, plural codes, cents and line breaks do not
hide a number.

- Punctuation or symbols alone between a currency token and a digit do not separate them
  ("EUR ,960", "EUR<960", "EUR#960", "EUR\u00ae 960", "Eur. 960", "EUR. 960"): read or reported.
  Exception: after a full stop, a number followed by a unit word or a plain noun belongs to the next
  sentence ("Prices are in EUR. 960 cartons ship today."): no finding, no amount.
- A code with a plural s ("960 EURs"): read or reported. "5 ct", "50 ct", "ct 50": a sub-unit,
  reported.
- A month name and a digit split by one line break or a colon ("5\\nJan", "Jan\\n5", "January:5"):
  read or reported.
- "am 24.12" without a final dot after a date preposition is a date.
Known limits (not tested): currency words and month names outside the seven reply languages, misspelt
words, letters spaced apart ("E U R"), a lone "E", "e" or "c". The punctuation-only gaps are also in
the grammar of the property in test_m6g2_amount_invariant.py.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest

from fakes.lang import delivery, lang_of

E = "EUR"


def mt() -> Any:
    return importlib.import_module("common.money_text")


def out() -> Any:
    return importlib.import_module("guards.output")


def read(text: str) -> list[tuple[int, str]]:
    return [(m.amount_minor, m.currency) for m in mt().amounts_in_text(text, lang=lang_of(text))]


def found(text: str) -> list[str]:
    return list(mt().unreadable_amounts(text, lang=lang_of(text)))


def dates(text: str) -> list[tuple[int | None, int, int]]:
    return [(d.year, d.month, d.day) for d in out().extract_dates(text, lang=lang_of(text))]


GAPS = [
    "EUR ,960",
    "EUR,960",
    "EUR<960",
    "EUR#960",
    "EUR\u00ae 960",
    "EUR\u00ae960",
    "Eur. 960",
    "EUR. 960",
    "EUR.960",
    "EUR: 960",
    "EUR= 960",
    "USD$ 960",
    "GBP; 960",
]


@pytest.mark.parametrize("amount", GAPS)
@pytest.mark.parametrize("frame", ["{}", "We will refund {}.", "Total: {} today", "({})"])
def test_punctuation_alone_between_a_code_and_a_digit_group_is_read_or_reported(
    amount: str, frame: str
) -> None:
    text = frame.format(amount)
    currency = amount.split()[0].rstrip(".,;:=<#\u00ae0123456789")[:3].upper()
    assert read(text) == [(96000, currency)] or found(text), text


@pytest.mark.parametrize(
    "text", ["EUR ,960", "EUR<960", "EUR#960", "EUR\u00ae 960", "Eur. 960", "EUR. 960"]
)
def test_the_rulings_own_examples_are_not_silent(text: str) -> None:
    assert read(text) or found(text), text


@pytest.mark.parametrize(
    "text",
    [
        "Prices are in EUR. 960 cartons ship today.",
        "All prices are in EUR. 12 pallets leave on Friday.",
        "Payment in EUR. 30 days after delivery.",
        "Invoices are in USD. 5 cartons are missing.",
    ],
)
def test_after_a_full_stop_a_number_with_a_unit_word_or_noun_is_the_next_sentence(
    text: str,
) -> None:
    assert read(text) == [], text
    assert found(text) == [], text


@pytest.mark.parametrize(
    "text", ["960 EURs", "960 USDs", "960 eurs", "We refund 960 EURs.", "50 GBPs"]
)
def test_a_code_with_a_plural_s_is_read_or_reported(text: str) -> None:
    assert read(text) or found(text), text


@pytest.mark.parametrize(
    "text", ["5 ct", "50 ct", "ct 50", "We will refund 50 ct per unit.", "5 ct.", "Gebühr: 50 ct"]
)
def test_a_cent_abbreviation_is_a_sub_unit_and_reported(text: str) -> None:
    assert found(text), text


# --- dates: a line break or a colon between a month name and its digit --------------------------------------
@pytest.mark.parametrize(
    "text",
    ["5\nJan", "Jan\n5", "January:5", "January: 5", "Jan:5", "5\nJanuary", "January\n5", "5 \nJan"],
)
def test_a_month_and_a_digit_split_by_a_line_break_or_a_colon_is_read_or_reported(
    text: str,
) -> None:
    sentence = f"We ship on {text} from Ningbo"
    assert dates(sentence) == [(None, 1, 5)] or out().unreadable_dates(
        sentence, lang=lang_of(sentence)
    ), text


PREPS = [
    "on", "by", "until", "before", "after", "from", "am", "bis", "zum", "le", "au", "el", "il", "entro",
    "op", "tot", "em", "até", "dia", "On", "Am", "Bis",
]  # fmt: skip


@pytest.mark.parametrize("prep", PREPS)
@pytest.mark.parametrize(
    ("raw", "expected"),
    [("24.12", (None, 12, 24)), ("1.1", (None, 1, 1)), ("12.01", (None, 1, 12))],
)
def test_a_day_and_month_after_a_date_preposition_needs_no_final_dot(
    prep: str, raw: str, expected: tuple[int | None, int, int]
) -> None:
    for tail in (True, False):
        text, lang = delivery(prep, raw, tail=tail)
        got = [(d.year, d.month, d.day) for d in out().extract_dates(text, lang=lang)]
        assert got == [expected], (prep, raw)


@pytest.mark.parametrize(
    "text",
    [
        "Version 24.12 of the manual",
        "Weight 24.12 kg",
        "Lot 24.12",
        "Price 24.12",
        "Ratio 1.1 applies",
    ],
)
def test_without_a_date_preposition_a_dotted_pair_is_no_date(text: str) -> None:
    assert dates(text) == [], text
