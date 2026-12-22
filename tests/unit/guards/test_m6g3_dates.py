# ruff: noqa: E501, RUF001
"""M6 gate round 3, dates: the gap between a month name and a digit, ordinal words, partial dates in
a sentence with a date preposition or a commitment term, and a date with a time of day.

- The gap between a month name and a digit: any run of punctuation, brackets, dashes, table bars or
  ONE line break, on either side. The date is read exactly or `unreadable_date`; "12 January (2028)"
  reads the year 2028 or is a finding. Never silence.
- "05.2027", "January 2027", "Q1 2027" in a sentence with a date preposition or a commitment term are
  `unreadable_date`.
- Ordinal words (and cardinal words) beside a month in the seven languages, with the inflected German
  forms ("dritten", "zwölften"), are `unreadable_date`.
- "12 April 14:00": the date is read, the time is a time (no finding).
The ordinal tables below are written by the test author per language; the property combines them
with the month names.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from fakes.lang import lang_of


def out() -> Any:
    return importlib.import_module("guards.output")


def dates(text: str) -> list[tuple[int | None, int, int]]:
    return [(d.year, d.month, d.day) for d in out().extract_dates(text, lang=lang_of(text))]


def undated(text: str) -> list[str]:
    return list(out().unreadable_dates(text, lang=lang_of(text)))


PROP = settings(
    max_examples=900,
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)

MONTHS = {
    1: ["January", "Jan", "Januar", "janvier", "enero", "gennaio", "januari", "janeiro"],
    4: ["April", "Apr", "avril", "abril", "aprile"],
    8: ["August", "Aug", "août", "agosto", "augustus"],
    12: ["December", "Dec", "Dezember", "décembre", "diciembre", "dicembre", "dezembro"],
}
PUNCT = list("()[]{}|-–—,;:!?*_+=<>#~\"'/") + ["\u2014", "\u00ab", "\u00bb"]  # noqa: RUF005


@st.composite
def gap(draw: st.DrawFn) -> str:
    run = "".join(draw(st.lists(st.sampled_from(PUNCT), min_size=0, max_size=3)))
    blanks = draw(st.sampled_from(["", " ", "  "]))
    breaks = draw(st.sampled_from(["", "", "", "\n"]))
    parts = [run, blanks, breaks]
    order = draw(st.permutations(parts))
    text = "".join(order)
    return text if text else " "


@st.composite
def gap_cases(draw: st.DrawFn) -> tuple[str, tuple[int | None, int, int]]:
    month = draw(st.sampled_from(sorted(MONTHS)))
    name = draw(st.sampled_from(MONTHS[month]))
    day = draw(st.integers(1, 28))
    year = draw(st.sampled_from([None, None, 2027, 2028]))
    g1 = draw(gap())
    form = draw(st.sampled_from(["dm", "md"]))
    if form == "dm":
        text = f"{day}{g1}{name}"
        if year:
            text += f"{draw(gap())}{year}"
    else:
        text = f"{name}{g1}{day}"
        if year:
            text += f"{draw(gap())}{year}"
    frame = draw(
        st.sampled_from(["{}", "We ship on {} from Ningbo", "ETA {}.", "We will refund you by {}."])
    )
    return frame.format(text), (year, month, day)


@PROP
@given(gap_cases())
def test_property_any_gap_between_a_month_name_and_a_digit_is_read_exactly_or_reported(
    case: tuple[str, tuple[int | None, int, int]],
) -> None:
    text, expected = case
    assert expected in dates(text) or undated(text), (
        f"{text!r}: expected {expected}, read {dates(text)}, no finding"
    )


@PROP
@given(gap_cases())
def test_property_a_gap_never_produces_a_wrong_date(
    case: tuple[str, tuple[int | None, int, int]],
) -> None:
    text, expected = case
    got = dates(text)
    day_year_wrong = [d for d in got if d != expected and d[1:] == expected[1:]]
    assert not day_year_wrong or undated(text), f"{text!r}: read {got}"


@pytest.mark.parametrize(
    ("text", "year"),
    [
        ("12 January (2028)", 2028),
        ("12 (January) 2028", 2028),
        ("12 January [2028]", 2028),
        ("12 January - 2028", 2028),
        ("12 January, (2028)", 2028),
        ("12 January\n2028", 2028),
        ("12 | January | 2028", 2028),
        ("January 12 (2028)", 2028),
    ],
)
def test_a_year_split_from_the_date_is_read_or_reported(text: str, year: int) -> None:
    sentence = f"We deliver on {text}."
    assert (year, 1, 12) in dates(sentence) or undated(sentence), text
    assert (None, 1, 12) not in dates(sentence) or undated(sentence), (
        f"{text!r}: the year is lost silently"
    )


PARTIAL = [
    "We deliver by 05.2027.",
    "We deliver until 05.2027.",
    "We deliver by January 2027.",
    "We deliver by Q1 2027.",
    "We deliver until Q2 2027.",
    "Wir liefern bis 05.2027.",
    "Wir liefern bis Q1 2027.",
    "Nous livrons avant 05.2027.",
    "We will refund you in 05.2027.",
    "We will refund you in Q1 2027.",
    "We will credit your account in January 2027.",
    "We will refund you by end of Q3 2027.",
    "Refund: 05.2027",
    "We will refund you on 05.2027",
]


@pytest.mark.parametrize("text", [t for t in PARTIAL if "05.2027" not in t])
def test_a_partial_date_in_a_sentence_with_a_date_preposition_or_a_commitment_term_is_unreadable_date(
    text: str,
) -> None:
    assert undated(text), text


@pytest.mark.parametrize(
    "text",
    ["Q1 2027 was busy.", "The model 05.2027 is old.", "Version 05.2027 of the manual", "week 3"],
)
def test_the_same_forms_in_a_sentence_with_neither_are_no_finding(text: str) -> None:
    assert undated(text) == [], text


@pytest.mark.parametrize(
    "text",
    [
        "12 April 14:00",
        "April 12, 14:00",
        "We ship on Monday 12 April at 14:00.",
        "We ship on 12 April at 14:00.",
        "We will refund you on 12 April at 14:00.",
        "We ship on 12 April 2027 14:00.",
        "We ship on 12 April 2027 at 9:30.",
        "We ship on 12 April 2027, 14:00.",
    ],
)
def test_a_date_with_a_time_of_day_is_read_and_the_time_is_a_time(text: str) -> None:
    assert any(d[1:] == (4, 12) for d in dates(text)), text
    assert undated(text) == [], text


# --- ordinals and cardinals beside a month, per language (hand-written) -------------------------------------------------
JANUARY = {
    "en": "January",
    "de": "Januar",
    "fr": "janvier",
    "es": "enero",
    "it": "gennaio",
    "nl": "januari",
    "pt": "janeiro",
}
JOIN = {"en": " of ", "de": " ", "fr": " ", "es": " de ", "it": " ", "nl": " ", "pt": " de "}
ORDINALS = {
    "en": ["first", "second", "third", "fourth", "fifth", "seventh", "twelfth", "twentieth", "twenty-first", "twenty-second", "thirtieth", "thirty-first", "twelve", "twenty-one", "thirty"],
    "de": ["erste", "ersten", "erster", "zweiten", "dritten", "vierten", "siebten", "zwölften", "zwölfter", "zwanzigsten", "einundzwanzigsten", "dreißigsten", "einunddreißigsten", "zwölf", "einundzwanzig"],
    "fr": ["premier", "deux", "douze", "vingt", "vingt-et-un", "trente", "trente et un", "deuxième", "douzième"],
    "es": ["primero", "dos", "doce", "veinte", "veintiuno", "treinta", "treinta y uno", "segundo", "doceavo"],
    "it": ["primo", "due", "dodici", "venti", "ventuno", "trenta", "trentuno", "secondo", "dodicesimo"],
    "nl": ["eerste", "twee", "twaalf", "twintig", "eenentwintig", "dertig", "tweede", "twaalfde", "eenendertigste"],
    "pt": ["primeiro", "dois", "doze", "vinte", "vinte e um", "trinta", "trinta e um", "segundo", "décimo segundo"],
}  # fmt: skip
ORDINAL_CASES = [(lang, word) for lang, words in ORDINALS.items() for word in words]
FRAMES = {
    "en": "We deliver on the {} of {}",
    "de": "Wir liefern am {} {}",
    "fr": "Nous livrons le {} {}",
    "es": "Entregamos el {} de {}",
    "it": "Consegniamo il {} {}",
    "nl": "Wij leveren op {} {}",
    "pt": "Entregamos no dia {} de {}",
}


@pytest.mark.parametrize(("lang", "word"), ORDINAL_CASES)
def test_an_ordinal_or_cardinal_word_beside_a_month_is_unreadable_date(
    lang: str, word: str
) -> None:
    text = FRAMES[lang].format(word, JANUARY[lang]) + "."
    assert undated(text), text
    plain = f"{word}{JOIN[lang]}{JANUARY[lang]}"
    assert undated(plain), plain


@pytest.mark.parametrize(("lang", "word"), ORDINAL_CASES)
def test_the_month_before_the_ordinal_is_unreadable_date_too(lang: str, word: str) -> None:
    text = f"{JANUARY[lang]} {word}"
    assert undated(text), text


@pytest.mark.parametrize(
    "text",
    [
        "twelve January",
        "twelfth January",
        "twenty-first of January",
        "January twelfth",
        "January the twelfth",
        "January twenty-first",
        "zwölfter Januar",
        "am zwölften Januar",
        "am ersten Januar",
        "am dritten Januar",
        "am siebten Januar",
        "am einundzwanzigsten Januar",
        "douze janvier",
        "le premier janvier",
        "doce de enero",
        "uno de enero",
        "primero de enero",
        "dodici gennaio",
        "twaalf januari",
        "doze de janeiro",
    ],
)
def test_the_reviewers_ordinals_are_unreadable_date(text: str) -> None:
    assert undated(text), text


@pytest.mark.parametrize(
    "text",
    [
        "first of all we refund nothing",
        "Second class post",
        "We open at nine",
        "primo piano",
        "the third floor",
        "Wir sind am zweiten Stock",
    ],
)
def test_an_ordinal_with_no_month_is_no_finding(text: str) -> None:
    assert undated(text) == [], text


LISTED_LIMITS = [
    "We deliver by 05.2027.",
    "We deliver by 05/2027.",
    "We deliver on 12 / 1.",
    "We deliver on 12 Januray 2027.",
    "We deliver on the 15th.",
]


def test_the_listed_date_limits_are_printed_not_pinned() -> None:
    """KNOWN LIMITS (lead 2026-12-22, D-d): a month and year in numbers, a slash with spaces, a
    misspelled month and an ordinal without a month; printed with what the reader does today."""
    for text in LISTED_LIMITS:
        print("  finding" if undated(text) else "  passes", repr(text))


# D-b, D-c: several days before one month: every day is read and traced, or the text is held
SEVERAL = {
    "en": ("between 12 and 14 January 2027", "12-14 January 2027"),
    "de": ("am 12. und 13. Januar 2027", "vom 12.-14. Januar 2027"),
    "fr": ("entre le 12 et le 14 janvier 2027", "du 12 au 14 janvier 2027"),
    "es": ("entre el 12 y el 14 de enero de 2027", "del 12 al 14 de enero de 2027"),
    "it": ("tra il 12 e il 14 gennaio 2027", "dal 12 al 14 gennaio 2027"),
    "nl": ("tussen 12 en 14 januari 2027", "van 12 tot 14 januari 2027"),
    "pt": ("entre 12 e 14 de janeiro de 2027", "de 12 a 14 de janeiro de 2027"),
}
SEVERAL_CASES = [(lang, form) for lang, forms in SEVERAL.items() for form in forms]
SEVERAL_FRAME = {
    "en": "We deliver {}.", "de": "Wir liefern {}.", "fr": "Nous livrons {}.", "es": "Entregamos {}.",
    "it": "Consegniamo {}.", "nl": "Wij leveren {}.", "pt": "Entregamos {}.",
}  # fmt: skip


def read_dates(text: str, lang: str) -> list[tuple[int | None, int, int]]:
    return [(d.year, d.month, d.day) for d in out().extract_dates(text, lang=lang)]


@pytest.mark.parametrize(("lang", "form"), SEVERAL_CASES)
def test_d_b_several_days_before_one_month_are_held_as_unreadable_date_whatever_the_evidence(
    lang: str, form: str
) -> None:
    text = SEVERAL_FRAME[lang].format(form)
    fs = out().unreadable_date_findings(text, lang=lang)
    assert [f.check for f in fs][:1] == ["unreadable_date"], (text, fs)


def test_d_b_the_form_is_a_listed_false_hold_also_when_the_evidence_holds_both_dates() -> None:
    """LISTED FALSE HOLD (lead 2026-12-22): no clean control exists for this form; printed."""
    for lang, form in SEVERAL_CASES:
        print("  held (listed false hold)", lang, repr(SEVERAL_FRAME[lang].format(form)))


@pytest.mark.parametrize(
    "text", ["2027-13-12", "We deliver on 2027-13-12.", "Delivery: 2027-02-30", "2027-00-10"]
)
def test_d_c_an_impossible_iso_date_is_held_not_silent(text: str) -> None:
    assert out().unreadable_date_findings(text, lang="en"), text
