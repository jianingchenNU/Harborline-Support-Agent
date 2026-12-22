"""Written dates and sentences (M6 gate round 3: moved from `guards.output` so that the
evidence rule of `common.number_evidence` can read dates; `guards.output` re-exports every
public name).

- `extract_dates`: ISO, numeric and written dates in en/de/fr/es/it/nl/pt; a date without a year
  has year None.
- `unreadable_dates`: a number or number word beside a month name that is no complete date.
- `split_sentences`: the sentences of a text.
"""

from __future__ import annotations

import re
from bisect import bisect_right, insort
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from functools import lru_cache

from common.money_text import MULTIPLIERS, is_currency_word
from common.number_words import is_ordinal_word
from common.written import (
    JOINERS,
    UNIT_WORDS,
    Seq,
    Token,
    is_commitment_sentence,
    is_number_word,
    normalise,
    tokens,
)


@dataclass(frozen=True)
class DateRef:
    year: int | None
    month: int
    day: int


# --- dates ------------------------------------------------------------------------------------
MONTH_NAMES: dict[int, tuple[str, ...]] = {
    1: ("january", "januar", "janvier", "enero", "gennaio", "januari", "janeiro", "jänner",
        "jaenner"),
    2: ("february", "februar", "février", "fevrier", "febrero", "febbraio", "februari",
        "fevereiro"),
    3: ("march", "märz", "maerz", "mars", "marzo", "maart", "março", "marco"),
    4: ("april", "avril", "abril", "aprile"),
    5: ("may", "mai", "mayo", "maggio", "mei", "maio"),
    6: ("june", "juni", "juin", "junio", "giugno", "junho"),
    7: ("july", "juli", "juillet", "julio", "luglio", "julho"),
    8: ("august", "août", "aout", "agosto", "augustus"),
    9: ("september", "septembre", "septiembre", "settembre", "setembro"),
    10: ("october", "oktober", "octobre", "octubre", "ottobre", "outubro"),
    11: ("november", "novembre", "noviembre", "novembro"),
    12: ("december", "dezember", "décembre", "decembre", "diciembre", "dicembre", "dezembro"),
}  # fmt: skip
# M6 gate round 1, finding 1: abbreviated months (a dot optional) in en/de/fr/es/it/nl/pt
MONTH_ABBREVIATIONS: dict[int, tuple[str, ...]] = {
    1: ("jan", "janv", "ene", "gen"),
    2: ("feb", "févr", "fevr", "fév", "fev"),
    3: ("mar", "mär", "mrz", "mrt"),
    4: ("apr", "avr", "abr"),
    5: ("mag",),
    6: ("jun", "giu"),
    7: ("jul", "juil", "lug"),
    8: ("aug", "ago"),
    9: ("sep", "sept", "set", "sett"),
    10: ("oct", "okt", "ott", "out"),
    11: ("nov",),
    12: ("dec", "dez", "déc", "dic"),
}  # fmt: skip
# an abbreviation that is also an ordinary word ("12 out of 15 cartons", "Order 5 may be
# delayed") counts only with a year, a trailing dot, or a date preposition before the number
# (lead ruling (c) on G2); "May" with a capital and "mai" are months
AMBIGUOUS_ABBREVIATIONS = frozenset({"out", "set", "ago", "may"})
DATE_PREPOSITIONS = frozenset(
    {
        "on", "by", "until", "till", "before", "after", "from", "am", "bis", "zum", "vom", "ab",
        "le", "au", "du", "avant", "après", "el", "hasta", "antes", "il", "entro", "dal",
        "prima", "op", "tot", "voor", "na", "em", "até", "dia",
    }
)  # fmt: skip
_MONTH_OF = {name: month for month, names in MONTH_NAMES.items() for name in names}
_ABBR_OF = {
    name: month
    for month, names in MONTH_ABBREVIATIONS.items()
    for name in names
    if name not in _MONTH_OF
}
_MONTH = "|".join(sorted((re.escape(n) for n in (*_MONTH_OF, *_ABBR_OF)), key=len, reverse=True))
_PREP = "|".join(sorted(map(re.escape, DATE_PREPOSITIONS), key=len, reverse=True))
_ISO = re.compile(
    r"(?<![\d./-])(?P<y>\d{4})(?P<sep>[-/.])(?P<m>\d{1,2})(?P=sep)(?P<d>\d{1,2})(?![\d])"
    r"(?![-/.]\d)"
)
# day first with "/", "." or "-" (the same one twice, blanks allowed around it), a four- or
# two-digit year; month first only when the second number is above 12 ("1/25/2027")
_NUMERIC = re.compile(
    r"(?<![\w./-])(?P<d>\d{1,2}) ?(?P<sep>[./-]) ?(?P<m>\d{1,2}) ?(?P=sep) ?(?P<y>\d{4}|\d{2})"
    r"(?!\d)(?![./-]\d)"
)
# a day and month without a year after a date preposition ("am 12.01.", "le 12/01")
_DAY_MONTH_NUMERIC = re.compile(
    rf"(?<![^\W\d_])(?:{_PREP}) (?:the )?(?P<d>\d{{1,2}})(?P<sep>[./])(?P<m>\d{{1,2}})"
    r"(?P<end>\.)?(?!\d)(?![./]\d)",
    re.IGNORECASE,
)
_DAY_SUFFIX = r"(?:\.?(?:st|nd|rd|th|er|o|a|°)|\.| er)?"
_YEAR_AFTER = r"(?:(?: ?[-/] ?|,? (?:de |del )?)(?P<y>\d{4}|'\d{2})(?!\d))?"
_DAY_MONTH = re.compile(
    rf"(?<![\w.])(?P<d>\d{{1,2}}){_DAY_SUFFIX} ?(?:[-/] ?)?(?:(?:de|of|the|del) )?"
    rf"(?P<mon>{_MONTH})(?P<dot>\.)?(?![^\W\d_]){_YEAR_AFTER}",
    re.IGNORECASE,
)
_MONTH_DAY = re.compile(
    rf"(?<![^\W\d_])(?P<mon>{_MONTH})(?P<dot>\.)?(?: the)? ?(?P<d>\d{{1,2}})"
    r"(?:st|nd|rd|th)?(?![\d])(?![:.h]\d)(?:,? (?P<y>\d{4}|'\d{2})(?!\d))?",
    re.IGNORECASE,
)
_NEXT_WORD = re.compile(r"\s?([^\W\d_]+|%|[€$£¥])")
_PREP_BEFORE = re.compile(rf"(?<![^\W\d_])(?:{_PREP}) (?:the )?[-/(]?$", re.IGNORECASE)


