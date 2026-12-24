"""Amounts and percentages written with digits (M8.0, owner decision 2026-12-23).

An amount is a number in digits directly beside a currency: a code ("EUR 96.00", "96 eur"), a sign
("€96") or a currency word of the reply's language ("96 euros"). A percentage is a number in digits
before "%" or a percent word. "50-100 EUR" states both numbers. A number beside a currency that
has no single meaning ("1.15.0 EUR", "EUR 5k") is `unreadable`, never guessed; so is one beside a
sign of several currencies or of one that is not in `SIGNS` ("¥5000", "kr 500", "MX$ 50").

Everything else is the model check's: numbers in words, a number without a currency, what an
amount stands for. The numbers of a date, a time or a reference ("12.01.2027 EUR 96.00",
"SO-2026-14903") are no amounts.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache

from common.lexicon import LANGUAGES, lexicon
from common.money import MINOR_UNITS, Money, minor_units
from common.written import FRACTION, normalise

SIGNS: dict[str, str] = {
    "€": "EUR",
    "$": "USD",
    "£": "GBP",
    "US$": "USD",
    "USD$": "USD",
    "A$": "AUD",
    "AU$": "AUD",
    "C$": "CAD",
    "CA$": "CAD",
    "NZ$": "NZD",
    "HK$": "HKD",
    "R$": "BRL",
    "zł": "PLN",
}
# every other currency sign, also with letters before a dollar ("MX$"): no single currency
_OTHER_SIGNS = "".join(
    c for c in map(chr, range(0x10000)) if unicodedata.category(c) == "Sc" and c not in "$€£"
)
# codes read in any case beside a number ("960 eur"); other codes only in capitals
_CASUAL = (
    "eur",
    "usd",
    "gbp",
    "aud",
    "chf",
    "cad",
    "nzd",
    "jpy",
    "cny",
    "sek",
    "nok",
    "dkk",
    "pln",
)
_DIGITS = rf"[\d{FRACTION}]"
# at most 8 groups: without a limit a long row of numbers costs quadratic time
_NUM = rf"{_DIGITS}+(?:(?:[.,']| (?=\d{{3}}(?!\d))){_DIGITS}+){{0,8}}(?:[.,](?:--|-|\u2013)(?!\d))?"
_TIMES = r"(?: ?(?:k|m|mn|bn|mio|mrd)\b\.?)?"  # "5k", "1.2 Mio": not read
_DASH = r" ?[-\u2013\u2014] ?"
# a date or a time of day: its numbers are no amount
_DATE_OR_TIME = re.compile(
    r"(?<![\d.,])(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}([./-])\d{1,2}\1(?:\d{4}|\d{2})|\d{1,2}:\d{2})(?![\d,])"
)


@dataclass(frozen=True, slots=True)
class WrittenNumber:
    """One amount, one percentage, or (neither) a number that cannot be read."""

    text: str  # the passage as written, with its currency or percent sign
    start: int
    amount: Money | None = None
    percentage: Decimal | None = None


_WHOLE_SUFFIX = re.compile(r"[.,](?:--|-|\u2013)$")


def _parse(raw: str, decimals: int) -> Decimal | None:
    """The number of `raw` (a `num` token), or None when it cannot be read for that currency."""
    text = _WHOLE_SUFFIX.sub("", raw)
    whole_marker = text != raw
    blanks = {c for c in text if c in " '\u2019"}
    marks = [c for c in text if c in ".,"]
    places = max(decimals, 2)
    if blanks:  # "1 150,00", "1'150.00": the blank or apostrophe groups thousands
        if len(blanks) > 1 or len(marks) > 1:
            return None
        group = blanks.pop()
        mark = marks[0] if marks else ""
    elif len(set(marks)) == 2:  # both: the last one is the decimal mark, once
        mark, group = marks[-1], marks[0]
        if marks.count(mark) > 1:
            return None
    elif len(marks) == 1:
        tail = text.rsplit(marks[0], 1)[1]
        if text.startswith("0"):
            mark, group = marks[0], ""  # "0.960", "00.960": a leading zero groups nothing
        elif len(tail) == 3:
            mark, group = "", marks[0]  # "1,150", "960.000": thousands, as before
        elif len(tail) <= places:
            mark, group = marks[0], ""
        else:
            return None  # "960.0000": more decimals than the currency allows
    else:
        mark, group = "", marks[0] if marks else ""
    head, tail = text.rsplit(mark, 1) if mark else (text, "")
    if mark and not (1 <= len(tail) <= places):
        return None
    if whole_marker and mark:
        return None  # "960,50,-"
    if group:
        groups = head.split(group)
        if not (1 <= len(groups[0]) <= 3) or any(len(g) != 3 for g in groups[1:]):
            return None
        head = "".join(groups)
    if not (head.isdigit() and (not tail or tail.isdigit())):
        return None
    if len(head) > 1 and head.startswith("0"):
        return None  # "007", "00.96": a leading zero is no amount we can read
    return Decimal(f"{head}.{tail}" if mark else head)


def _percent_value(raw: str) -> Decimal | None:
    m = re.fullmatch(r"(\d+)(?:([.,])(\d+))?", raw)
    if m is None:
        return None
    whole, _sep, frac = m.groups()
    if frac is None:
        return Decimal(whole)
    if len(frac) == 3 and whole != "0":
        return None  # "1.000 %": a thousands group or three decimals
    return Decimal(f"{whole}.{frac}")


@lru_cache(maxsize=8)
def _patterns(lang: str) -> tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]]:
    lex = lexicon(lang)
    words = sorted(lex.currency_words, key=len, reverse=True)
    signs = "|".join(re.escape(s) for s in sorted(SIGNS, key=len, reverse=True))
    codes = "|".join(MINOR_UNITS)
    letter = r"[^\W\d_]"
    cur = (
        rf"(?:(?<!{letter})(?:(?:{codes})s?|(?i:{'|'.join(_CASUAL)})|(?i:{'|'.join(words)}))"
        rf"(?!{letter})|(?<!{letter})(?:(?:{signs}|[A-Za-z]{{1,3}}\$)|(?i:kr)(?!{letter}))"
        rf"|[€£{re.escape(_OTHER_SIGNS)}])"
    )
    num = rf"(?<![\w.,/#])(?<!\w-)(?P<a>{_NUM})(?:{_DASH}(?P<b>{_NUM}))?(?P<x>{_TIMES})"
    glued = rf"(?P<a>{_NUM})(?:{_DASH}(?:{cur} ?)?(?P<b>{_NUM}))?(?P<x>{_TIMES})(?!\w)(?! ?%)"
    before = re.compile(rf"(?P<cur>{cur})[ :=()\n-]{{0,3}}{glued}")
    after = re.compile(rf"{num}[ (\n]{{0,2}}(?P<cur>{cur})")
    pct_words = "|".join((*lex.percent_words, r"pct", r"p\.\s?c\."))
    percent = re.compile(rf"{num} ?(?:%|(?i:{pct_words})(?!{letter}))")
    return before, after, percent


def _currency(written: str, lang: str) -> str | None:
    """The code, or None for a sign without a single currency."""
    code = SIGNS.get(written)
    if code is not None:
        return code
    if written[:3].upper() in MINOR_UNITS and written[3:] in ("", "s"):
        return written[:3].upper()
    words = lexicon(lang).currency_words
    for word in sorted(words, key=len, reverse=True):
        if re.fullmatch(word, written, re.IGNORECASE):
            return words[word]
    return None


def _amounts(m: re.Match[str], lang: str) -> Iterator[WrittenNumber]:
    code = _currency(m["cur"], lang)
    passage = " ".join(m[0].split()).strip(" (")
    for raw in (m["a"], m["b"]):
        if raw is None:
            continue
        amount = None
        if code is not None and not m["x"].strip():
            value = _parse(raw, minor_units(code))
            try:
                amount = None if value is None else Money.from_decimal(value, code)
            except ValueError:  # more decimals than the currency has
                amount = None
        yield WrittenNumber(passage, m.start(), amount=amount)


def _pick(after: re.Match[str], norm: str, before: re.Pattern[str]) -> re.Match[str]:
    """ "4471 EUR 96.00": the currency belongs to the number that looks like an amount."""
    other = before.match(norm, after.start("cur"))
    if other is None or re.search(r"[.,]", after["a"]) or not re.search(r"[.,]\d", other["a"]):
        return after
    return other


@lru_cache(maxsize=256)
def _read(text: str, lang: str) -> tuple[WrittenNumber, ...]:
    norm = normalise(text)
    # same length, so every position stays; a letter is no part of a number
    norm = _DATE_OR_TIME.sub(lambda m: "x" * len(m[0]), norm)
    before, after, percent = _patterns(lang)
    found: list[WrittenNumber] = []
    pos = 0
    left, right = before.search(norm), after.search(norm)
    while True:
        # searched again only when passed: the time stays linear
        if left is not None and left.start() < pos:
            left = before.search(norm, pos)
        if right is not None and right.start() < pos:
            right = after.search(norm, pos)
        if left is None and right is None:
            break
        if right is None or (left is not None and left.start() <= right.start()):
            m = left
        else:
            m = _pick(right, norm, before)
        assert m is not None  # noqa: S101 - one of the two was found
        found += _amounts(m, lang)
        pos = m.end()
    for m in percent.finditer(norm):
        for raw in (m["a"], m["b"]):
            if raw is not None:
                value = None if m["x"].strip() else _percent_value(raw)
                found.append(WrittenNumber(m[0].strip(), m.start(), percentage=value))
    return tuple(sorted(found, key=lambda w: w.start))


def read_numbers(text: str, *, lang: str) -> tuple[WrittenNumber, ...]:
    """Every amount and percentage of `text` in digits, in order."""
    lexicon(lang)  # UnknownLanguage before the cache
    return _read(text, lang)


def amounts_in_text(text: str, *, lang: str) -> list[Money]:
    return [w.amount for w in read_numbers(text, lang=lang) if w.amount is not None]


def percentages_in_text(text: str, *, lang: str) -> list[Decimal]:
    return [w.percentage for w in read_numbers(text, lang=lang) if w.percentage is not None]


def unreadable_amounts(text: str, *, lang: str) -> list[str]:
    """The passages with a number that cannot be read beside a currency or percent sign."""
    return [
        w.text for w in read_numbers(text, lang=lang) if w.amount is None and w.percentage is None
    ]


__all__ = [
    "LANGUAGES",
    "SIGNS",
    "WrittenNumber",
    "amounts_in_text",
    "percentages_in_text",
    "read_numbers",
    "unreadable_amounts",
]
