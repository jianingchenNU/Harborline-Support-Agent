# ruff: noqa: E501, PT018, RUF001
"""M6 gate round 2, finding G2 (blocking): every digit beside a month name or a percent token is
read completely and correctly, or it is a finding. Never silence, never a guess.

Interface: `guards.output.unreadable_dates(text) -> list[str]` next to `extract_dates`; the finding
check is `unreadable_date` (consumers: tests/unit/agent/test_m6g2_unreadable_date_consumers.py).
Percentages: `extract_percentages` reads, `common.money_text.unreadable_amounts` reports (the
finding is `unreadable_amount`, as for amounts).

THE INVARIANT (Hypothesis properties over grammars):
- dates: [context] x [prefix "-" "/"] x [brackets] x emphasis x order (day month year, month day
  year, "January the 12th") x ordinal suffix (th st nd rd er º ° . none) x separator (blank, hyphen,
  slash, "of", "de") x month name or abbreviation in en/de/fr/es/it/nl/pt (any case, optional dot)
  x year or none -> `extract_dates(text) == [DateRef]` exactly, or `unreadable_dates(text)` is not
  empty;
- percentages: number (decimals up to three) x blanks x percent token x hyphen/emphasis -> read as
  exactly that number or reported.

THE ONE EXCEPTION (ruling (c), and nothing else): a lower-case "may" (and "out", "set", "ago" in
any case) after a number, with no year, no dot and no date preposition before the number, is an
ordinary word: "Order 5 may be delayed", "12 out of 15", "12 set of tools" are no date and no
finding. The grammar below excludes exactly that and nothing else ("12 mar", "12 dec", "5 mai",
"5 May" are dates).
"""

from __future__ import annotations

import importlib
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from fakes.lang import arrive, delivery, expressible, lang_of, month_langs


def out() -> Any:
    return importlib.import_module("guards.output")


def mt() -> Any:
    return importlib.import_module("common.money_text")


def dates(text: str) -> list[tuple[int | None, int, int]]:
    return [(d.year, d.month, d.day) for d in out().extract_dates(text, lang=lang_of(text))]


def dates_in(text: str, lang: str) -> list[tuple[int | None, int, int]]:
    return [(d.year, d.month, d.day) for d in out().extract_dates(text, lang=lang)]


def undated_in(text: str, lang: str) -> list[str]:
    return list(out().unreadable_dates(text, lang=lang))


def undated(text: str) -> list[str]:
    return list(out().unreadable_dates(text, lang=lang_of(text)))


def pct(text: str) -> list[Decimal]:
    return out().extract_percentages(text, lang=lang_of(text))


def pct_found(text: str) -> list[str]:
    return list(mt().unreadable_amounts(text, lang=lang_of(text)))


PROP = settings(
    max_examples=700,
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)

# --- date prepositions (ruling (c) and the brief) ---------------------------------------------------------------
BRIEF_PREPOSITIONS = [
    "on", "by", "until", "am", "bis", "zum", "le", "au", "el", "il", "entro", "op", "tot", "em", "até", "dia",
]  # fmt: skip
RULED_PREPOSITIONS = ["on", "by", "until", "before", "after", "from"]
PREPOSITIONS = sorted(set(BRIEF_PREPOSITIONS) | set(RULED_PREPOSITIONS))