def _month_of(name: str) -> int:
    lower = name.lower()
    return _MONTH_OF[lower] if lower in _MONTH_OF else _ABBR_OF[lower]


def _is_month_word(word: str) -> bool:
    lower = word.lower()
    return lower in _MONTH_OF or lower in _ABBR_OF


def _ambiguous(name: str) -> bool:
    lower = name.lower()
    return lower in AMBIGUOUS_ABBREVIATIONS and (lower != "may" or name == "may")


def _valid(year: int | None, month: int, day: int) -> bool:
    try:
        date(year if year is not None else 2000, month, day)  # 2000: 29 February is a day
    except ValueError:
        return False
    return True


def _year(raw: str) -> int:
    digits = raw.lstrip("'")
    return int(digits) if len(digits) == 4 else 2000 + int(digits)


def _read_dates(norm: str) -> list[tuple[int, int, DateRef]]:
    """(start, end, date) of every date of a normalised text, in order, no overlaps."""
    found: list[tuple[int, int, DateRef]] = []
    taken: list[tuple[int, int]] = []  # sorted, no overlaps: one bisect per candidate

    def add(start: int, end: int, year: int | None, month: int, day: int) -> None:
        k = bisect_right(taken, (start, end))
        if (k > 0 and taken[k - 1][1] > start) or (k < len(taken) and taken[k][0] < end):
            return
        if not _valid(year, month, day):
            return
        insort(taken, (start, end))
        found.append((start, end, DateRef(year=year, month=month, day=day)))

    for m in _ISO.finditer(norm):
        add(m.start(), m.end(), int(m["y"]), int(m["m"]), int(m["d"]))
    for m in _NUMERIC.finditer(norm):
        day, month = int(m["d"]), int(m["m"])
        if month > 12 and day <= 12:
            day, month = month, day  # "1/25/2027": month first
        add(m.start(), m.end(), _year(m["y"]), month, day)
    for m in _DAY_MONTH_NUMERIC.finditer(norm):
        after = _NEXT_WORD.match(norm, m.end())
        if after is not None and (
            after.group(1) == "%"
            or is_currency_word(after.group(1))
            or after.group(1).lower() in UNIT_WORDS
            or after.group(1).lower() in MULTIPLIERS
        ):
            continue  # "reduced by 1.1 %", "by 24.12 EUR", "from 24.12 kg": no date
        add(m.start("d"), m.end(), None, int(m["m"]), int(m["d"]))
    for pattern in (_DAY_MONTH, _MONTH_DAY):
        for m in pattern.finditer(norm):
            if _ambiguous(m["mon"]) and not (
                m["y"] or m["dot"] or _PREP_BEFORE.search(norm[max(0, m.start() - 24) : m.start()])
            ):
                continue  # "12 out of 15 cartons", "Order 5 may be delayed"
            year = _year(m["y"]) if m["y"] else None
            add(m.start(), m.end(), year, _month_of(m["mon"]), int(m["d"]))
    return sorted(found, key=lambda item: item[0])


