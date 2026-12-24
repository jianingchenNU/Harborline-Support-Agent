"""Dates written with digits, and the sentences of a text (M8.0, owner decision 2026-12-23).

Read are "2027-01-15", "15.01.2027", "15/01/2027" and "15-01-2027" (day first; month first only
when the second number is above 12), also with a two-digit year. A date with a month name, a day
without a year and a relative day are the model check's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from common.written import normalise


@dataclass(frozen=True)
class DateRef:
    year: int | None  # None only in evidence stored before M8.0
    month: int
    day: int


_DATE = re.compile(
    r"(?<![\d./-])(?:(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})"
    r"|(?P<a>\d{1,2})(?P<sep>[./-])(?P<b>\d{1,2})(?P=sep)(?P<yy>\d{4}|\d{2}))(?!\d)(?![./-]\d)"
)


def _ref(year: int, month: int, day: int) -> DateRef | None:
    try:
        date(year, month, day)
    except ValueError:
        return None
    return DateRef(year, month, day)


def extract_dates(text: str) -> list[DateRef]:
    """The dates of `text` in digits, in order; numbers that are no day of the calendar are left
    out."""
    found: list[DateRef | None] = []
    for m in _DATE.finditer(normalise(text)):
        if m["y"]:
            found.append(_ref(int(m["y"]), int(m["m"]), int(m["d"])))
        else:
            year = int(m["yy"]) + (0 if len(m["yy"]) == 4 else 2000)
            first, second = int(m["a"]), int(m["b"])
            month, day = (first, second) if second > 12 else (second, first)
            found.append(_ref(year, month, day))
    return [ref for ref in found if ref is not None]


# --- sentences ----------------------------------------------------------------------------------
# a full stop after one of these does not end a sentence
_ABBREVIATIONS = (
    "e.g.", "i.e.", "incl.", "excl.", "approx.", "vs.", "cf.", "no.", "nr.", "z.b.", "z. b.",
    "d.h.", "inkl.", "exkl.", "zzgl.", "ca.", "bzw.", "p.ex.", "p. ex.", "ex.", "ecc.", "ref.",
)  # fmt: skip
_MARK = re.compile(r"[.!?;]+|\n")
# "am 3. Januar": the full stop of a German day does not end a sentence
_ORDINAL_DAY = re.compile(
    r"\d{1,2}\.\s?(?:jan|feb|m\u00e4r|apr|mai|jun|jul|aug|sep|okt|nov|dez)", re.IGNORECASE
)


def _ends_sentence(text: str, match: re.Match[str]) -> bool:
    mark, end = match.group(0), match.end()
    if mark == "\n" or "." not in mark:
        return True
    if end < len(text) and not text[end].isspace():
        return False  # "1,150.00", "2.5%", "e.g"
    rest = text[end:].lstrip(" \t")
    if rest[:1].islower() or rest[:1].isdigit():
        return False  # the sentence goes on
    head = text[max(0, end - 16) : end].lower()  # longer than every abbreviation (linear)
    if any(head.endswith(a) and not head[-len(a) - 1 : -len(a)].isalnum() for a in _ABBREVIATIONS):
        return False
    return _ORDINAL_DAY.match(text, max(0, match.start() - 2)) is None and (
        _ORDINAL_DAY.match(text, max(0, match.start() - 1)) is None
    )


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """(start, end) of every sentence of `text` (see `split_sentences`), in order."""
    spans: list[tuple[int, int]] = []
    start = 0
    for match in _MARK.finditer(text):
        if _ends_sentence(text, match):
            spans.append((start, match.end()))
            start = match.end()
    spans.append((start, len(text)))
    return [(a, b) for a, b in spans if text[a:b].strip(" \t\n.!?;")]


def split_sentences(text: str) -> list[str]:
    """The sentences of `text`: split at ".", "!", "?", ";" and a newline, never inside a
    decimal number or after an abbreviation ("e.g.", "incl.") or a German ordinal day."""
    return [text[a:b] for a, b in sentence_spans(text)]


__all__ = ["DateRef", "extract_dates", "sentence_spans", "split_sentences"]