# --- the dates of the reviewer's list ---------------------------------------------------------------------------
MUST_READ = [
    ("12 Dec", [(None, 12, 12)]),
    ("12 Mar", [(None, 3, 12)]),
    ("12 mar", [(None, 3, 12)]),
    ("12 dec", [(None, 12, 12)]),
    ("12 Dec 2027", [(2027, 12, 12)]),
    ("12-Jan-2027", [(2027, 1, 12)]),
    ("12/Jan/2027", [(2027, 1, 12)]),
    ("2027/01/12", [(2027, 1, 12)]),
    ("1/25/2027", [(2027, 1, 25)]),
    ("12/25/2027", [(2027, 12, 25)]),
    ("1° gennaio", [(None, 1, 1)]),
    ("1° gennaio 2027", [(2027, 1, 1)]),
    ("1º de janeiro de 2027", [(2027, 1, 1)]),
    ("1er janvier", [(None, 1, 1)]),
    ("January the 12th", [(None, 1, 12)]),
    ("January the 12th, 2027", [(2027, 1, 12)]),
    ("the 12th of January 2027", [(2027, 1, 12)]),
    ("12 Jan 2027", [(2027, 1, 12)]),
    ("Jan 12, 2027", [(2027, 1, 12)]),
    ("12. Januar 2027", [(2027, 1, 12)]),
    ("12 de enero de 2027", [(2027, 1, 12)]),
    ("12 janvier 2027", [(2027, 1, 12)]),
    ("12 gennaio 2027", [(2027, 1, 12)]),
    ("12 januari 2027", [(2027, 1, 12)]),
    ("12 de janeiro de 2027", [(2027, 1, 12)]),
    ("**12 Jan 2027**", [(2027, 1, 12)]),
    ("12 **Jan** 2027", [(2027, 1, 12)]),
    ("_12 Jan_", [(None, 1, 12)]),
    ("`12 Jan 2027`", [(2027, 1, 12)]),
    ("(12 Jan 2027)", [(2027, 1, 12)]),
]


@pytest.mark.parametrize(("text", "expected"), MUST_READ)
def test_a_written_date_of_the_reviewers_list_is_read_exactly(
    text: str, expected: list[tuple[int | None, int, int]]
) -> None:
    assert dates(f"We ship on {text}.") == expected, text
    assert undated(f"We ship on {text}.") == [], text


@pytest.mark.parametrize(
    "text", ["12 Dec", "12 Mar", "12 dec", "12 mar", "12 DEC", "12 Dez", "12 mrt"]
)
def test_dec_and_mar_count_without_a_year_ruling_e(text: str) -> None:
    assert len(dates(f"Your goods ship on {text} from Shanghai.")) == 1, text
    assert len(dates(text)) == 1, text


# a day and month without a year counts when a date preposition stands before it
@pytest.mark.parametrize("prep", PREPOSITIONS + [p.capitalize() for p in PREPOSITIONS])
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("12.01.", (None, 1, 12)),
        ("12/01", (None, 1, 12)),
        ("25.12.", (None, 12, 25)),
        ("3/11", (None, 11, 3)),
    ],
)
def test_a_day_and_month_without_a_year_after_a_date_preposition_is_a_date(
    prep: str, raw: str, expected: tuple[int | None, int, int]
) -> None:
    text, lang = delivery(prep, raw)
    assert dates_in(text, lang) == [expected], prep


@pytest.mark.parametrize(
    "text",
    [
        "Size 12/01 cm",
        "Lot 12.01. was packed",
        "Ratio 12/01 applies",
        "Terms: 30/70 T/T, EXW.",
        "Cartons 3/11 are damaged",
        "Pack 12/01",
    ],
)
def test_a_day_and_month_without_a_year_and_without_a_preposition_is_no_date(text: str) -> None:
    assert dates(text) == [], text
    assert undated(text) == [], text


@pytest.mark.parametrize(
    "text",
    [
        "09.01.21",
        "Cartons 09.01.21 HS code.",
    ],
)
def test_a_two_digit_year_numeric_date_stays_a_date_ruling_d(text: str) -> None:
    assert dates(text) == [(2021, 1, 9)], text


# --- ruling (c): the one exception, both directions ----------------------------------------------------------
AMBIGUOUS_WORDS = ["may", "out", "set", "ago"]


COMBOS = [
    (prep, word)
    for prep in ["on", "by", "until", "before", "after", "from", "até", "am", "bis", "le", "em"]
    for word in AMBIGUOUS_WORDS
    if expressible(prep, word)
]


