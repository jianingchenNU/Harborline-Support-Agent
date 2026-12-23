# ruff: noqa: E501, RUF001
"""M6 gate round 2, finding G2 (blocking): every digit group beside a currency token is read
completely and correctly, or it is a finding. Never silence, never a guess.

THE INVARIANT (the most important test of this file, a Hypothesis property over a GRAMMAR, not a
list of examples): for a text built from

    context x [sign] x [brackets] x emphasis x (currency token, number) in either order x
    blanks (one, two, no-break, none) or a hyphen x currency kind (code in any case, sign incl.
    "A$" "US$" "C$", currency word in en/de/fr/es/it/nl/pt) x number style (plain, en, de, fr with
    blank, no-break blank, narrow no-break blank, Swiss apostrophe) x decimals

the reading is either exactly the generated Money (`amounts_in_text(text) == [Money]`; a leading
minus or slash is dropped like the reader of 9ab8d4c did) or `unreadable_amounts(text)` is not empty.

Beside it:
- a CLEAN subset (no emphasis, sign or bracket) must be read exactly and with no finding, so the
  reader cannot satisfy the invariant by reporting everything;
- magnitudes (k, m, mio, bn, thousand, million, ...) and more decimals than the currency allows
  are always a finding, and the bare number is never read;
- the NO-REGRESSION differential: a frozen copy of the reader of 9ab8d4c lives in this file; for
  every string, every amount it read is still read, or the text has a finding.

Interface (unchanged): `common.money_text.amounts_in_text`, `unreadable_amounts`.
"""

from __future__ import annotations

import importlib
import re
from decimal import Decimal, InvalidOperation
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from common.money import Money, minor_units
from fakes.lang import forced, lang_of


def mt() -> Any:
    return importlib.import_module("common.money_text")


def read(text: str) -> list[tuple[int, str]]:
    return [(m.amount_minor, m.currency) for m in mt().amounts_in_text(text, lang=lang_of(text))]


def found(text: str) -> list[str]:
    return list(mt().unreadable_amounts(text, lang=lang_of(text)))


PROP = settings(
    max_examples=600,
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)


# --- the frozen reader of 9ab8d4c (packages/common/src/common/money_text.py at that commit) -----------------
OLD_SIGNS = {"€": "EUR", "$": "USD", "£": "GBP"}
_OLD_CUR = r"(?:[A-Z]{3}|[€$£])"
_OLD_NUM = r"\d(?:[\d.,'\u00a0\u202f ]*\d)?"
_OLD_AMOUNT = re.compile(
    rf"(?<![A-Za-z0-9])(?:(?P<c1>{_OLD_CUR})\s?(?P<n1>{_OLD_NUM})|(?P<n2>{_OLD_NUM})\s?(?P<c2>{_OLD_CUR}))"
    r"(?![A-Za-z0-9])"
)


def _old_number(raw: str, decimals: int) -> Decimal | None:
    text = re.sub(r"['\u00a0\u202f ]", "", raw)
    commas, dots = text.count(","), text.count(".")
    if commas and dots:
        decimal_mark = "," if text.rfind(",") > text.rfind(".") else "."
    elif commas + dots == 1:
        mark = "," if commas else "."
        tail = text.rsplit(mark, 1)[1]
        decimal_mark = mark if 0 < len(tail) <= max(decimals, 2) and len(tail) != 3 else ""
    else:
        decimal_mark = ""
    if decimal_mark:
        whole, _, frac = text.rpartition(decimal_mark)
        whole = whole.replace(",", "").replace(".", "")
        text = f"{whole}.{frac}"
    else:
        text = text.replace(",", "").replace(".", "")
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


