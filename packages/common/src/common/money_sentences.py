"""In a money sentence every number is accounted for (M6 gate round 3, default deny).

A MONEY SENTENCE is a unit of the text that holds a currency or percent token, a word for money
(dollars, pounds, cents, zloty, kronor, ...: known to the reader or not), a commitment term
(`common.written.COMMITMENT_TERMS`) or an amount word (amount, price, fee, total, ...; lead
ruling (v)). A unit is a sentence; a table row and a list line are units of their own. A line
break does not hide an amount (lead ruling (iv)):
- every row of a table is in a money context when any row of it (header included) is;
- a list line, or the next line, is in a money context when the line introducing it (ending in
  ":") is a money sentence;
- a unit with no letter ("960", "**960**") takes the context of the unit before or after it.

In a money sentence every digit group and every number word is ACCOUNTED FOR, or it is
`unreadable_amount`:
 (a) read as part of an amount or percentage by `common.money_text` (or already reported there);
 (b) part of a date read by `common.written_dates`, or a time of day ("14:00"); a number beside a
     month name is that reader's (`unreadable_date`);
 (c) part of an identifier: a token mixing letters and digits or joining digit groups to letters
     with "-", "/" or "#" ("SO-2026-14903", "INV/2026/0012", "MSCU1234567", "HL-#12"), or a
     number directly after an identifier label (`common.written.ID_LABELS`; "#", ":", "." or a
     bracket may stand between: "version (7)", "Nr. 4471");
 (d) a count: a number directly before a count or time noun of the closed list
     (`COUNT_NOUNS`, the two-word time nouns "business days" ...), the first number of a range of
     counts ("5-10 days", "5 to 10 business days"), the number of a weight ("50 pounds" beside
     "weighs"). A number word counts the same way; a plural amount word ("these two amounts") is
     a count noun only after a number word up to twelve.
Order: (a) first, so "invoice 960 euros" is an amount. The ambiguous number words ("one", "a",
"une", "due", ...) are not checked here; the reader's neighbour rule covers them.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from functools import lru_cache

from common.money_text import read_text
from common.number_words import number_word_value
from common.written import (
    AMBIGUOUS_NUMBER_WORDS,
    AMOUNT_NOUNS,
    AMOUNT_PLURALS,
    COUNT_NOUNS,
    ID_LABELS,
    JOINERS,
    MONEY_AFTER_NOUN,
    SINGULAR_COUNT_NOUNS,
    SINGULAR_TIME_NOUNS,
    TWO_WORD_TIME_NOUNS,
    Token,
    is_commitment_sentence,
    is_number_word,
    normalise,
    tokens,
)
from common.written_dates import TIME_OF_DAY, is_month_word, read_date_spans, sentence_spans

_ABBREVIATIONS = ("no.", "nr.", "approx.", "ca.", "incl.", "excl.", "art.", "ref.", "vs.")

# words for money the reader may not know: they make a money sentence all the same
MONEY_WORDS = re.compile(
    r"(?<![^\W\d_])(?:dollars?|pounds?|cents|centimes?|c[ée]ntimos?|centesimi|centavos?|pence|"
    r"pennies|penny|francs?|franken|kronor|kroner|kronen?|krone|kronur|öre|øre|rupees?|rupien|"
    r"yen|yuan|pesos?|reais|rand|lira|lire|złoty|zloty|zlotys|złotych|forint|euros?|sterling|"
    r"quid|bucks?|rubles?|roubles?|rupiah|ringgit|baht|dinars?|dirhams?|riyals?|shekels?|leva|"
    r"lei|kuna|hryvnias?|dong|naira|cedis?|shillings?|bolivares|soles|guaranies)(?![^\W\d_])",
    re.IGNORECASE,
)
# amount words (lead ruling (v)): the shared amount nouns of `common.written` and the pay verbs
_PAY_VERBS = (
    "pay", "pays", "paid", "bezahlt", "zahlen", "payé", "payée", "payer", "pagado", "pagar",
    "pagato", "pagare", "betaald", "betalen", "pago", "pagou",
)  # fmt: skip
AMOUNT_WORDS = re.compile(
    r"(?<![^\W\d_])(?:"
    + "|".join(sorted((re.escape(w) for w in {*AMOUNT_NOUNS, *_PAY_VERBS}), key=len, reverse=True))
    + r")(?![^\W\d_])",
    re.IGNORECASE,
)
# an identifier: letters and digits in one token, or digit groups joined to letters
_IDENT = re.compile(
    r"(?<![\w#])(?=[\w#/-]*[^\W\d_])(?=[\w#/-]*\d)[\w#]+(?:[-/][\w#]+)*",
)
_RANGE_LINKS = frozenset({"-", "\u2013", "\u2014", "to", "bis", "à", "a", "al", "tot", "até", "au"})
# "12 of 15 cartons" in the seven languages: the first number is a part of the count
_PART_LINKS = frozenset({"of", "von", "sur", "de", "su", "di", "van", "op"})
_LIST_LINE = re.compile(r"\s*(?:[-*+\u2022]|\d{1,2}[.)])\s")
_LABEL_MARKS = frozenset({"#", ":", ".", "(", "[", "°"})


def _has_letter(text: str) -> bool:
    return re.search(r"[^\W\d_]", text) is not None


def _units(norm: str) -> list[tuple[int, int, bool]]:
    """(start, end, is a table row) of every unit: table lines whole, other lines by sentence."""
    out: list[tuple[int, int, bool]] = []
    pos = 0
    for line in norm.split("\n"):
        end = pos + len(line)
        if line.strip():
            if line.lstrip().startswith("|"):
                out.append((pos, end, True))
            else:
                for a, b in sentence_spans(line):
                    out.extend(
                        (pos + x, pos + y, False) for x, y in _split_before_digit(line, a, b)
                    )
        pos = end + 1
    return out


# after a full stop a sentence may start with a number ("... in euros. 12 out of 15 cartons");
# the general splitter keeps them together, the money units do not
_STOP_DIGIT = re.compile(r"(?<=[^\W\d_]{2}[.!?;]) (?=\d)")


def _split_before_digit(line: str, a: int, b: int) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    start = a
    for m in _STOP_DIGIT.finditer(line, a, b):
        head = line[max(0, m.start() - 16) : m.start()].lower()
        if any(head.endswith(x) for x in _ABBREVIATIONS):
            continue
        out.append((start, m.start()))
        start = m.end()
    out.append((start, b))
    return out


def _money_unit(norm: str, start: int, end: int, money_starts: list[int]) -> bool:
    k = bisect_left(money_starts, start)
    if k < len(money_starts) and money_starts[k] < end:
        return True
    unit = norm[start:end]
    return bool(
        MONEY_WORDS.search(unit) or is_commitment_sentence(unit) or AMOUNT_WORDS.search(unit)
    )


def _contexts(
    norm: str, units: list[tuple[int, int, bool]], money_spans: list[tuple[int, int]]
) -> list[bool]:
    money_starts = [s for s, _ in money_spans]
    own = [_money_unit(norm, s, e, money_starts) for s, e, _ in units]
    ctx = list(own)
    line_of = [norm.count("\n", 0, s) for s, _, _ in units]
    # a table: consecutive table rows
    k = 0
    while k < len(units):
        if units[k][2]:
            m = k
            while m < len(units) and units[m][2] and line_of[m] - line_of[k] == m - k:
                m += 1
            if any(own[k:m]):
                for q in range(k, m):
                    ctx[q] = True
            k = m
        else:
            k += 1
    # a list line or the next line after a money line ending in ":"
    for k, (s, e, _) in enumerate(units):
        if not own[k] or not norm[s:e].rstrip().endswith(":"):
            continue
        m = k + 1
        while m < len(units):
            text = norm[units[m][0] : units[m][1]]
            if _LIST_LINE.match(text) or m == k + 1:
                ctx[m] = True
                m += 1
                if not _LIST_LINE.match(text):
                    break
            else:
                break
    # a unit that starts with a number after a unit that ends with a currency ("EUR\n\n37.00 ...")
    money_ends = {e for _, e in money_spans}
    for k in range(1, len(units)):
        s, e, _ = units[k]
        prev_end = len(norm[: units[k - 1][1]].rstrip(" .:*_"))
        broken = "\n" in norm[units[k - 1][1] : s]  # only across a line break
        if not ctx[k] and broken and re.match(r"[\s*_(]*\d", norm[s:e]) and prev_end in money_ends:
            ctx[k] = True
    # a unit without a word takes the context of its neighbours
    for k, (s, e, _) in enumerate(units):
        near = (k > 0 and ctx[k - 1]) or (k + 1 < len(units) and ctx[k + 1])
        if not ctx[k] and near and not _has_letter(norm[s:e]):
            ctx[k] = True
    return ctx


def _within(spans: list[tuple[int, int]], starts: list[int], a: int, b: int) -> bool:
    k = bisect_right(starts, a) - 1
    return k >= 0 and b <= spans[k][1]


class _Spans:
    """Sorted spans with a running maximum of their ends: does any span overlap [a, b)?"""

    def __init__(self, spans: list[tuple[int, int]]) -> None:
        self.spans = sorted(spans)
        self.starts = [s for s, _ in self.spans]
        self.max_end: list[int] = []
        top = -1
        for _, e in self.spans:
            top = max(top, e)
            self.max_end.append(top)

    def overlaps(self, a: int, b: int) -> bool:
        k = bisect_left(self.starts, b) - 1
        return k >= 0 and self.max_end[k] > a


@lru_cache(maxsize=512)
def unaccounted_numbers(text: str) -> tuple[str, ...]:
    """The numbers and number words of `text`'s money sentences that are accounted for by none
    of (a) to (d); each is an `unreadable_amount` of its own."""
    norm = normalise(text)
    reading = read_text(text)
    units = _units(norm)
    if not units:
        return ()
    ctx = _contexts(norm, units, sorted(reading.money_spans))
    if not any(ctx):
        return ()
    toks = [t for t in tokens(norm) if t.kind != "sp"]
    tok_starts = [t.start for t in toks]
    read = list(reading.read_spans)
    read_starts = [s for s, _ in read]
    reported = _Spans(list(reading.reported_spans))
    weights = list(reading.weight_spans)
    weight_starts = [s for s, _ in weights]
    dates = read_date_spans(norm)
    date_starts = [s for s, _ in dates]
    accounted = sorted(
        [m.span() for m in TIME_OF_DAY.finditer(norm)] + [m.span() for m in _IDENT.finditer(norm)]
    )
    accounted_starts = [s for s, _ in accounted]
    money_spans = list(reading.money_spans)
    money_span_starts = [s for s, _ in money_spans]
    money_set = set(money_spans)
    out: list[tuple[int, str]] = []

    def low(k: int) -> str:
        return toks[k].text.lower() if 0 <= k < len(toks) and toks[k].kind == "word" else ""

    def money_after(k: int) -> bool:
        """An amount word, money word or commitment term after the noun at `k` (a hyphen may
        join them): "960 order credit", "960 container-costs"."""
        j = k + 1
        if j < len(toks) and toks[j].kind == "p" and toks[j].text == "-":
            j += 1
        w = low(j)
        return bool(w) and (
            w in MONEY_AFTER_NOUN
            or bool(AMOUNT_WORDS.fullmatch(w) or MONEY_WORDS.fullmatch(w))
            or is_commitment_sentence(w)
        )

    def count_noun_at(k: int, one: bool = False) -> bool:
        """A count noun at `k` that the number before it counts; `one`: that number is 1."""
        w = low(k)
        last = k
        if w in TWO_WORD_TIME_NOUNS and low(k + 1) in TWO_WORD_TIME_NOUNS[w]:
            last = k + 1
            w = low(last)
            if w == "day" and not one and not low(last + 1):
                return False
        elif w in COUNT_NOUNS:
            if w in SINGULAR_COUNT_NOUNS and not one:
                return False  # "on the next 7 order"
            if (
                w in SINGULAR_TIME_NOUNS
                and not one
                and not low(last + 1)
                and not (last + 1 < len(toks) and toks[last + 1].text == "-")
            ):
                return False  # "30 day." but not "30 day term"
        else:
            return 0 <= k < len(toks) and _within(
                weights, weight_starts, toks[k].start, toks[k].end
            )
        return not money_after(last)

    def labelled(k: int) -> bool:
        j = k - 1
        while j >= 0 and toks[j].kind == "p" and toks[j].text in _LABEL_MARKS:
            j -= 1
        if j < 0 or toks[j].kind != "word":
            return False
        w = toks[j].text.lower()
        if w == "n" and j + 1 < k and toks[j + 1].text == "°":
            return True
        if w == "no":
            return j + 1 < k and toks[j + 1].text == "."  # "No. 4471", not "no 960"
        if w == "code":
            return low(j - 1) == "hs"
        return w in ID_LABELS

    def counted(k: int) -> bool:
        """The number at `k` counts the noun after it, or opens a range of counts."""
        if count_noun_at(k + 1, one=re.fullmatch(r"0*1", toks[k].text) is not None):
            return True
        link = toks[k + 1].text.lower() if k + 1 < len(toks) else ""
        m = k + 2
        if link == "out" and low(m) == "of":  # "12 out of 15 cartons": a part of a count
            link, m = "of", m + 1
        return (
            (link in _RANGE_LINKS or link in _PART_LINKS)
            and m < len(toks)
            and toks[m].kind == "num"
            and count_noun_at(m + 1)
        )

    def in_money_token(t: Token) -> bool:
        return _within(money_spans, money_span_starts, t.start, t.end)

    for (start, end, _), money in zip(units, ctx, strict=True):
        if not money:
            continue
        k = bisect_left(tok_starts, start)
        while k < len(toks) and toks[k].start < end:
            t = toks[k]
            if t.kind == "num":
                if (
                    _within(read, read_starts, t.start, t.end)
                    or reported.overlaps(t.start, t.end)
                    or _within(dates, date_starts, t.start, t.end)
                    or _within(accounted, accounted_starts, t.start, t.end)
                    or labelled(k)
                    or counted(k)
                    or _beside_month(toks, k)
                ):
                    k += 1
                    continue
                out.append((t.start, t.text))
                k += 1
                continue
            lone = (
                (t.start, t.end) in money_set
                and (k == 0 or toks[k - 1].kind != "num")
                and (k + 1 >= len(toks) or toks[k + 1].kind != "num")
            )
            if t.kind == "word" and (not in_money_token(t) or lone):
                # ("cent" is French 100 and a sub-unit; with no number beside it, a number word)
                # a run of number words, hyphen parts and joiners: "twenty-five", "trente et un"
                m, words = k, list[str]()
                while m < len(toks) and m < len(toks):
                    tm = toks[m]
                    if tm.kind == "word" and (
                        is_number_word(tm.text) or (words and tm.text.lower() in JOINERS)
                    ):
                        words.append(tm.text.lower())
                        m += 1
                        continue
                    if (
                        tm.kind == "p"
                        and tm.text == "-"
                        and words
                        and m + 1 < len(toks)
                        and toks[m + 1].kind == "word"
                    ):
                        m += 1
                        continue
                    break
                while words and words[-1] in JOINERS:
                    words.pop()
                    m -= 1
                if not words:
                    k += 1
                    continue
                numbers = [w for w in words if w not in JOINERS]
                last = m - 1
                if (
                    all(w in AMBIGUOUS_NUMBER_WORDS for w in numbers)
                    or reported.overlaps(t.start, toks[last].end)
                    or count_noun_at(last + 1, one=number_word_value(numbers[-1]) == 1)
                    or (
                        len(numbers) == 1
                        and low(last + 1) in AMOUNT_PLURALS
                        and (number_word_value(numbers[0]) or 99) <= 12
                    )
                    or _beside_month(toks, k)
                    or _beside_month(toks, last)
                ):
                    k = m
                    continue
                out.append((t.start, norm[t.start : toks[last].end]))
                k = m
                continue
            k += 1
    return tuple(f for _, f in sorted(out))


def _beside_month(toks: list[Token], k: int) -> bool:
    """A month name next to token `k`, or one mark or "of"/"de" away (the date reader's
    `unreadable_date` covers that number)."""
    for j in (k - 1, k + 1, k - 2, k + 2):
        if not (0 <= j < len(toks) and toks[j].kind == "word" and is_month_word(toks[j].text)):
            continue
        between = toks[(j + k) // 2]
        if abs(j - k) == 1 or between.kind == "p" or between.text.lower() in ("of", "de"):
            return True
    return False


__all__ = ["AMOUNT_WORDS", "MONEY_WORDS", "unaccounted_numbers"]
