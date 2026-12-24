"""The short reader of the code checks (M8.0): amounts, percentages and dates written with digits,
and the sentences of a text. What a number means is the model check's."""

from __future__ import annotations

import pytest

from common.lexicon import UnknownLanguage
from common.money_text import amounts_in_text, percentages_in_text, read_numbers, unreadable_amounts
from common.written_dates import DateRef, extract_dates, split_sentences


@pytest.mark.parametrize(
    ("text", "lang", "minor", "currency"),
    [
        ("We refund EUR 1,150.00 today.", "en", 115_000, "EUR"),
        ("960EUR", "en", 96_000, "EUR"),
        ("€96", "en", 9_600, "EUR"),
        ("US$ 50", "en", 5_000, "USD"),
        ("96 euros", "en", 9_600, "EUR"),
        ("**960** (EUR)", "en", 96_000, "EUR"),
        ("Refund of EUR\n500", "en", 50_000, "EUR"),
        ("EUR -50", "en", 5_000, "EUR"),
        ("1.150,00 EUR", "de", 115_000, "EUR"),
        ("96 Pfund", "de", 9_600, "GBP"),
        ("150,- Euro", "de", 15_000, "EUR"),
        ("1 150,00 €", "fr", 115_000, "EUR"),
        ("50 dólares", "es", 5_000, "USD"),
        ("JPY 1500", "en", 1_500, "JPY"),
        ("R$ 500.00", "en", 50_000, "BRL"),
        ("500 zł", "en", 50_000, "PLN"),
        ("(EUR) 500", "en", 50_000, "EUR"),
        ("Order 4471 EUR 96.00", "en", 9_600, "EUR"),
        ("SO-2026-14903 EUR 96.00", "en", 9_600, "EUR"),
        ("on 12.01.2027 EUR 96.00", "en", 9_600, "EUR"),
    ],
)
def test_an_amount_in_digits_beside_its_currency(
    text: str, lang: str, minor: int, currency: str
) -> None:
    found = [(m.amount_minor, m.currency) for m in amounts_in_text(text, lang=lang)]
    assert found == [(minor, currency)]
    assert unreadable_amounts(text, lang=lang) == []


def test_both_ends_of_a_range_count() -> None:
    assert [m.amount_minor for m in amounts_in_text("EUR 50-100", lang="en")] == [5_000, 10_000]
    assert [str(p) for p in percentages_in_text("5-10 %", lang="en")] == ["5", "10"]


@pytest.mark.parametrize(
    ("text", "lang", "value"),
    [("5 % off", "en", "5"), ("2.5 per cent", "en", "2.5"), ("10 Prozent", "de", "10")],
)
def test_a_percentage_in_digits(text: str, lang: str, value: str) -> None:
    assert [str(p) for p in percentages_in_text(text, lang=lang)] == [value]


@pytest.mark.parametrize(
    "text",
    [
        "EUR 5k",
        "1.15.0 EUR",
        "EUR 96.12345",
        "½ EUR",
        "¥5000",
        "5000 ¥",
        "₹500",
        "kr 500",
        "MX$ 50",
    ],
)
def test_a_number_with_no_single_meaning_is_reported_and_never_guessed(text: str) -> None:
    assert unreadable_amounts(text, lang="en")
    assert amounts_in_text(text, lang="en") == []


@pytest.mark.parametrize(
    "text",
    [
        "We will credit 50 per carton.",  # no currency: the model's
        "five hundred euros",
        "12 cartons of SO-2026-14903",
        "The delivery at 14:00 on 2027-01-05",
    ],
)
def test_the_rest_is_left_to_the_model_check(text: str) -> None:
    assert read_numbers(text, lang="en") == ()


def test_an_unknown_language_is_an_error() -> None:
    with pytest.raises(UnknownLanguage):
        read_numbers("EUR 5", lang="xx")


@pytest.mark.parametrize(
    ("text", "ref"),
    [
        ("2027-01-15", DateRef(2027, 1, 15)),
        ("on 15.01.2027.", DateRef(2027, 1, 15)),
        ("3/1/27", DateRef(2027, 1, 3)),
        ("1/25/2027", DateRef(2027, 1, 25)),
    ],
)
def test_a_date_in_digits(text: str, ref: DateRef) -> None:
    assert extract_dates(text) == [ref]


@pytest.mark.parametrize("text", ["31.02.2027", "SO-2026-14903", "15 January 2027", "10.0.0.1"])
def test_no_date(text: str) -> None:
    assert extract_dates(text) == []


def test_the_sentences_of_a_text() -> None:
    text = "Sie erhalten am 3. Januar 1.150,00 EUR, z.B. per Bank. Danke!\nBis bald"
    assert [s.strip() for s in split_sentences(text)] == [
        "Sie erhalten am 3. Januar 1.150,00 EUR, z.B. per Bank.",
        "Danke!",
        "Bis bald",
    ]