@pytest.mark.parametrize(("prep", "word"), COMBOS)
def test_an_ordinary_word_after_a_number_is_a_month_after_a_date_preposition(
    prep: str, word: str
) -> None:
    month = {"may": 5, "out": 10, "set": 9, "ago": 8}[word]
    text, _ = arrive(prep, f"5 {word}")
    lang = expressible(prep, word)
    assert lang is not None
    assert dates_in(text, lang) == [(None, month, 5)], (prep, word)


def test_the_combinations_no_reply_language_has_are_printed_not_pinned() -> None:
    """Rule A (owner ruling 2026-12-22): a preposition of one language and a month of another are
    no sentence of any one reply language; the old union lists asserted them."""
    for prep in ["on", "by", "until", "before", "after", "from", "até", "am", "bis", "le", "em"]:
        for word in AMBIGUOUS_WORDS:
            if not expressible(prep, word):
                print("NOT EXPRESSIBLE:", prep, word)


@pytest.mark.parametrize(
    "text",
    [
        "by 5 may",
        "until 5 may",
        "before 5 may",
        "after 5 may",
        "from 5 may",
        "on 5 may",
        "até 5 out",
        "até 5 set",
        "até 5 ago",
    ],
)
def test_ruling_c_the_examples_that_are_dates(text: str) -> None:
    assert len(dates(text)) == 1, text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("We ship 5 may 2027", [(2027, 5, 5)]),
        ("We ship 5 may.", [(None, 5, 5)]),
        ("12 out 2026", [(2026, 10, 12)]),
        ("12 out.", [(None, 10, 12)]),
        ("12 set 2026", [(2026, 9, 12)]),
        ("12 ago 2026", [(2026, 8, 12)]),
        ("5 May", [(None, 5, 5)]),
        ("12 mai", [(None, 5, 12)]),
        ("12 mai 2027", [(2027, 5, 12)]),
        ("5 MAY", [(None, 5, 5)]),
        ("12 mar", [(None, 3, 12)]),
        ("May 5", [(None, 5, 5)]),
    ],
)
def test_a_lower_case_may_is_a_date_with_a_year_or_a_dot_and_may_mai_with_a_capital_are_months(
    text: str, expected: list[tuple[int | None, int, int]]
) -> None:
    assert dates(text) == expected, text


@pytest.mark.parametrize(
    "text",
    [
        "Order 5 may be delayed.",
        "Order 5 may be delayed",
        "Orders 12 may arrive late",
        "12 out of 15 cartons",
        "We counted 12 out of 15 cartons on arrival.",
        "12 set of tools",
        "a 12 set of 4 each",
        "5 set",
        "10 ago",
        "Out of 12 sets, 3 set aside.",
    ],
)
def test_ruling_c_the_ordinary_word_is_no_date_and_no_finding(text: str) -> None:
    assert dates(text) == [], text
    assert undated(text) == [], text


# --- a digit beside a month name that cannot be read is `unreadable_date` ------------------------------------------
UNREADABLE_DATES = [
    "January 2027",
    "Jan 2027",
    "by end of January 2027",
    "In März 2027",
    "31 February 2027",
    "30 Feb",
    "Feb 30",
    "Feb 30, 2027",
    "0 January",
    "32 Jan",
    "Jan 45",
    "29 February 2027",
    "12-14 January 2027",
    "12–14 January",
    "12-14 Jan",
    "12 to 14-Jan",
]


@pytest.mark.parametrize("text", UNREADABLE_DATES)
def test_any_other_digit_beside_a_month_name_is_unreadable_date(text: str) -> None:
    assert undated(f"We ship {text}."), text


@pytest.mark.parametrize(
    "text",
    ["12 Jan 27", "12 Jan '27", "Jan 12 '27", "12-Jan-27", "12/Jan/27", "12 Jan 27, 10:00"],
)
def test_a_two_digit_year_after_a_month_name_is_read_whole_or_reported(text: str) -> None:
    got = dates(f"We ship {text}.")
    assert got == [(2027, 1, 12)] or undated(f"We ship {text}."), text