def read_dates(norm: str) -> list[tuple[int, int, DateRef]]:
    """(start, end, date) of every date read in an already normalised text, in order."""
    return _read_dates(norm)


def read_date_spans(norm: str) -> list[tuple[int, int]]:
    """(start, end) of every date read in an already normalised text, in order."""
    return [(s, e) for s, e, _ in _read_dates(norm)]


def is_month_word(word: str) -> bool:
    """A month name or abbreviation that is no ordinary word here ("may", "out", "set" are)."""
    return _is_month_word(word) and not _ambiguous(word)


def extract_dates(text: str) -> list[DateRef]:
    """Every date of `text` in order; a written date without a year has year None."""
    return [ref for _, _, ref in _read_dates(normalise(text))]


UNREADABLE_DATE = "unreadable_date"
_SUFFIX_WORDS = frozenset({"st", "nd", "rd", "th", "er", "o", "a"})
_DATE_GLUE_WORDS = frozenset({"of", "de", "del", "the", "do", "da"})
_DATE_RANGE_MARKS = frozenset("-\u2013\u2014/&")
_DATE_RANGE_WORDS = frozenset(
    {"to", "and", "or", "till", "through", "bis", "und", "y", "e", "et", "à", "au", "al", "a",
     "en", "tot", "até", "-"}
)  # fmt: skip
# a time of day: "14:00", "9.30 h", "14h00", "2 pm", "14 Uhr" (accounted, never a day or year)
TIME_OF_DAY = re.compile(
    r"(?<![\d.:])(?:[01]?\d|2[0-3])(?::[0-5]\d|h[0-5]\d)(?![\d:])"
    r"|(?<![\d.:])(?:1[0-2]|0?\d)(?:[:.][0-5]\d)? ?(?:a\.m\.|p\.m\.|am|pm|uhr)(?![^\W\d_])",
    re.IGNORECASE,
)
# "05.2027", "Q1 2027", "H2 2027": a month or quarter with a year and no day (M6 gate round 3)
_PARTIAL_DATE = re.compile(
    r"(?<![\w.])(?:0?[1-9]|1[0-2])[./-](?:19|20)\d\d(?![\w.]?\d)"
    r"|(?<![^\W\d_])[QqHh][1-4] ?(?:19|20)\d\d(?!\d)"
)
_PREP_WORD = re.compile(
    rf"(?<![^\W\d_])(?:{_PREP}|in|within|end|ende|fin|fine|eind)(?![^\W\d_])", re.I
)


def _is_number_or_ordinal(word: str) -> bool:
    return is_number_word(word) or is_ordinal_word(word)


# number words that are articles too: beside a month only through "de"/"of" ("uno de enero")
_ARTICLES = frozenset(
    {"one", "once", "a", "an", "un", "une", "una", "uno", "ein", "eine", "einen", "een", "um",
     "uma"}
)  # fmt: skip