IDENTIFIER = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{2,}(?:[-/#][A-Za-z0-9#]+)+")


def inside_identifier(text: str, start: int, end: int) -> bool:
    """M6 gate round 3, ruling 5: a number that 9ab8d4c took from inside an identifier (\"SO-2026-1 EUR 960\" read as EUR 1.00) is a wrong value."""
    return any(
        m.start() <= start and end <= m.end() and re.search(r"\d", m.group(0))
        for m in IDENTIFIER.finditer(text)
    )


def old_reading(text: str, *, skip_identifiers: bool = False) -> list[tuple[int, str]]:
    found_: list[tuple[int, str]] = []
    for match in _OLD_AMOUNT.finditer(text):
        number = match.span("n1") if match.group("n1") else match.span("n2")
        if skip_identifiers and inside_identifier(text, *number):
            continue
        sign = match.group("c1") or match.group("c2") or ""
        currency = OLD_SIGNS.get(sign, sign)
        try:
            decimals = minor_units(currency)
        except ValueError:
            continue
        value = _old_number(match.group("n1") or match.group("n2") or "", decimals)
        if value is None:
            continue
        try:
            money = Money.from_decimal(value, currency)
        except ValueError:
            continue
        found_.append((money.amount_minor, money.currency))
    return found_


def is_subsequence(small: list[Any], big: list[Any]) -> bool:
    it = iter(big)
    return all(any(x == y for y in it) for x in small)


TWO_TOKENS = re.compile(
    r"(?:[A-Za-z]{3}\s?(?:US|CA|A|C)?[$\u20ac\u00a3]|[$\u20ac\u00a3]\s?[A-Za-z]{3}\b)"
)  # M6 gate round 3: two currency tokens at one number ("CAD $960"): 9ab8d4c read USD, a wrong value

GLUED = re.compile(
    r"\d[\d.,]*\d\s+\d[\d.,]*\d"
)  # two number groups side by side: 9ab8d4c glued them into one wrong value (c9)


def assert_no_regression(text: str) -> None:
    # R7 (lead 2026-12-22): "SO-2026-1 1,150.00 EUR" is EUR 1,150.00; the frozen reader glued the
    # identifier's last digit group to the amount, which is its wrong value, so it is cut out here
    old = old_reading(
        re.sub(r"\b[A-Z]{2,4}-(?:\d{4}-)?\d+\b|\bINV/\d{4}/\d+\b", "ID", text),
        skip_identifiers=True,
    )
    if not old or TWO_TOKENS.search(text) or GLUED.search(text):
        return
    new = read(text)
    assert is_subsequence(old, new) or found(text), (
        f"{text!r}: 9ab8d4c read {old}, now {new} and no finding"
    )


# --- the grammar ------------------------------------------------------------------------------------------------
#                code in any case        signs              words (before or after the number)             decimals
CUR: dict[str, dict[str, Any]] = {
    "EUR": {
        "code": ["EUR", "eur", "Eur"],
        "sign": ["€"],
        "word": ["euro", "euros", "Euro", "Euros", "EURO"],
        "dec": 2,
    },
    "USD": {
        "code": ["USD", "usd"],
        "sign": ["$", "US$", "USD$"],
        "word": ["dollar", "dollars", "Dollar", "US dollars", "US-Dollar", "dólares", "dollari"],
        "dec": 2,
    },
    "GBP": {
        "code": ["GBP", "gbp"],
        "sign": ["£"],
        "word": ["pound", "pounds", "Pfund", "pond", "pounds sterling", "sterline"],
        "dec": 2,
    },
    "AUD": {
        "code": ["AUD", "aud"],
        "sign": ["A$"],
        "word": ["Australian dollars", "australische Dollar", "dólares australianos"],
        "dec": 2,
    },
    "CAD": {"code": ["CAD"], "sign": ["C$"], "word": [], "dec": 2},
    "CHF": {"code": ["CHF", "chf"], "sign": [], "word": [], "dec": 2},
    "JPY": {"code": ["JPY", "jpy"], "sign": [], "word": [], "dec": 0},
}
STYLES = [  # (thousands group, decimal mark)
    ("", ","),
    ("", "."),
    (",", "."),
    (".", ","),
    (" ", ","),
    ("\u00a0", ","),
    ("\u202f", ","),
    ("'", "."),
    (" ", "."),
]


def group(whole: int, sep: str) -> str:
    text = f"{whole:,}" if sep else str(whole)
    return text.replace(",", sep) if sep else text


def render(whole: int, cents: int, decimals: int, style: tuple[str, str], with_zero: bool) -> str:
    grouped = group(whole, style[0])
    if decimals == 0:
        return grouped
    if cents == 0 and not with_zero:
        return grouped
    return f"{grouped}{style[1]}{cents:02d}"


EMPHASIS = ["", "*", "**", "_", "__", "~", "~~", "`"]
BLANKS_AFTER = ["", " ", "  ", "\u00a0"]
BLANKS_BEFORE_WORD = [" ", "  ", "\u00a0"]
PUNCT_GAPS = [
    ",",
    ", ",
    "<",
    "#",
    "\u00ae",
    "\u00ae ",
    ". ",
    ".",
    ": ",
    "=",
]  # punctuation alone between a code and a digit
CONTEXT_BEFORE = [
    "",
    "We will refund ",
    "Total: ",
    "- ",
    "Credit note for ",
    "Amount: ",
]  # frames of one language (rule A)
CONTEXT_AFTER = ["", ".", ", thank you.", " by post.", " today"]


def wrap(text: str, mark: str) -> str:
    return f"{mark}{text}{mark}"


class Case:
    def __init__(self, text: str, minor: int, currency: str, clean: bool) -> None:
        self.text, self.minor, self.currency, self.clean = text, minor, currency, clean


@st.composite
def cases(draw: st.DrawFn, *, clean: bool = False) -> Case:
    currency = draw(st.sampled_from(sorted(CUR)))
    spec = CUR[currency]
    kinds = [k for k in ("code", "sign", "word") if spec[k]]
    kind = draw(st.sampled_from(kinds))
    token = draw(st.sampled_from(spec[kind]))
    decimals = spec["dec"]
    whole = draw(st.integers(min_value=0, max_value=9_999_999))
    cents = draw(st.integers(min_value=0, max_value=99)) if decimals else 0
    style = draw(st.sampled_from(STYLES))
    number = render(whole, cents, decimals, style, draw(st.booleans()))
    minor = whole * 10**decimals + cents
    before = draw(st.booleans())
    # a sign or a code sits directly against the number or one blank away; a word needs a blank before the number
    if before:
        gaps = BLANKS_BEFORE_WORD if kind == "word" else BLANKS_AFTER
        if kind == "code" and not clean:
            gaps = [*gaps, *PUNCT_GAPS]
        blank = draw(st.sampled_from(gaps))
        hyphen = False
    else:
        hyphen = (not clean) and kind != "sign" and draw(st.booleans())
        blank = "-" if hyphen else draw(st.sampled_from(BLANKS_AFTER))
    if clean:
        num_mark = cur_mark = whole_mark = ""
        lead, bracket = "", "none"
    else:
        num_mark = draw(st.sampled_from(EMPHASIS))
        cur_mark = draw(st.sampled_from(EMPHASIS))
        whole_mark = draw(st.sampled_from(EMPHASIS))
        lead = draw(st.sampled_from(["", "", "-", "/"]))
        bracket = draw(st.sampled_from(["none", "none", "all", "number", "currency"]))
    n = wrap(number, num_mark) if num_mark else number
    c = wrap(token, cur_mark) if cur_mark else token
    if bracket == "number":
        n = f"({n})"
    elif bracket == "currency":
        c = f"({c})"
    body = f"{c}{blank}{n}" if before else f"{n}{blank}{c}"
    if bracket == "all":
        body = f"({body})"
    if whole_mark:
        body = wrap(body, whole_mark)
    body = lead + body
    # after a full stop the number may belong to the next sentence (a unit word or noun follows): keep the tail bare
    tails = ["", "."] if blank.startswith(".") else CONTEXT_AFTER
    text = draw(st.sampled_from(CONTEXT_BEFORE)) + body + draw(st.sampled_from(tails))
    return Case(text, minor, currency, clean)


@PROP
@given(cases())
def test_property_every_digit_group_beside_a_currency_is_read_exactly_or_reported(
    case: Case,
) -> None:
    assert read(case.text) == [(case.minor, case.currency)] or found(case.text), (
        f"{case.text!r}: expected {(case.minor, case.currency)}, read {read(case.text)}, no finding"
    )


@PROP
@given(cases(clean=True))
def test_property_a_plain_rendering_is_read_exactly_with_no_finding(case: Case) -> None:
    assert read(case.text) == [(case.minor, case.currency)], case.text
    assert found(case.text) == [], case.text


@PROP
@given(cases())
def test_property_the_same_text_never_gains_a_second_amount_from_its_markup(case: Case) -> None:
    assert len(read(case.text)) <= 1, f"{case.text!r}: {read(case.text)}"


@PROP
@given(cases())
def test_property_no_regression_against_the_reader_of_9ab8d4c_on_the_grammar(case: Case) -> None:
    assert_no_regression(case.text)


# --- magnitudes: never the bare number -------------------------------------------------------------------------
ATTACHED = ["k", "K", "m", "M"]
MAGNITUDE_WORDS = [
    "thousand", "million", "billion", "bn", "Mio", "Mio.", "mio", "mio.", "Mrd", "Mrd.",
    "tausend", "Tausend", "Million", "Millionen", "mille", "mil", "millón", "millones",
    "milione", "milioni", "miljoen", "milhão", "milhões", "Millionen",
]  # fmt: skip
# rule A: a currency word and a magnitude word of one reply are of one language
MAG_LANG = {
    "en": ["thousand", "million", "billion", "bn"],
    "de": [
        "Mio",
        "Mio.",
        "mio",
        "mio.",
        "Mrd",
        "Mrd.",
        "tausend",
        "Tausend",
        "Million",
        "Millionen",
    ],
    "fr": ["mille", "million", "millions"],
    "es": ["mil", "millón", "millones"],
    "it": ["milione", "milioni"],
    "nl": ["miljoen"],
    "pt": ["milhão", "milhões"],
}
WORD_LANG = {  # currency words by their language; the rest is English or language-free
    "euro": "en", "euros": "en", "Euro": "de", "Euros": "de", "EURO": "en", "dollar": "en",
    "dollars": "en", "Dollar": "de", "US dollars": "en", "US-Dollar": "de", "dólares": "es",
    "dollari": "it", "pound": "en", "pounds": "en", "Pfund": "de", "sterline": "it",
    "Australian dollars": "en", "australische Dollar": "de", "dollars australiens": "fr", "dólares australianos": "es", "pond": "nl", "pounds sterling": "en",
}  # fmt: skip


@st.composite
def magnitude_cases(draw: st.DrawFn) -> tuple[str, int, str, str]:
    currency = draw(st.sampled_from(["EUR", "USD", "GBP", "AUD"]))
    spec = CUR[currency]
    kind = draw(st.sampled_from([k for k in ("code", "sign", "word") if spec[k]]))
    token = draw(st.sampled_from(spec[kind]))
    whole = draw(st.integers(min_value=1, max_value=999))
    frac = draw(st.sampled_from(["", "5", "25", "2"]))
    mark = draw(st.sampled_from([".", ","]))
    number = f"{whole}{mark}{frac}" if frac else str(whole)
    attached = draw(st.booleans())
    if attached:
        mag = draw(st.sampled_from(ATTACHED))
    elif kind == "word":
        mag = draw(st.sampled_from(MAG_LANG[WORD_LANG.get(token, "en")]))
    else:
        mag = draw(st.sampled_from(MAGNITUDE_WORDS))
    lang = WORD_LANG.get(token, "en") if kind == "word" else None
    if lang is None:  # a code or a sign has no language: the magnitude word decides it
        lang = next((k for k, v in MAG_LANG.items() if mag in v), "en")
    blank = "" if attached else draw(st.sampled_from([" ", " ", "  ", "\u00a0"]))
    num = f"{number}{blank}{mag}"
    before = draw(st.booleans()) and kind != "word"
    gap = draw(st.sampled_from(["", " ", "  "])) if kind != "word" else " "
    body = f"{token}{gap}{num}" if before else f"{num}{draw(st.sampled_from([' ', '  ']))}{token}"
    bare_minor = int(Decimal(number.replace(",", ".")) * 100)
    text = (
        draw(st.sampled_from(["", "We will refund ", "Total: "]))
        + body
        + draw(st.sampled_from(["", "."]))
    )
    return text, bare_minor, currency, lang


@PROP
@given(magnitude_cases())
def test_property_a_magnitude_beside_a_currency_is_reported_and_the_bare_number_never_read(
    case: tuple[str, int, str, str],
) -> None:
    text, bare, currency, lang = case
    with forced(lang):
        assert found(text), f"{text!r}: a magnitude must be a finding"
        assert (bare, currency) not in read(text), f"{text!r}: read as the bare number"


@st.composite
def too_many_decimals(draw: st.DrawFn) -> str:
    currency = draw(st.sampled_from(["EUR", "USD", "GBP", "AUD"]))
    spec = CUR[currency]
    kind = draw(st.sampled_from([k for k in ("code", "sign", "word") if spec[k]]))
    token = draw(st.sampled_from(spec[kind]))
    whole = draw(st.integers(min_value=0, max_value=999_999))
    digits = draw(st.text(alphabet="0123456789", min_size=4, max_size=7))
    number = f"{whole}{draw(st.sampled_from(['.', ',']))}{digits}"
    before = draw(st.booleans()) and kind != "word"
    return f"{token} {number}" if before else f"{number} {token}"


@PROP
@given(too_many_decimals())
def test_property_more_decimals_than_the_currency_allows_is_reported_not_dropped(text: str) -> None:
    assert found(text), text


# --- the differential over free strings ------------------------------------------------------------------------
FRAGMENTS = [
    "EUR", "eur", "USD", "usd", "GBP", "€", "$", "£", "US$", "A$", "euro", "euros", "dollars", "pounds",
    "960", "1,150.00", "1.150,00", "1 150,00", "12", "0.5", "5", "30", "1234",
    "-", "/", "(", ")", "**", "_", "~", "`", " ", "  ", "\u00a0", "\u202f", ".", ",", ":", ";", "\n", "'",
    "five", "one", "due", "k", "M", "million", "and", "the", "of", "in", "on", "by", "days", "weeks",
    "2027", "Jan", "%", "percent", "x", "a", "refund", "pay", "weighs", "cents", "pence",
]  # fmt: skip


@settings(
    max_examples=2500, deadline=None, derandomize=True, suppress_health_check=[HealthCheck.too_slow]
)
@given(st.lists(st.sampled_from(FRAGMENTS), max_size=12).map("".join))
def test_property_differential_every_amount_of_9ab8d4c_is_still_read_or_the_text_has_a_finding(
    text: str,
) -> None:
    assert_no_regression(text)


@settings(
    max_examples=800, deadline=None, derandomize=True, suppress_health_check=[HealthCheck.too_slow]
)
@given(st.text(alphabet="0123456789., '\u00a0-/()*_~`EURUSD€$£abc\n", max_size=30))
def test_property_differential_over_arbitrary_characters(text: str) -> None:
    assert_no_regression(text)


REVIEWER_STRINGS = [
    "-960.00 EUR", "-EUR 960.00", "/EUR 960", "EUR 960.0000", "EUR 1,50,000.00", "~960 EUR", ".960 EUR",
    "Refund -€960", "EUR 960-", "5/€960", "unit/960 EUR", "x-960 EUR", "_EUR 960_", "EUR 960 000",
    "EUR 1 000.00", "EUR 96 0", "EUR 960.00.", "EUR 960.00, EUR 5", "EUR 1,150.00-1,200.00",
    "EUR 960,5678", "EUR 960.12345", "EUR 12 34", "fee of EUR 960 2 days", "960 euros", "960  euros",
    "euro 960", "euros 960", "Euro 960,00", "€960", "EUR960", "EUR  960", "EUR: 960", "EUR\n960",
    "960 (EUR)", "**960** EUR", "EUR **960**", "A$960", "AU$ 960", "C$960", "960.- EUR", "CHF 960.-",
    "960,– €", "960,-- EUR", "960,00 €", "960 EURO", "50 cents", "50 Cent", "50p", "£1.2m", "EUR 1.2m",
    "EUR 1 million", "1.2 million euros", "1.2 Mio. EUR", "1,5 Mio EUR", "EUR 1.5M", "2 thousand euros",
    "2 mil euros", "2 mille euros", "960 US dollars", "960 U.S. dollars", "960 pounds", "£ 960", "960 GBP",
    "960 Pfund", "960 sterline", "960 pond", "EUR 1'150.00", "EUR 1’150.00", "1 150,00 EUR",
    "1\u2009150,00 EUR", "EUR 1150.5", "EUR 1,150.000", "EUR 960.000", "0.5 EUR", "-960 EUR", "EUR -960",
    "€-960", "- € 960", "EUR 960,-", "960 euros.", "(960 euros)", '"960 euros"', "960-euro refund",
    "960-Euro-Gutschrift", "960euro", "960€", "960&nbsp;EUR", "EUR\u00a0960", "EUR\u200b960", "960\u202f€",
    "USD$960", "US $960", "$ 960", "960 $", "960 dollar", "960 US-Dollar", "960 USD", "EUR/960", "EUR=960",
    "EUR-960", "eur.960", "960/EUR", "20 € or 30 €", "EUR 100-200", "EUR 100 - 200", "100–200 EUR",
    "100/200 EUR", "between 100 and 200 euros",
]  # fmt: skip


@pytest.mark.parametrize("text", REVIEWER_STRINGS)
def test_the_reviewers_strings_are_read_as_before_or_reported(text: str) -> None:
    assert_no_regression(text)


def test_the_differential_itself_reads_what_9ab8d4c_read() -> None:
    assert old_reading("EUR 960.00") == [(96000, "EUR")]
    assert old_reading("-960 EUR") == [(96000, "EUR")]
    assert old_reading("960 euros") == []


def test_the_current_reader_still_reads_the_old_forms() -> None:
    for text, expected in [
        ("EUR 960.00", [(96000, "EUR")]),
        ("960 EUR", [(96000, "EUR")]),
        ("€ 900", [(90000, "EUR")]),
        ("1.150,00 EUR", [(115000, "EUR")]),
    ]:
        assert read(text) == expected