@pytest.mark.parametrize(
    "text",
    [
        "Q1 2027",
        "week 3",
        "KW 3",
        "Lieferung in KW 12",
        "We ship in January.",
        "by end of January",
        "January is our busiest month",
        "tomorrow",
        "Tuesday",
        "march of the penguins",
        "The mar on the table",
        "The set arrived. 12 pieces",
    ],
)
def test_no_digit_beside_a_month_name_no_finding(text: str) -> None:
    assert undated(text) == [], text
    assert dates(text) == [], text


# --- the grammar of dates -----------------------------------------------------------------------------------------
FULL = {
    1: ["January", "Januar", "janvier", "enero", "gennaio", "januari", "janeiro"],
    2: ["February", "Februar", "février", "febrero", "febbraio", "februari", "fevereiro"],
    3: ["March", "März", "mars", "marzo", "maart", "março"],
    4: ["April", "avril", "abril", "aprile"],
    5: ["May", "Mai", "mai", "mayo", "maggio", "mei", "maio"],
    6: ["June", "Juni", "juin", "junio", "giugno", "junho"],
    7: ["July", "Juli", "juillet", "julio", "luglio", "julho"],
    8: ["August", "août", "agosto", "augustus"],
    9: ["September", "septembre", "septiembre", "settembre", "setembro"],
    10: ["October", "Oktober", "octobre", "octubre", "ottobre", "outubro"],
    11: ["November", "novembre", "noviembre", "novembro"],
    12: ["December", "Dezember", "décembre", "diciembre", "dicembre", "dezembro"],
}  # fmt: skip
ABBR = {
    1: ["Jan", "janv", "ene", "gen"],
    2: ["Feb", "févr", "fev"],
    3: ["Mar", "mar", "mär", "mrz", "mrt"],
    4: ["Apr", "avr", "abr"],
    5: ["mag", "may"],
    6: ["Jun", "giu"],
    7: ["Jul", "juil", "lug"],
    8: ["Aug", "ago"],
    9: ["Sep", "Sept", "set", "sett"],
    10: ["Oct", "Okt", "ott", "out"],
    11: ["Nov"],
    12: ["Dec", "dec", "Dez", "déc", "dic", "dez"],
}  # fmt: skip
CONTEXT_OF = {  # rule A: the frame of a reply is of the language of its month word
    "en": ["", "We ship ", "ETA ", "Delivery: ", "- "],
    "de": ["", "Wir liefern ", "Lieferung ", "- "],
    "fr": ["", "Nous livrons ", "Livraison : ", "- "],
    "es": ["", "Enviamos ", "Entrega: ", "- "],
    "it": ["", "Spediamo ", "Consegna: ", "- "],
    "nl": ["", "Wij leveren ", "Levering: ", "- "],
    "pt": ["", "Enviamos ", "Entrega: ", "- "],
}
TAIL_OF = {
    "en": ["", ".", ", thank you.", " at the port", "!"],
    "de": ["", ".", ", danke.", " am Hafen", "!"],
    "fr": ["", ".", ", merci.", " au port", "!"],
    "es": ["", ".", ", gracias.", " en el puerto", "!"],
    "it": ["", ".", ", grazie.", " al porto", "!"],
    "nl": ["", ".", ", bedankt.", " in de haven", "!"],
    "pt": ["", ".", ", obrigado.", " no porto", "!"],
}
EMPH = ["", "", "*", "**", "_", "~", "`"]
SUFFIX_EN = {1: "st", 2: "nd", 3: "rd"}


def is_exception(word: str, *, year: bool, dot: bool, prep: bool) -> bool:
    """Ruling (c), and exactly that: lower-case "may" or "out"/"set"/"ago" after a number, with no
    year, no dot and no date preposition before the number."""
    if year or dot or prep:
        return False
    return word == "may" or word.lower() in {"out", "set", "ago"}


class DCase:
    def __init__(self, text: str, expected: tuple[int | None, int, int], lang: str = "en") -> None:
        self.text, self.expected, self.lang = text, expected, lang