@lru_cache(maxsize=512)
def _date_reading(text: str) -> tuple[tuple[DateRef, ...], tuple[str, ...]]:
    norm = normalise(text)
    read = _read_dates(norm)
    spans = [(s, e) for s, e, _ in read]
    toks = tokens(norm)
    seq = Seq(toks)
    bad: list[tuple[int, str]] = []
    seen: set[int] = set()
    from common.money_text import read_text  # amounts and percentages are no day or year

    times = sorted(
        [m.span() for m in TIME_OF_DAY.finditer(norm)] + list(read_text(text).read_spans)
    )
    time_starts = [s for s, _ in times]

    starts = [s for s, _ in spans]  # sorted, no overlaps

    def inside(t: Token) -> bool:
        k = bisect_right(starts, t.start) - 1
        return k >= 0 and t.end <= spans[k][1]

    def in_time(t: Token) -> bool:
        k = bisect_right(time_starts, t.start) - 1
        return k >= 0 and t.end <= times[k][1]

    def step_from(i: int, step: int) -> int | None:
        """The next word or number from `i` in direction `step`: blanks, any run of
        punctuation, brackets, dashes, table bars and ONE line break skipped (the gap between
        a month name and its digit, M6 gate round 3)."""
        j, crossed, hops = i + step, 0, 0
        while 0 <= j < len(toks) and hops < 8:
            t = toks[j]
            if t.kind == "sp" or (t.kind == "p" and t.text != "."):
                j += step
                hops += t.kind == "p"
                continue
            if t.kind == "p":  # a full stop: "12. Januar", "Jan. 12"; it ends no gap twice
                j += step
                hops += 1
                continue
            if t.kind == "nl":
                if crossed:
                    return None
                crossed += 1
                j += step
                continue
            return j
        return None

    def neighbour(i: int, step: int) -> int | None:
        j = step_from(i, step)
        hops = 0
        while j is not None and hops < 3:
            t = toks[j]
            if not (t.kind == "word" and t.text.lower() in _DATE_GLUE_WORDS | _SUFFIX_WORDS):
                return j
            j = step_from(j, step)
            hops += 1
        return j

    def word_run(j: int, step: int) -> tuple[int, int, bool]:
        """(first, last, glued) of the run of number or ordinal words that ends at `j` (hyphen
        parts and joiners included: "trente et un", "twenty-first", "décimo segundo")."""
        first = last = j
        k = j
        while True:
            q = seq.next(k, brackets=False) if step > 0 else seq.prev(k, brackets=False)
            if q is None:
                break
            t = toks[q]
            if t.kind == "p" and t.text == "-":
                q2 = seq.next(q, brackets=False) if step > 0 else seq.prev(q, brackets=False)
                if (
                    q2 is not None
                    and toks[q2].kind == "word"
                    and (_is_number_or_ordinal(toks[q2].text) or toks[q2].text.lower() in JOINERS)
                ):
                    k = q2
                    continue
                break
            if t.kind == "word" and (_is_number_or_ordinal(t.text) or t.text.lower() in JOINERS):
                k = q
                continue
            break
        if step > 0:
            last = k
        else:
            first = k
        return first, last, False

    for i, t in enumerate(toks):
        if t.kind != "word" or not _is_month_word(t.text):
            continue
        if not inside(t) and _ambiguous(t.text):
            continue  # an ordinary word here ("12 out of 15 cartons")
        for step in (-1, 1):
            direct = seq.prev(i) if step < 0 else seq.next(i)
            j = neighbour(i, step)
            if j is None or j in seen:
                continue
            other = toks[j]
            if other.kind == "num":
                if inside(other) or in_time(other):
                    continue
                seen.add(j)
                a, b = (other, t) if step < 0 else (t, other)
                bad.append((a.start, norm[a.start : b.end]))
                continue
            if other.kind != "word" or inside(t):
                continue  # a month of a read date: a word beside it is no day ("due 15 Jan")
            first, last = (j, j)
            run_first, run_last, _ = word_run(j, step)
            first, last = (run_first, j) if step < 0 else (j, run_last)
            words = [toks[k].text.lower() for k in range(first, last + 1) if toks[k].kind == "word"]
            numbers = [w for w in words if w not in JOINERS]
            if not numbers or not all(_is_number_or_ordinal(w) or w in JOINERS for w in words):
                continue
            through_glue = direct is not None and direct != j
            if all(w in _ARTICLES for w in numbers) and not through_glue:
                continue  # "one January day", "a January shipment"
            seen.add(j)
            a, b = (toks[first], t) if step < 0 else (t, toks[last])
            bad.append((a.start, norm[a.start : b.end]))
    # a year split from a read date without one: "12 January (2028)", "January 12 (2028)"
    end_index = {tok.end: idx for idx, tok in enumerate(toks)}
    for _s, e, ref in read:
        k = end_index.get(e)
        if k is None or ref.year is not None:
            continue
        j = step_from(k, 1)
        if (
            j is not None
            and j not in seen
            and toks[j].kind == "num"
            and not inside(toks[j])
            and re.fullmatch(r"(?:19|20)\d\d", toks[j].text)
            and not in_time(toks[j])
        ):
            seen.add(j)
            bad.append((toks[k].start, norm[toks[k].start : toks[j].end]))
    # a range or list of days before a read date: "12-14 January", "12 y 13 de enero"
    index_of = {tok.start: idx for idx, tok in enumerate(toks)}
    for s, _e, _ref in read:
        k = index_of.get(s)
        if k is None or toks[k].kind != "num":
            continue
        j = seq.prev(k, brackets=False)
        if j is None:
            continue
        t = toks[j]
        if (t.kind == "p" and t.text in _DATE_RANGE_MARKS) or (
            t.kind == "word" and t.text.lower() in _DATE_RANGE_WORDS
        ):
            q = seq.prev(j, brackets=False)
            if (
                q is not None
                and toks[q].kind == "num"
                and not inside(toks[q])
                and not in_time(toks[q])
                and q not in seen
            ):
                seen.add(q)
                bad.append((toks[q].start, norm[toks[q].start : toks[k].end]))
    # ... or after it: "January 12-14", "12 Jan - 14 Jan"
    for _s, e, _ref in read:
        k = end_index.get(e)
        if k is None:
            continue
        j = seq.next(k, brackets=False)
        if j is None:
            continue
        t = toks[j]
        if (t.kind == "p" and t.text in _DATE_RANGE_MARKS) or (
            t.kind == "word" and t.text.lower() in _DATE_RANGE_WORDS
        ):
            q = seq.next(j, brackets=False)
            if (
                q is not None
                and toks[q].kind == "num"
                and not inside(toks[q])
                and not in_time(toks[q])
                and q not in seen
            ):
                seen.add(q)
                bad.append((toks[k].start, norm[toks[k].start : toks[q].end]))
    # a month or quarter with a year and no day, in a sentence with a date preposition or a
    # commitment term: "We deliver by 05.2027", "We will refund you in Q1 2027"
    for start, end in sentence_spans(norm):
        sentence = norm[start:end]
        partial = list(_PARTIAL_DATE.finditer(sentence))
        if partial and (_PREP_WORD.search(sentence) or is_commitment_sentence(sentence)):
            for m in partial:
                if not any(s <= start + m.start() < e for s, e in spans):
                    bad.append((start + m.start(), m.group(0)))
    return tuple(ref for _, _, ref in read), tuple(f for _, f in sorted(bad))


