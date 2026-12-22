"""Written dates and sentences (M6 gate round 3; `guards.output` re-exports every public name).

Owner ruling 2026-12-22 (rule A): every function reads with the month names, date prepositions,
day suffixes and number words of ONE language, the reply's (`lang`, required; `common.lexicon`).
A month name of another language is no month.

- `extract_dates`: ISO, numeric and written dates; a date without a year has year None.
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

from common.lexicon import Lexicon, lexicon
from common.money_text import is_currency_word
from common.number_words import is_number_word, is_ordinal_word
from common.written import (
    Seq,
    Token,
    is_commitment_sentence,
    normalise,
    tokens,
)


@dataclass(frozen=True)
class DateRef:
    year: int | None
    month: int
    day: int


# --- dates ------------------------------------------------------------------------------------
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


# two full numeric or ISO dates joined by a dash: the lookaheads above refuse each alone
def _one_date(k: int) -> str:
    return (
        rf"(?:\d{{4}}-\d{{1,2}}-\d{{1,2}}"
        rf"|\d{{1,2}} ?(?P<s{k}>[./-]) ?\d{{1,2}} ?(?P=s{k}) ?(?:\d{{4}}|\d{{2}}))"
    )


_DATE_PAIR = re.compile(
    rf"(?<![\w./-])(?P<a>{_one_date(1)}) ?[-\u2013\u2014] ?(?P<b>{_one_date(2)})"
    r"(?!\d)(?![./-]\d)"
)
_NEXT_WORD = re.compile(r"\s?([^\W\d_]+|%|[€$£¥])")


def _alt(words: frozenset[str] | Sequence[str]) -> str:
    return "|".join(sorted(map(re.escape, words), key=len, reverse=True))


# a blank, or a sign that quotes, brackets or approximates, between a date preposition and the
# date ("by (12.01.)", "by \"12.01.\""): the sign does not hide the date; a markdown mark
# between them is removed by `normalise` ("by~12.01." reads "by12.01."), so none is a gap too
_SIGN_GAP = r"(?: ?[~\u2248(\"'\u201c\u201d\u2018\u2019\u201e\u00ab]+ ?| |(?=\d))"


@dataclass(frozen=True)
class _Patterns:
    """The date patterns of one language."""

    lex: Lexicon
    day_month_numeric: re.Pattern[str]
    joined_numeric: re.Pattern[str]
    day_month: re.Pattern[str]
    month_day: re.Pattern[str]
    prep_before: re.Pattern[str]
    period_word: re.Pattern[str]
    ordinal_date: re.Pattern[str]


@lru_cache(maxsize=8)
def _patterns(lang: str) -> _Patterns:
    lex = lexicon(lang)
    month = _alt(list(lex.month_of))
    # a joining word ("and", "to", "au") opens no date by itself (lead, 2026-12-22)
    opener = _alt(lex.date_prepositions - lex.date_joiners) or "(?!)"
    joiner = _alt(lex.date_joiners) or "(?!)"
    # c1 (lead, 2026-12-22): a day and month in digits directly after a date preposition, a
    # weekday or a date label of the reply language ("on 12-01", "Monday 12.01.", "Delivery
    # date: 12/01", "ETA 12-01") is a date; without one it is a listed limit
    lead = (
        rf"(?:{opener})|(?:{_alt(lex.weekdays)}),?|(?:{'|'.join(lex.date_labels)}) ?:?"
        if lex.date_labels
        else opener
    )
    glue = _alt(lex.date_glue)
    # the ordinal signs are the same in every language ("1º January", P: 19025ce read it);
    # `normalise` (NFKC) turns "º" and "ª" into "o" and "a" glued to the digit
    suffixes = _alt(lex.day_suffixes | {"o", "a", "°"})
    space_er = "| er" if "er" in lex.day_suffixes else ""  # "1 er janvier"
    day_suffix = rf"(?:\.?(?:{suffixes})|\.{space_er})?" if suffixes else r"(?:\.)?"
    glue_opt = rf"(?:(?:{glue}) )?" if glue else ""
    year_glue = (
        rf"(?:{_alt(lex.date_glue & {'de', 'del'})} )?" if lex.date_glue & {"de", "del"} else ""
    )
    the = "(?:the )?" if "the" in lex.date_glue else ""
    year_after = rf"(?:(?: ?[-/] ?|,? {year_glue})(?P<y>\d{{4}}|'\d{{2}})(?!\d))?"
    en_suffix = "(?:st|nd|rd|th)?" if lang == "en" else ""
    return _Patterns(
        lex=lex,
        # a day and month without a year after a date preposition ("am 12.01.", "le 12/01")
        day_month_numeric=re.compile(
            rf"(?<![^\W\d_])(?:{lead}){_SIGN_GAP}{the}(?P<d>\d{{1,2}})(?P<sep>[./-])(?P<m>\d{{1,2}})"
            r"(?P<end>\.)?(?!\d)(?![./]\d)",
            re.IGNORECASE,
        ),
        # the second half of a pair: a day and month after a joining word
        joined_numeric=re.compile(
            rf"(?<![^\W\d_])(?:{joiner}){_SIGN_GAP}{the}(?P<d>\d{{1,2}})(?P<sep>[./-])(?P<m>\d{{1,2}})"
            r"(?P<end>\.)?(?!\d)(?![./]\d)",
            re.IGNORECASE,
        ),
        day_month=re.compile(
            rf"(?<![\w.])(?P<d>\d{{1,2}}){day_suffix} ?(?:[-/] ?)?{glue_opt}"
            rf"(?P<mon>{month})(?P<dot>\.)?(?![^\W\d_]){year_after}",
            re.IGNORECASE,
        ),
        month_day=re.compile(
            rf"(?<![^\W\d_])(?P<mon>{month})(?P<dot>\.)?{'(?: the)?' if the else ''} ?"
            rf"(?P<d>\d{{1,2}}){en_suffix}(?![\d])(?![:.h]\d)"
            r"(?:,? (?P<y>\d{4}|'\d{2})(?!\d))?",
            re.IGNORECASE,
        ),
        # before a month name that is also an ordinary word: an opener, or a joining word behind
        # a day after an opener ("from 3 to 5 may"; "Orders 4 and 5 may be delayed" is no date)
        prep_before=re.compile(
            rf"(?<![^\W\d_])(?:{opener}){_SIGN_GAP}{the}[-/(]?$"
            rf"|(?<![^\W\d_])(?:{opener}) {the}\d{{1,2}}\.? (?:{joiner}) {the}$",
            re.IGNORECASE,
        ),
        period_word=re.compile(
            rf"(?<![^\W\d_])(?:{_alt(lex.date_prepositions | lex.period_words)})(?![^\W\d_])",
            re.IGNORECASE,
        ),
        ordinal_date=re.compile(rf"(?<![\w.])\d{{1,2}}\.\s+(?:{month})(?!\w)", re.IGNORECASE),
    )


def _ambiguous(name: str, lex: Lexicon) -> bool:
    lower = name.lower()
    return lower in lex.ambiguous_abbreviations and (lower != "may" or name == "may")


_DAY_DASH = re.compile(r"\d{1,2}\.?[-\u2013\u2014]")
# the definite article before a day of a list or range ("between the 12th and the 14th",
# "zwischen dem 12. und dem 14."): skipped when the days before a read date are looked for
_DAY_ARTICLES: dict[str, frozenset[str]] = {
    "en": frozenset({"the"}),
    "de": frozenset({"dem", "den", "der"}),
    "fr": frozenset({"le"}),
    "es": frozenset({"el"}),
    "it": frozenset({"il", "l"}),
    "nl": frozenset({"de"}),
    "pt": frozenset({"o"}),
}


def _valid(year: int | None, month: int, day: int) -> bool:
    try:
        date(year if year is not None else 2000, month, day)  # 2000: 29 February is a day
    except ValueError:
        return False
    return True


def _year(raw: str) -> int:
    digits = raw.lstrip("'")
    return int(digits) if len(digits) == 4 else 2000 + int(digits)


def _no_date_after(norm: str, end: int, lang: str) -> bool:
    """A percent sign, currency, unit, multiplier, time, count or goods word after a digit day and
    month, also behind "of the" ("reduced by 1.1 %", "by 24.12 EUR", "7/10 of the cartons")."""
    lex = lexicon(lang)
    skip = lex.part_words | _DAY_ARTICLES.get(lang, frozenset()) | {"the", "of"}
    pos = end
    for _ in range(3):
        after = _NEXT_WORD.match(norm, pos)
        if after is None:
            return False
        word = after.group(1)
        low = word.lower()
        if low in skip:
            pos = after.end()
            continue
        return (
            word == "%"
            or is_currency_word(word, lang=lang)
            or low in lex.unit_words
            or low in lex.multipliers
            or low in lex.time_nouns
            or low in lex.count_nouns
            or low in lex.two_word_time_nouns
        )
    return False


@lru_cache(maxsize=512)
def _read_dates(norm: str, lang: str) -> tuple[tuple[int, int, DateRef], ...]:
    """(start, end, date) of every date of a normalised text, in order, no overlaps."""
    pats = _patterns(lang)
    lex = pats.lex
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
    for m in _DATE_PAIR.finditer(norm):  # "12.01.2027-14.01.2027": both days are dates
        for part in ("a", "b"):
            one = _ISO.fullmatch(m[part]) or _NUMERIC.fullmatch(m[part])
            if one is None:
                continue
            if one.re is _ISO:
                y, mo, d = int(one["y"]), int(one["m"]), int(one["d"])
            else:
                y, mo, d = _year(one["y"]), int(one["m"]), int(one["d"])
                if mo > 12 and d <= 12:
                    d, mo = mo, d
            add(m.start(part), m.end(part), y, mo, d)
    # a day and month in digits after an opener, and the second half of a pair after a joining
    # word directly behind a date ("from 12-01 to 14-01"); a chain followed by a goods, count,
    # unit or currency word is no date ("Between 5/10 and 7/10 of the cartons")
    numeric = sorted(
        [(m, False) for m in pats.day_month_numeric.finditer(norm)]
        + [(m, True) for m in pats.joined_numeric.finditer(norm)],
        key=lambda item: item[0].start(),
    )
    chain: list[re.Match[str]] = []

    def flush() -> None:
        if chain and not _no_date_after(norm, chain[-1].end(), lang):
            for c in chain:
                add(c.start("d"), c.end(), None, int(c["m"]), int(c["d"]))
        chain.clear()

    for m, joined in numeric:
        if joined:
            before = norm[chain[-1].end() : m.start()] if chain else None
            if before is None or before.strip(" .,") != "":
                continue  # "pallets 1/2 and 2/2", "items 4 and 5/6": no date
            chain.append(m)
            continue
        if chain and chain[-1].end() > m.start():
            continue
        flush()
        chain.append(m)
    flush()
    for pattern in (pats.day_month, pats.month_day):
        for m in pattern.finditer(norm):
            if _ambiguous(m["mon"], lex) and not (
                m["y"]
                or m["dot"]
                or pats.prep_before.search(norm[max(0, m.start() - 24) : m.start()])
            ):
                continue  # "Order 5 may be delayed"
            year = _year(m["y"]) if m["y"] else None
            add(m.start(), m.end(), year, lex.month_of[m["mon"].lower()], int(m["d"]))
    return tuple(sorted(found, key=lambda item: item[0]))


def read_dates(norm: str, *, lang: str) -> list[tuple[int, int, DateRef]]:
    """(start, end, date) of every date read in an already normalised text, in order."""
    return list(_read_dates(norm, lang))


def read_date_spans(norm: str, *, lang: str) -> list[tuple[int, int]]:
    """(start, end) of every date read in an already normalised text, in order."""
    return [(s, e) for s, e, _ in _read_dates(norm, lang)]


def is_month_word(word: str, *, lang: str) -> bool:
    """A month name or abbreviation of `lang` that is no ordinary word here ("may" is)."""
    lex = lexicon(lang)
    return word.lower() in lex.month_of and not _ambiguous(word, lex)


def extract_dates(text: str, *, lang: str) -> list[DateRef]:
    """Every date of `text` in order; a written date without a year has year None."""
    return [ref for _, _, ref in _read_dates(normalise(text), lang)]


UNREADABLE_DATE = "unreadable_date"
_DATE_RANGE_MARKS = frozenset("-\u2013\u2014/&")
# a time of day: "14:00", "14h00" (any language), and "9.30 am", "2 pm", "14 Uhr" with the clock
# words of the language (accounted, never a day or year); "12.50 am Montag" is no time in German
_CLOCK_DIGITS = r"(?<![\d.:])(?:[01]?\d|2[0-3])(?::[0-5]\d|h[0-5]\d)(?![\d:])"


@lru_cache(maxsize=8)
def time_of_day(lang: str) -> re.Pattern[str]:
    words = lexicon(lang).clock_words
    if not words:
        return re.compile(_CLOCK_DIGITS)
    alt = "|".join(sorted(map(re.escape, words), key=len, reverse=True))
    return re.compile(
        _CLOCK_DIGITS + rf"|(?<![\d.:])(?:1[0-2]|0?\d)(?:[:.][0-5]\d)? ?(?:{alt})(?![^\W\d_])",
        re.IGNORECASE,
    )


# "05.2027", "Q1 2027", "H2 2027": a month or quarter with a year and no day (M6 gate round 3)
_PARTIAL_DATE = re.compile(
    r"(?<![\w.])(?:0?[1-9]|1[0-2])[./-](?:19|20)\d\d(?![\w.]?\d)"
    r"|(?<![^\W\d_])[QqHh][1-4] ?(?:19|20)\d\d(?!\d)"
)


@lru_cache(maxsize=512)
def _date_reading(text: str, lang: str) -> tuple[tuple[DateRef, ...], tuple[str, ...]]:
    pats = _patterns(lang)
    lex = pats.lex
    norm = normalise(text)
    read = _read_dates(norm, lang)

    def _is_number_or_ordinal(word: str) -> bool:
        return is_number_word(word, lang=lang) or is_ordinal_word(word, lang=lang)

    spans = [(s, e) for s, e, _ in read]
    toks = tokens(norm)
    seq = Seq(toks)
    bad: list[tuple[int, str]] = []
    seen: set[int] = set()
    from common.money_text import read_text  # amounts and percentages are no day or year

    times = sorted(
        [m.span() for m in time_of_day(lang).finditer(norm)]
        + list(read_text(text, lang=lang).read_spans)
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
            if not (t.kind == "word" and t.text.lower() in lex.date_glue | lex.day_suffixes):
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
                    and (
                        _is_number_or_ordinal(toks[q2].text) or toks[q2].text.lower() in lex.joiners
                    )
                ):
                    k = q2
                    continue
                break
            if t.kind == "word" and (
                _is_number_or_ordinal(t.text) or t.text.lower() in lex.joiners
            ):
                k = q
                continue
            break
        if step > 0:
            last = k
        else:
            first = k
        return first, last, False

    for i, t in enumerate(toks):
        if t.kind != "word" or t.text.lower() not in lex.month_of:
            continue
        if not inside(t) and _ambiguous(t.text, lex):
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
            numbers = [w for w in words if w not in lex.joiners]
            if not numbers or not all(_is_number_or_ordinal(w) or w in lex.joiners for w in words):
                continue
            through_glue = direct is not None and direct != j
            if all(w in lex.articles for w in numbers) and not through_glue:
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
    skip_words = (lex.day_suffixes | _DAY_ARTICLES.get(lang, frozenset())) - lex.date_range_words

    def back(i: int) -> int | None:
        """The previous token, a full stop, a day suffix and a definite article skipped."""
        j, hops = seq.prev(i, brackets=False), 0
        while j is not None and hops < 3:
            t = toks[j]
            if not (
                (t.kind == "p" and t.text == ".")
                or (t.kind == "word" and t.text.lower() in skip_words)
            ):
                return j
            j, hops = seq.prev(j, brackets=False), hops + 1
        return j

    index_of = {tok.start: idx for idx, tok in enumerate(toks)}
    for s, _e, _ref in read:
        k = index_of.get(s)
        if k is None or toks[k].kind != "num":
            continue
        j = back(k)
        if j is None:
            continue
        t = toks[j]
        if (
            t.kind == "num"
            and _DAY_DASH.fullmatch(t.text)
            and not inside(t)
            and not in_time(t)
            and j not in seen
        ):  # "vom 12.-14. Januar": the tokens read "12.-" as one number
            seen.add(j)
            bad.append((t.start, norm[t.start : toks[k].end]))
            continue
        if (t.kind == "p" and t.text in _DATE_RANGE_MARKS) or (
            t.kind == "word" and t.text.lower() in lex.date_range_words
        ):
            q = back(j)  # "am 12. und 13. Januar 2027", "between the 12th and the 14th of"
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
            t.kind == "word" and t.text.lower() in lex.date_range_words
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
    # an ISO form that is no date ("2027-13-12"): held, never silent
    for m in _ISO.finditer(norm):
        if 1900 <= int(m["y"]) <= 2099 and not _valid(int(m["y"]), int(m["m"]), int(m["d"])):
            bad.append((m.start(), m.group(0)))
    # a month or quarter with a year and no day, in a sentence with a date preposition or a
    # commitment term: "We deliver by 05.2027", "We will refund you in Q1 2027"
    for start, end in sentence_spans(norm, lang=lang):
        sentence = norm[start:end]
        partial = list(_PARTIAL_DATE.finditer(sentence))
        if partial and (
            pats.period_word.search(sentence) or is_commitment_sentence(sentence, lang=lang)
        ):
            for m in partial:
                if not any(s <= start + m.start() < e for s, e in spans):
                    bad.append((start + m.start(), m.group(0)))
    return tuple(ref for _, _, ref in read), tuple(f for _, f in sorted(bad))


def unreadable_dates(text: str, *, lang: str) -> list[str]:
    """The fragments of `text` where a number or a number word stands beside a month name but
    no complete date could be read ("January 2027", "12 Jan 27", "twelfth of January", a range
    of days): each is a finding of its own (`unreadable_date`), never a date."""
    lexicon(lang)  # UnknownLanguage before the cache
    return list(_date_reading(text, lang)[1])


# a full stop after one of these does not end a sentence
_ABBREVIATIONS = (
    "e.g.", "i.e.", "incl.", "excl.", "approx.", "vs.", "cf.", "no.", "nr.", "z.b.", "z. b.",
    "d.h.", "inkl.", "exkl.", "zzgl.", "ca.", "bzw.", "p.ex.", "p. ex.", "ex.", "ecc.", "ref.",
)  # fmt: skip
_MARK = re.compile(r"[.!?;]+|\n")


def _ends_sentence(
    text: str, match: re.Match[str], ordinal_dates: Sequence[tuple[int, int]]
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
    return not any(s < match.start() < e for s, e in ordinal_dates)


def sentence_spans(text: str, *, lang: str) -> list[tuple[int, int]]:
    """(start, end) of every sentence of `text` (see `split_sentences`), in order."""
    spans: list[tuple[int, int]] = []
    start = 0
    ordinal = _patterns(lang).ordinal_date
    ordinal_dates = [(m.start(), m.end()) for m in ordinal.finditer(text)]
    cursor = 0
    for match in _MARK.finditer(text):
        while cursor < len(ordinal_dates) and ordinal_dates[cursor][1] <= match.start():
            cursor += 1  # both are in order: only the spans that can still hold this mark
        if _ends_sentence(text, match, ordinal_dates[cursor : cursor + 2]):
            spans.append((start, match.end()))
            start = match.end()
    spans.append((start, len(text)))
    return [(a, b) for a, b in spans if text[a:b].strip(" \t\n.!?;")]


def split_sentences(text: str, *, lang: str) -> list[str]:
    """The sentences of `text`: split at ".", "!", "?", ";" and a newline, never inside a
    decimal number or after an abbreviation ("e.g.", "incl.") or a German ordinal day."""
    return [text[a:b] for a, b in sentence_spans(text, lang=lang)]