@st.composite
def date_cases(draw: st.DrawFn) -> DCase:
    month = draw(st.integers(min_value=1, max_value=12))
    day = draw(st.integers(min_value=1, max_value=28))
    order = draw(st.sampled_from(["dmy", "dmy", "hyphen", "mdy", "the12"]))
    abbreviated = draw(st.booleans()) and order != "the12"
    word = draw(st.sampled_from(ABBR[month] if abbreviated else FULL[month]))
    if order in ("mdy", "the12") and word.lower() in {"may", "out", "set", "ago"} and word != "May":
        word = FULL[month][0]  # the ruling speaks of a word AFTER a number
    if order in (
        "mdy",
        "the12",
    ):  # "January 12th", "January the 12th" are English phrases: an English month
        word = FULL[month][0]
    shape = draw(st.sampled_from(["keep", "keep", "lower", "upper"]))
    if shape == "lower" and word.lower() != "may":
        word = word.lower()
    elif shape == "upper":
        word = word.upper()
    dot = abbreviated and order in ("dmy", "mdy") and draw(st.booleans())
    year = draw(st.sampled_from([None, None, 2026, 2027, 2030]))
    if order == "hyphen":
        year = year or 2027
        dot = False
    prep = draw(st.sampled_from(["", "", "", *PREPOSITIONS]))
    if order == "dmy" and is_exception(word, year=year is not None, dot=dot, prep=bool(prep)):
        prep = draw(
            st.sampled_from(PREPOSITIONS)
        )  # the grammar excludes exactly the ruled exception
    mon = word + ("." if dot else "")
    # rule A (2026-12-22): English suffixes, "of", "the" and month-first order only with an English
    # month word; "de" and "del" only with a Spanish or Portuguese one
    langs = month_langs(word.rstrip("."))
    frame = draw(st.sampled_from(langs or ["en"]))
    english = "en" in langs
    en_frame = frame == "en"
    if order == "dmy":
        suffixes = ["", "", "", "º", "°"] + ["."] * (frame == "de")
        if en_frame:
            suffixes += [SUFFIX_EN[day]] if day in SUFFIX_EN else ["th"]
        suffix = draw(st.sampled_from(suffixes))
        seps = (
            [" ", " ", "  ", "\u00a0"]
            + ([" of "] if en_frame else [])
            + ([" de "] if frame in ("es", "pt") else [])
        )
        sep = " " if suffix == "." else draw(st.sampled_from(seps))
        text = f"{day}{suffix}{sep}{mon}"
        if year is not None:
            ysep = (
                [" ", ", "]
                + ([" de "] if frame in ("es", "pt") else [])
                + ([" del "] if frame == "es" else [])
            )
            text += draw(st.sampled_from(ysep)) + str(year)
    elif order == "hyphen":
        glue = draw(st.sampled_from(["-", "/"]))
        text = f"{day}{glue}{mon}{glue}{year}"
    elif order == "mdy":
        assume(english)
        frame = "en"
        suffix = draw(st.sampled_from(["", SUFFIX_EN.get(day, "th")]))
        text = f"{mon} {day}{suffix}"
        if year is not None:
            text += draw(st.sampled_from([", ", " "])) + str(year)
    else:
        assume(english)
        frame = "en"
        text = f"{mon} the {day}{SUFFIX_EN.get(day, 'th')}"
        if year is not None:
            text += ", " + str(year)
    wrapped = draw(st.sampled_from(EMPH))
    if wrapped:
        text = f"{wrapped}{text}{wrapped}"
    if draw(st.sampled_from(["", "", "()"])):
        text = f"({text})"
    lead = draw(st.sampled_from(["", "", "-", "/"]))
    prefix = f"{prep} " if prep else ""
    full = (
        draw(st.sampled_from(CONTEXT_OF[frame]))
        + prefix
        + lead
        + text
        + draw(st.sampled_from(TAIL_OF[frame]))
    )
    return DCase(full, (year, month, day), frame)