def unreadable_dates(text: str) -> list[str]:
    """The fragments of `text` where a number or a number word stands beside a month name but
    no complete date could be read ("January 2027", "12 Jan 27", "twelfth of January", a range
    of days): each is a finding of its own (`unreadable_date`), never a date."""
    return list(_date_reading(text)[1])


# a full stop after one of these does not end a sentence
_ABBREVIATIONS = (
    "e.g.", "i.e.", "incl.", "excl.", "approx.", "vs.", "cf.", "no.", "nr.", "z.b.", "z. b.",
    "d.h.", "inkl.", "exkl.", "zzgl.", "ca.", "bzw.", "p.ex.", "p. ex.", "ex.", "ecc.", "ref.",
)  # fmt: skip
_MARK = re.compile(r"[.!?;]+|\n")
_ORDINAL_DATE = re.compile(rf"(?<![\w.])\d{{1,2}}\.\s+(?:{_MONTH})(?!\w)", re.IGNORECASE)


def _ends_sentence(
    text: str, match: re.Match[str], ordinal_dates: Sequence[tuple[int, int]] | None = None
) -> bool:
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
    if ordinal_dates is None:
        ordinal_dates = [(m.start(), m.end()) for m in _ORDINAL_DATE.finditer(text)]
    return not any(s < match.start() < e for s, e in ordinal_dates)


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """(start, end) of every sentence of `text` (see `split_sentences`), in order."""
    spans: list[tuple[int, int]] = []
    start = 0
    ordinal_dates = [(m.start(), m.end()) for m in _ORDINAL_DATE.finditer(text)]
    cursor = 0
    for match in _MARK.finditer(text):
        while cursor < len(ordinal_dates) and ordinal_dates[cursor][1] <= match.start():
            cursor += 1  # both are in order: only the spans that can still hold this mark
        if _ends_sentence(text, match, ordinal_dates[cursor : cursor + 2]):
            spans.append((start, match.end()))
            start = match.end()
    spans.append((start, len(text)))
    return [(a, b) for a, b in spans if text[a:b].strip(" \t\n.!?;")]


def split_sentences(text: str) -> list[str]:
    """The sentences of `text`: split at ".", "!", "?", ";" and a newline, never inside a
    decimal number or after an abbreviation ("e.g.", "incl.") or a German ordinal day."""
    return [text[a:b] for a, b in sentence_spans(text)]