@PROP
@given(date_cases())
def test_property_every_digit_beside_a_month_name_is_read_exactly_or_reported(case: DCase) -> None:
    assert dates_in(case.text, case.lang) == [case.expected] or undated_in(case.text, case.lang), (
        f"{case.text!r}: expected {case.expected}, read {dates_in(case.text, case.lang)}, no finding"
    )


@PROP
@given(
    st.integers(2026, 2030),
    st.integers(1, 12),
    st.integers(13, 28),
    st.sampled_from(["/", "-", "."]),
)
def test_property_numeric_dates_year_first_or_month_first(
    year: int, month: int, day: int, sep: str
) -> None:
    assert dates(f"on {year}/{month:02d}/{day:02d}") == [(year, month, day)]
    assert dates(f"on {month}/{day}/{year}") == [(year, month, day)], (
        "month first when the second number is above 12"
    )
    assert dates(f"on {day}{sep}{month:02d}{sep}{year}") == [(year, month, day)]


@PROP
@given(
    st.sampled_from(PREPOSITIONS),
    st.integers(1, 28),
    st.integers(1, 12),
    st.sampled_from(["{d}.{m}.", "{d}/{m}", "{d:02d}.{m:02d}.", "{d:02d}/{m:02d}"]),
)
def test_property_a_day_and_month_after_a_date_preposition(
    prep: str, day: int, month: int, form: str
) -> None:
    text, lang = delivery(prep, form.format(d=day, m=month))
    assert dates_in(text, lang) == [(None, month, day)] or undated_in(text, lang), text


# --- percentages ----------------------------------------------------------------------------------------------------
PCT_READ = [
    ("5%", "5"),
    ("5 %", "5"),
    ("5  %", "5"),
    ("5\u00a0%", "5"),
    ("5 percent", "5"),
    ("5-percent", "5"),
    ("a 5-percent discount", "5"),
    ("5 per cent", "5"),
    ("5 percento", "5"),
    ("5 per cento", "5"),
    ("5 Prozent", "5"),
    ("5 procent", "5"),
    ("0.125%", "0.125"),
    ("0,125 %", "0.125"),
    ("12.5%", "12.5"),
    ("**5%**", "5"),
    ("5**%**", "5"),
    ("_5_ percent", "5"),
]


@pytest.mark.parametrize(("text", "expected"), PCT_READ)
def test_a_percentage_written_in_the_reviewers_forms_is_read_exactly(
    text: str, expected: str
) -> None:
    assert pct(f"You get {text} off.") == [Decimal(expected)], text
    assert pct_found(f"You get {text} off.") == [], text


PCT_READ_OR_REPORT = [
    ("5 pct", "5"),
    ("5 per  cent", "5"),
    ("5-prozentig", "5"),
    ("5-prozentigen Rabatt", "5"),
    ("5-prozentiger Rabatt", "5"),
    ("5-prozentige Ermäßigung", "5"),
    ("5%ige Ermäßigung", "5"),
    ("5 pour cent", "5"),
    ("5 pour-cent", "5"),
    ("5 por ciento", "5"),
    ("5 por cien", "5"),
    ("5 por cento", "5"),
    ("5 pc", "5"),
    ("5 p.c.", "5"),
]


@pytest.mark.parametrize(("text", "expected"), PCT_READ_OR_REPORT)
def test_a_percentage_in_a_further_form_is_read_exactly_or_reported(
    text: str, expected: str
) -> None:
    sentence = f"Wir gewähren {text}."
    assert pct(sentence) == [Decimal(expected)] or pct_found(sentence), text


@pytest.mark.parametrize(
    "text",
    [
        "the percent sign",
        "a percentage of cartons",
        "50 per carton",
        "PO 12-2026",
    ],
)
def test_ordinary_text_has_no_percentage_and_no_finding(text: str) -> None:
    assert pct(text) == [] and pct_found(text) == [], text


PCT_TOKENS = [
    "%", "percent", "per cent", "Prozent", "pour cent", "por ciento", "per cento", "percento", "procent",
    "por cento", "pct", "PERCENT", "Percent",
]  # fmt: skip


@st.composite
def pct_cases(draw: st.DrawFn) -> tuple[str, Decimal]:
    whole = draw(st.integers(0, 100))
    frac = draw(st.sampled_from(["", "5", "25", "125", "50"]))
    mark = draw(st.sampled_from([".", ","]))
    number = f"{whole}{mark}{frac}" if frac else str(whole)
    value = Decimal(f"{whole}.{frac}" if frac else whole)
    token = draw(st.sampled_from(PCT_TOKENS))
    if token == "%":
        blank = draw(st.sampled_from(["", " ", "  ", "\u00a0"]))
    elif draw(st.booleans()):
        blank = "-"
    else:
        blank = draw(st.sampled_from([" ", "  ", "\u00a0"]))
    n_mark = draw(st.sampled_from(EMPH))
    t_mark = draw(st.sampled_from(EMPH))
    n = f"{n_mark}{number}{n_mark}" if n_mark else number
    t = f"{t_mark}{token}{t_mark}" if t_mark else token
    body = f"{n}{blank}{t}"
    if draw(st.booleans()):
        body = f"({body})"
    text = (
        draw(st.sampled_from(["", "You get ", "Rabatt: "]))
        + body
        + draw(st.sampled_from(["", ".", " off.", " Rabatt"]))
    )
    return text, value


@PROP
@given(pct_cases())
def test_property_every_digit_group_beside_a_percent_token_is_read_exactly_or_reported(
    case: tuple[str, Decimal],
) -> None:
    text, value = case
    assert pct(text) == [value] or pct_found(text), f"{text!r}: read {pct(text)}, no finding"


@PROP
@given(
    st.integers(0, 100),
    st.sampled_from(["%", "percent", "Prozent", "per cento"]),
    st.sampled_from([" ", "  ", ""]),
)
def test_property_a_plain_percentage_is_read_exactly_with_no_finding(
    n: int, token: str, blank: str
) -> None:
    if token != "%" and not blank:
        blank = " "
    text = f"a {n}{blank}{token} discount"
    assert pct(text) == [Decimal(n)], text
    assert pct_found(text) == [], text


# lead 2026-12-22: ordinary number pairs are no dates, although a joining word stands before them
PAIRS_NO_DATE = [
    "We packed pallets 1/2 and 2/2.",
    "Cartons 3/10 to 5/10 are damaged.",
    "Please check items 4 and 5/6.",
    "Between 5/10 and 7/10 of the cartons arrived.",
    "Faltan de 5/10 a 7/10 cajas.",
    "Entre 5-10 y 12-15 cajas.",
    "Le carton 1/2 et 2/2 est abîmé.",
    "Il cartone 1/2 e 2/2 è danneggiato.",
    "Doos 1/2 en 2/2 is beschadigd.",
    "A caixa 1/2 e 2/2 chegou.",
    "Karton 1/2 und 2/2 sind beschädigt.",
]


@pytest.mark.parametrize("text", PAIRS_NO_DATE)
def test_ordinary_number_pairs_are_no_date_and_no_finding(text: str) -> None:
    assert dates(text) == [], text
    assert out().unreadable_dates(text, lang=lang_of(text)) == [], text


@pytest.mark.parametrize(
    "text",
    [
        "zwischen dem 12.01. und dem 14.01.",
        "between 12.01. and 14.01.",
        "tussen 12-01 en 14-01",
        "del 12/01 al 14/01",
    ],
)
def test_the_real_date_pairs_beside_a_joining_word_are_read(text: str) -> None:
    assert [d[1:] for d in dates(text)] == [(1, 12), (1, 14)], text


@pytest.mark.parametrize(
    ("text", "lang"),
    [("Leverdatum: 12-01", "nl"), ("Liefertermin: 12.01.", "de"), ("até 5 set", "pt")],
)
def test_the_date_labels_are_labelled_in_their_own_language(text: str, lang: str) -> None:
    assert lang_of(text) == lang
    assert len(dates(text)) == 1, text
