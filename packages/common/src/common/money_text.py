"""Money amounts and percentages written in a text: the ONE reader of the drafter's code checks
(`guards.output`), the unverified-sender check, the evidence side and the decision API's check of
an approver's text (M6.1 change F, M6.2b; M6 gate rounds 1 and 2). Never float: the written number
becomes a `Decimal`, then `Money` minor units.

The text is normalised once and cut into tokens once (`common.written`); the rules below look at
a number token and its nearest neighbours (blanks and brackets skipped, one soft line break
crossed between a number and its currency).

INVARIANT: a digit group next to a currency token or a percent token is either read completely
and correctly, or it is reported (`unreadable_amounts`, finding `unreadable_amount`). It is never
ignored and never guessed. The one exception (lead ruling (a) on G2): a number between a currency
that directly follows a currency-of-payment preposition (in, en, em) and a time or quantity unit
word ("payment in USD 30 days after", "in Euro eine Woche") counts the unit: no amount, no
finding. A currency token is:
- an ISO-4217 code in capitals, or one of the common codes in any case (`CASUAL_CODES`);
- a sign (`€ $ £ US$ USD$ A$ AU$ C$ CA$ NZ$ HK$`; `¥`, yen or yuan, is a currency that cannot be
  read);
- a currency word, singular or plural, any case, of the reply's language (`common.lexicon`),
  before or after the number ("960 euros", "Euro 960,00");
- a currency word whose currency cannot be told (the language's sub-units such as "cents",
  "centimes", "pence", "francs", "bucks", and the abbreviations "kr", "sfr", ...): always reported.
A number is read when its grouping is valid (thousands groups of three; when both `,` and `.`
occur the last is the decimal mark; a single separator followed by one or two digits, or by
as many as the currency's minor units if not three, is the decimal mark, otherwise it groups
thousands) and it has no more decimals than the currency allows. "150,-" is a whole amount; a
leading minus is read as the amount itself. Reported instead: a multiplier or magnitude after the
number ("1.2k", "EUR 1 million", "1,5 Mio EUR"), more decimals than the currency allows, an
invalid grouping, a range or alternative ("EUR 100-200", "between 100 and 200 euros"), a number
split by a blank ("9 6 0 EUR"), a number word beside a currency or percent token ("zweihundert
Euro", "five percent"; after a bare currency an article of the language such as "one" or "ein"
counts only when it ends the clause), and a number beside a currency already taken by another
number.
A pound word ("pounds", "Pfund", "livres", "libras", "pond") in a clause with a weight word
("weighs", "gross", "lbs", "Gewicht", ...) is a weight, not money.

Percentages (`percentages_in_text`): a number before `%` or a percent word ("percent", "per cent",
"pct", "p.c.", "Prozent", "prozentig", "pour cent", "por ciento", "por cien", "per cento",
"percento", "procent", "por cento").

Owner ruling 2026-12-22 (rule A): every function reads with the lists of ONE language, the reply's
(`lang`, required): its currency words, number words, multiplier and percent words, articles,
unit words and labels (`common.lexicon`). Currency codes, signs and abbreviations are global.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache

from common.lexicon import QUALIFIER, Lexicon, lexicon
from common.money import Money, minor_units
from common.number_words import is_compound_number_word
from common.written import (
    BRACKETS,
    SIGN_CURRENCIES,
    SPLIT,
    Seq,
    is_boundary,
    normalise,
    tokens,
)

SIGNS = SIGN_CURRENCIES
# codes read in any case beside a number ("960 eur"); other codes only in capitals
CASUAL_CODES = frozenset(
    {"eur", "usd", "gbp", "aud", "chf", "cad", "nzd", "jpy", "cny", "sek", "nok", "dkk", "pln"}
)

_RANGE_MARKS = frozenset("-\u2013\u2014/")
_NOT_A_GAP_AFTER = BRACKETS | set(".,;:!?")
_LEFT_JOIN = frozenset(":=/-")  # between a currency and the number after it ("EUR: 960")
# c4 (lead, 2026-12-22): "960 in EUR", the word "in" of each reply language
_IN_WORDS: dict[str, frozenset[str]] = {
    "en": frozenset({"in"}),
    "de": frozenset({"in"}),
    "fr": frozenset({"en"}),
    "es": frozenset({"en"}),
    "it": frozenset({"in"}),
    "nl": frozenset({"in"}),
    "pt": frozenset({"em"}),
}
_NOT_QUALIFIERS = frozenset({"we", "you", "the", "a", "an", "of", "in", "us", "your", "our"})


@dataclass(frozen=True, slots=True)
class _Item:
    """A token after the phrase pass: kind `cur` carries `code` ("" when it cannot be read),
    `pound` marks a pound word (a weight in a clause with a weight word)."""

    kind: str
    text: str
    start: int
    end: int
    code: str = ""
    pound: bool = False


def _code_of(word: str) -> str | None:
    if re.fullmatch(r"[A-Z]{3}", word):
        try:
            minor_units(word)
        except ValueError:
            return None
        return word
    if word.lower() in CASUAL_CODES:
        return word.upper()
    if len(word) == 4 and word[-1] in "sS":  # "960 EURs", "50 GBPs": a code with a plural s
        return _code_of(word[:3]) or (
            word[:3].upper() if word[:3].lower() in CASUAL_CODES else None
        )
    return None


def _items(norm: str, lex: Lexicon) -> list[_Item]:
    toks = tokens(norm)
    out: list[_Item] = []
    i = 0
    while i < len(toks):
        t = toks[i]
        if t.kind == "word":
            m = lex.currency_phrase.match(norm, t.start)
            if m is not None:
                if m.group("unknown") is not None:
                    code = ""
                else:
                    idx = next(int(k[1:]) for k, v in m.groupdict().items() if v and k != "unknown")
                    code = lex.currency_codes[idx]
                end = m.end()
                pound = lex.pound_word is not None and bool(lex.pound_word.fullmatch(m.group(0)))
                out.append(_Item("cur", m.group(0), t.start, end, code, pound))
                while i < len(toks) and toks[i].start < end:
                    i += 1
                continue
            p = lex.percent_phrase.match(norm, t.start)
            if p is not None:
                out.append(_Item("pct", p.group(0), t.start, p.end()))
                while i < len(toks) and toks[i].start < p.end():
                    i += 1
                continue
            if t.text == "p" and i > 0 and toks[i - 1].kind == "num" and toks[i - 1].end == t.start:
                out.append(_Item("cur", t.text, t.start, t.end, ""))  # "50p": pence
                i += 1
                continue
            code = _code_of(t.text)
            if code is not None:
                out.append(_Item("cur", t.text, t.start, t.end, code))
                i += 1
                continue
        if t.kind == "sign":
            glued = i > 0 and toks[i - 1].kind == "word" and toks[i - 1].end == t.start
            # "R$", "MX$", "S$": a dollar sign glued to letters we do not know cannot be read
            code = "" if glued and t.text == "$" else SIGN_CURRENCIES[t.text]
            out.append(_Item("cur", t.text, t.start, t.end, code))
        elif t.kind == "p" and unicodedata.category(t.text) == "Sc":
            out.append(_Item("cur", t.text, t.start, t.end, ""))  # "₹", "₽": not read
        else:
            out.append(_Item(t.kind, t.text, t.start, t.end))
        i += 1
    return out


def _weights(items: list[_Item], lex: Lexicon) -> list[bool]:
    """Per item: whether a weight word stands within three words of it in the same clause
    ("The pallet weighs 50 pounds", "50 pounds gross"); a pound word there is a weight."""
    words = [
        k for k, x in enumerate(items) if x.kind not in ("sp",)
    ]  # meaningful positions, line breaks and marks included (they stop the window)
    flags = [False] * len(items)
    for pos, k in enumerate(words):
        if not items[k].pound:
            continue
        for step in (-1, 1):
            q, seen = pos + step, 0
            while 0 <= q < len(words) and seen < 4:
                x = items[words[q]]
                if x.kind == "nl" or (x.kind == "p" and x.text in ".;!?"):
                    break
                if x.kind == "word" and x.text.lower() in lex.weights:
                    flags[k] = True
                    break
                seen += 1
                q += step
    return flags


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


@dataclass(frozen=True, slots=True)
class Reading:
    """What `read_text` found. Positions are offsets in `normalise(text)`: the number tokens
    read as an amount or a percentage (`read_spans`), the reported fragments
    (`reported_spans`), every currency and percent token (`money_spans`, a pound word of a weight
    excluded) and the numbers of a weight ("50 pounds" beside "weighs", `weight_spans`)."""

    amounts: tuple[Money, ...]
    percentages: tuple[Decimal, ...]
    unreadable: tuple[str, ...]
    read_spans: tuple[tuple[int, int], ...] = ()
    reported_spans: tuple[tuple[int, int], ...] = ()
    money_spans: tuple[tuple[int, int], ...] = ()
    weight_spans: tuple[tuple[int, int], ...] = ()


def read_text(text: str, *, lang: str) -> Reading:
    """Every amount, percentage and unreadable fragment of `text`, in order of appearance, read
    with the lists of the reply language `lang` only (owner ruling 2026-12-22, rule A)."""
    lexicon(lang)  # UnknownLanguage before the cache
    return _read_text(text, lang)


@lru_cache(maxsize=512)
def _read_text(text: str, lang: str) -> Reading:
    lex = lexicon(lang)
    norm = normalise(text)
    items = _items(norm, lex)
    seq = Seq(items)  # type: ignore[arg-type]  # _Item has the fields Seq reads
    weight = _weights(items, lex)

    def number_word(w: str) -> bool:
        """A cardinal word of the language, also run together ("zehntausend Euro")."""
        return is_compound_number_word(w, lang=lex.code)

    n = len(items)

    def is_cur(i: int | None) -> bool:
        if i is None or items[i].kind != "cur":
            return False
        return not (items[i].pound and weight[i])

    def word(i: int | None) -> str | None:
        return items[i].text.lower() if i is not None and items[i].kind == "word" else None

    def _two_word_time(i: int | None) -> bool:
        """ "business days", "working days", "calendar days": one closed time noun."""
        first = word(i)
        if i is None or first not in lex.two_word_time_nouns:
            return False
        return word(seq.next(i)) in lex.two_word_time_nouns[first]

    def left_currency(i: int, brackets: bool = False) -> int | None:
        j = seq.prev(i, brackets=brackets, nl=1)
        if j is not None and items[j].kind == "p" and items[j].text in _LEFT_JOIN:
            j = seq.prev(j, brackets=brackets, nl=0)
        return j if is_cur(j) else None

    def right_currency(i: int, brackets: bool = False) -> int | None:
        j = seq.next(i, brackets=brackets, nl=1)
        if j is not None and items[j].kind == "p" and items[j].text in "/-":
            j = seq.next(j, brackets=brackets, nl=0)  # "960/EUR", "(960)-AUD"
        return j if is_cur(j) else None

    def followed_by_pct(i: int) -> bool:
        j = seq.next(i, nl=1)
        return j is not None and items[j].kind == "pct"

    # numbers of an identifier: digit groups joined by "-", "/" or "#" to letters that are no
    # currency ("INV/2026/0012", "SO-2026-14903", "HL-#12"): never an amount, never paired
    in_ident: set[int] = set()
    k = 0
    while k < n:
        if items[k].kind not in ("num", "word"):
            k += 1
            continue
        m, letters = k, False
        while True:
            x = items[m]
            if x.kind == "word" and not is_cur(m):
                letters = True
            if (
                m + 2 < n
                and items[m + 1].kind == "p"
                and items[m + 1].text in "-/#"
                and items[m + 1].start == x.end
                and items[m + 2].start == items[m + 1].end
                and items[m + 2].kind in ("num", "word", "p")
            ):
                m += 2 if items[m + 2].kind != "p" else 1
                continue
            if (
                m + 1 < n
                and items[m + 1].start == x.end
                and {x.kind, items[m + 1].kind} == {"num", "word"}
                and (items[m + 1] if x.kind == "num" else x).text.lower() not in lex.multipliers
            ):
                m += 1  # "MSCU1234567": letters and digits glued
                continue
            break
        if m > k and letters:
            in_ident.update(q for q in range(k, m + 1) if items[q].kind == "num")
        k = m + 1

    spans_cache: list[list[tuple[int, int]]] = []
    commitment_cache: dict[int, bool] = {}

    def commitment_at(pos: int) -> bool:
        """The sentence at `pos` has a commitment term. The sentences are split once and each is
        judged once (M6 gate 3, R7: no rescan per number)."""
        from common.written import is_commitment_sentence
        from common.written_dates import sentence_spans

        if not spans_cache:
            spans_cache.append(sentence_spans(norm, lang=lang))
        spans = spans_cache[0]
        q = bisect_right(spans, (pos, len(norm) + 1)) - 1
        if q < 0 or not (spans[q][0] <= pos < spans[q][1]):
            return False
        if q not in commitment_cache:
            a, b = spans[q]
            commitment_cache[q] = is_commitment_sentence(norm[a:b], lang=lex.code)
        return commitment_cache[q]

    def labelled(i: int) -> bool:
        """A number right after an identifier label, before a currency with a number of its own
        ("article 4471 EUR 96.00"), is not paired with that currency; "invoice 960 euros" is."""
        j = seq.prev(i, brackets=True)
        while j is not None and items[j].kind == "p" and items[j].text in "#:.":
            j = seq.prev(j, brackets=True)
        if j is None or word(j) not in lex.labels:
            return False
        c = right_currency(i)
        after = seq.next(c, nl=1) if c is not None else None
        return after is not None and items[after].kind == "num"

    # numbers of a date or a time of day ("12 April 2027 EUR 96.00", "at 14:00 EUR 96.00") are
    # never paired with a currency
    from common.written_dates import read_date_spans, time_of_day  # imports this module

    dated = sorted(
        read_date_spans(norm, lang=lex.code) + [m.span() for m in time_of_day(lang).finditer(norm)]
    )
    dated_starts = [a for a, _ in dated]

    def within_date(k: int) -> bool:
        q = bisect_right(dated_starts, items[k].start) - 1
        return q >= 0 and items[k].end <= dated[q][1]

    in_date: set[int] = set()
    for k, x in enumerate(items):
        if x.kind != "num" or not within_date(k):
            continue
        c = left_currency(k)
        before = seq.prev(c, nl=1) if c is not None else None
        if c is None or (
            before is not None
            and items[before].kind == "num"
            # the number before the currency takes it only when it can be an amount: not a date
            # or time of its own, an identifier or a labelled number ("Order 4471 EUR 12.50 am",
            # "At 14:00 EUR 12.50 am": EUR 12.50, not a time)
            and before not in in_ident
            and not within_date(before)
            and not labelled(before)
        ):
            in_date.add(k)  # "EUR 12 set." stays an amount: a free currency before wins

    paired: dict[int, int] = {}  # number index -> currency index
    taken: set[int] = set()
    # leftmost first: a currency before its number, or a number before its currency; direct
    # neighbours first, then through brackets ("960 (EUR)")
    for brackets in (False, True):
        for i in range(n):
            it = items[i]
            if it.kind == "cur" and is_cur(i) and i not in taken:
                j = seq.next(i, brackets=brackets, nl=1)
                if j is not None and items[j].kind == "p" and items[j].text in _LEFT_JOIN:
                    j = seq.next(j, brackets=brackets, nl=0)
                if (
                    j is not None
                    and items[j].kind == "num"
                    and j not in paired
                    and j not in in_ident
                    and j not in in_date
                    and not followed_by_pct(j)
                ):
                    paired[j] = i
                    taken.add(i)
            elif (
                it.kind == "num"
                and i not in paired
                and not labelled(i)
                and i not in in_ident
                and i not in in_date
                and not followed_by_pct(i)
            ):
                c = right_currency(i, brackets)
                if c is not None and c not in taken:
                    paired[i] = c
                    taken.add(c)

    def gap_currency(i: int) -> tuple[int, int] | None:
        """(currency, mark) when one punctuation mark or symbol alone stands between a currency
        and the number after it, or a symbol between the number and a currency after it."""
        j = seq.prev(i, nl=1)
        if j is not None and items[j].kind == "p" and items[j].text not in BRACKETS:
            k, hops = seq.prev(j, nl=1), 0
            while k is not None and items[k].kind == "p" and hops < 3:  # "EUR ... 960"
                k, hops = seq.prev(k, nl=1), hops + 1
            if is_cur(k) and k is not None:
                return k, j
        j = seq.next(i, nl=1)
        if j is not None and items[j].kind == "p" and items[j].text not in _NOT_A_GAP_AFTER:
            k = seq.next(j, nl=1)
            if is_cur(k) and k is not None:
                if items[j].text == "|":
                    # lead ruling A4: a cell bar ends a token, so "article 4471 | EUR 96.00" is
                    # the article and EUR 96.00; "37.00 | EUR" alone is still one amount
                    after = seq.next(k, nl=0)
                    if after is not None and items[after].kind == "num":
                        return None
                return k, j
        return None

    amounts: list[tuple[int, Money]] = []
    percents: list[tuple[int, Decimal]] = []
    bad: list[tuple[int, str]] = []
    reported: set[int] = set()
    read_spans: list[tuple[int, int]] = []
    reported_spans: list[tuple[int, int]] = []

    def report(i: int, j: int) -> None:
        if i not in reported:
            reported.add(i)
            a, b = min(i, j), max(i, j)
            bad.append((items[a].start, norm[items[a].start : items[b].end]))
            reported_spans.append((items[a].start, items[b].end))

    def other_currency(cur: int, i: int) -> int | None:
        """A second currency token directly beside the one paired with number `i`, on the side
        away from the number ("CAD $960", "960 $ CAD", "$CAD 960"), of another currency."""
        j = seq.prev(cur, brackets=False) if cur < i else seq.next(cur, brackets=False)
        if j is not None and is_cur(j) and j not in taken and items[j].code != items[cur].code:
            return j
        # in brackets or after a slash, on the far side of the amount: "USD 960.00 (CAD)",
        # "$960.00 (CAD)", "960.00 USD/CAD", "960 dollars (CAD)" (lead ruling E4, reader part)
        far = max(cur, i)
        j = seq.next(far, brackets=True)
        slash = j is not None and items[j].kind == "p" and items[j].text == "/"
        if slash and j is not None:
            j = seq.next(j, brackets=True)
        if (
            j is not None
            and is_cur(j)
            and (j not in taken or slash)
            and items[j].code != items[cur].code
        ):
            # c3 (8c46f78 held it): "$960.00 / EUR 880.00", a slash between two currencies
            return j
        return None

    def qualified(cur: int, i: int) -> bool:
        """A generic currency word ("dollars", "pounds", "francs") or a bare "$" with a word that
        qualifies it ("Canadian dollars 960", "960 dollars canadiens", "CA $960"): which
        currency is meant is not read (never USD by default)."""
        c = items[cur]
        if c.text == "$":
            j = seq.prev(cur, brackets=False)
            if j is None or items[j].kind != "word" or items[j].end + 1 != c.start:
                return False
            return bool(re.fullmatch(r"[A-Z]{1,3}", items[j].text)) and items[j].text != "US"
        if not lex.generic_currency_word.fullmatch(c.text):
            return False
        before = seq.prev(cur, brackets=False)
        after = seq.next(cur, brackets=False)
        for j in (before, after):
            if (
                j is not None
                and j != i
                and items[j].kind == "word"
                and QUALIFIER.match(items[j].text)
            ):
                return True
        if before is not None and before != i and items[before].kind == "word":
            w = items[before].text
            start_of_sentence = seq.prev(before) is None or is_boundary(
                items[seq.prev(before)]  # type: ignore[index]
            )
            if w[:1].isupper() and not start_of_sentence and w.lower() not in _NOT_QUALIFIERS:
                return True  # "Mexican dollars", "Jamaican dollars"
        return False

    owner_of: dict[int, int] = {}  # currency index -> the first number paired with it
    for j, c in paired.items():
        owner_of.setdefault(c, j)
    for i in range(n):
        it = items[i]
        if it.kind != "num" or i in in_date:
            continue
        if i in in_ident:
            # an identifier's number beside a currency that has no number of its own
            # ("unit/960 EUR", "x-960 EUR"): which is the amount is not read
            c = right_currency(i) or left_currency(i)
            if c is not None and c not in taken:
                report(i, c)
            continue
        if (  # "€.50", "eur.960": a dot touching a currency and a number cannot be read
            i >= 2
            and items[i - 1].kind == "p"
            and items[i - 1].text == "."
            and items[i - 1].end == it.start
            and items[i - 2].end == items[i - 1].start
            and is_cur(i - 2)
        ):
            report(i - 2, i)
            continue
        nxt = seq.next(i, nl=0)
        lc, rc = left_currency(i), right_currency(i)
        if followed_by_pct(i):
            p = seq.next(i, nl=1)
            if p is None:  # pragma: no cover - followed_by_pct found it
                continue
            value = _percent_value(it.text)
            ambiguous = items[p].text.lower() == "pc"  # percent or pieces: never guessed
            if value is None or ambiguous or (nxt is not None and word(nxt) in lex.multipliers):
                report(i, p)
                continue
            free = [c for c in (lc, rc, paired.get(i)) if c is not None and c not in taken]
            if free or paired.get(i) is not None:
                report(i, p)  # "EUR960%", "EUR 5 %": a currency and a percent at one number
                continue
            percents.append((it.start, value))
            read_spans.append((it.start, it.end))
            continue
        mult = nxt if word(nxt) in lex.multipliers else None
        if mult is not None:
            after = seq.next(mult, nl=1)
            if after is not None and items[after].kind == "p" and items[after].text == ".":
                after = seq.next(after, nl=1)
            if after is not None and word(after) in ("de", "di", "of", "d", "von"):
                after = seq.next(after, nl=0)  # "1 milhão de euros"
            reported.add(mult)
            if lc is not None or rc is not None or is_cur(after):
                report(i, after if is_cur(after) and after is not None else (rc or lc or i))
            continue
        cur = paired.get(i)
        neighbour = cur if cur is not None else (lc if lc is not None else rc)
        if (
            neighbour is None
            and nxt is not None
            and items[nxt].kind == "word"
            and items[nxt].text.lower() in _IN_WORDS.get(lex.code, ())
        ):
            c = seq.next(nxt, brackets=False)
            if c is not None and is_cur(c) and c not in taken:
                report(i, c)  # c4: "960 in EUR": which amount is meant is not read
                continue
        if neighbour is None and nxt is not None and items[nxt].kind == "num":
            c = paired.get(nxt)
            if (
                c is not None
                and c > nxt
                and re.search(r"[.,]\d", items[nxt].text) is not None
                and not labelled(i)
            ):
                report(i, nxt)  # c9: "960 1,150.00 EUR": two numbers before one currency
                continue
        if neighbour is None and nxt is not None and items[nxt].kind == "word":
            # "960 Canadian dollars", "960 kanadische Dollar", "960 CDN$": a qualifying word
            # between the number and a generic currency word or "$": which currency is not read
            c = seq.next(nxt, brackets=False)
            if c is not None and items[c].kind == "word" and not is_cur(c):
                c = seq.next(c, brackets=False)  # "960 New Zealand dollars", "960 Hong Kong $"
            if (
                c is not None
                and is_cur(c)
                and c not in taken
                and (
                    items[c].text == "$"
                    or lex.generic_currency_word.fullmatch(items[c].text)
                    or not items[c].code  # "960 Danish kroner" (c8)
                )
                and (
                    QUALIFIER.match(items[nxt].text)
                    or re.fullmatch(r"[A-Z]{1,3}", items[nxt].text) is not None
                    or (
                        items[nxt].text[:1].isupper()
                        and items[nxt].text.lower() not in _NOT_QUALIFIERS
                    )
                )
            ):
                report(i, c)
                continue
        if neighbour is None:
            gap = gap_currency(i)
            if gap is not None:
                mark = items[gap[1]]
                full_word = bool(re.fullmatch(r"[^\W\d_]{4,}", items[gap[0]].text)) and not (
                    _code_of(items[gap[0]].text)
                )
                if (
                    mark.text == "."
                    and mark.start > items[gap[0]].start
                    and (word(nxt) in lex.unit_words or (full_word and gap[0] < i))
                ):
                    # "Prices are in EUR. 960 cartons ship today.", "We invoice in euros. 12 out
                    # of 15 ...": after a full stop the number starts the next sentence (a code's
                    # dot may abbreviate, so a code needs a count noun after the number)
                    continue
                report(gap[0], i)  # "EUR ,960", "EUR<960", "EUR® 960", "EUR. 960"
            continue
        if not items[neighbour].code:
            report(i, neighbour)  # cents, francs, ¥: which currency cannot be read
            continue
        if neighbour < i and (word(nxt) in lex.time_nouns or _two_word_time(nxt)):
            before = seq.prev(neighbour, nl=0)
            if word(before) in lex.payment_prepositions and not commitment_at(it.start):
                # "payment in USD 30 days after": the number counts days (kind d); never in a
                # sentence with a commitment term ("We refund in EUR 960 days after")
                continue
            report(i, nxt if nxt is not None else i)  # "We refund USD 30 days after"
            continue
        if cur is None:
            owner = owner_of.get(neighbour)  # R7: one lookup, not a scan of `paired`
            complete = (
                owner is not None
                and owner < neighbour < i
                and re.search(r"[.,]\d", items[owner].text) is not None
            )
            if complete and word(nxt) in lex.unit_words:
                continue  # "1,150.00 EUR 12 cartons": a count after a complete amount (kind d)
            if not labelled(i):  # "article 4471 EUR 96.00": the label's number (kind c)
                report(i, neighbour)  # a currency already taken by another number
            continue
        opposite = seq.prev(cur, nl=0) if cur < i else seq.next(cur, nl=0)
        if (
            opposite is not None
            and opposite != i
            and items[opposite].kind == "num"
            and opposite not in in_date
            and opposite not in in_ident
            and re.search(r"[.,]\d", items[i].text) is None
            and re.search(r"[.,]\d", items[opposite].text) is None
        ):
            # "960 EUR 12 cartons": a bare number on each side of one currency (8c46f78 held it)
            report(i, opposite)
            continue
        second = other_currency(cur, i)
        if second is not None:
            report(i, second)  # "CAD $960", "960 $ CAD": two currencies at one number
            continue
        if qualified(cur, i):
            report(i, cur)  # "Canadian dollars 960", "960 dollars canadiens", "CA $960"
            continue
        other_side = right_currency(i) if cur < i else left_currency(i)
        if other_side is not None and other_side != cur and other_side not in taken:
            report(i, other_side)  # "EUR1,150.00EUR", "USD 960 EUR": a currency on both sides
            taken.add(other_side)
            continue
        # letters glued to the number on the side away from the currency ("EUR 96O.00")
        glued = items[i + 1] if cur < i and i + 1 < n else items[i - 1] if cur > i and i else None
        if (
            glued is not None
            and glued.kind == "word"
            and (glued.start == it.end if cur < i else glued.end == it.start)
        ):
            report(i, cur)
            continue
        glue = items[i + 1] if cur < i and i + 1 < n else items[i - 1] if cur > i and i else None
        if glue is not None and glue.kind == "p" and glue.text in (SPLIT, "\u2019"):
            other = i + 2 if cur < i else i - 2
            if 0 <= other < n and items[other].kind == "num":
                report(i, other)  # "EUR 1\u2019150.00", "1\u2009150,00 EUR"
                reported.add(other)
                continue
        # another number directly beside it, on the side away from the currency, with only a
        # blank between ("EUR 960 1 week later", "12 960 EUR"): one amount or two, never read
        far = seq.next(i, brackets=False) if cur < i else seq.prev(i, brackets=False)
        if (
            far is not None
            and items[far].kind == "num"
            and not followed_by_pct(far)
            and far not in in_date
            and far not in in_ident
            and far not in paired
            and not re.search(r"[.,]\d", it.text)  # "EUR 96.00 12 cartons": a complete amount
        ):
            report(i, far)
            reported.add(far)
            continue
        # lead ruling B (M6 gate 3): a range of amounts is no single commitment, so the number on
        # the far side of a range mark or word is reported with it ("EUR 100-200", "100-200 EUR",
        # "EUR 1,150.00-1,200.00"); restored when the money-sentence rule was deleted
        mark = seq.next(i, nl=0) if cur < i else seq.prev(i, nl=0)
        if mark is not None and (
            (items[mark].kind == "p" and items[mark].text in _RANGE_MARKS)
            or word(mark) in lex.amount_range_words
        ):
            other = seq.next(mark, nl=0) if cur < i else seq.prev(mark, nl=0)
            if (
                other is not None
                and items[other].kind == "num"
                and not followed_by_pct(other)
                and other not in in_date
                and other not in in_ident
                and other not in paired
                and word(seq.next(other, nl=0) if cur < i else seq.prev(other, nl=0))
                not in lex.unit_words  # "EUR 96.00 - 5 days later": a count, no range
            ):
                report(i, other)
                reported.add(other)
                continue
        value = _parse(it.text, _decimals(items[cur].code))
        if value is None:
            report(i, cur)
            continue
        try:
            amounts.append((it.start, Money.from_decimal(value, items[cur].code)))
            read_spans.append((it.start, it.end))
        except ValueError:
            report(i, cur)

    def word_run_start(last: int) -> int:
        """The first word of the run of number words and joiners that ends at `last`
        ("five hundred", "trente et un"): the whole run is reported, never valued."""
        start = last
        while True:
            k = seq.prev(start, nl=0)
            if k is not None and items[k].kind == "p" and items[k].text == "-":
                k = seq.prev(k, nl=0)
            if (
                k is not None
                and items[k].kind == "word"
                and (number_word(items[k].text) or items[k].text.lower() in lex.joiners)
            ):
                start = k
                continue
            break
        while items[start].text.lower() in lex.joiners and start < last:
            start = seq.next(start, nl=0) or last
        return start

    # number words beside a currency or percent token
    percent_starts = {start for start, _ in percents}
    for i in range(n):
        it = items[i]
        if not (is_cur(i) or it.kind == "pct"):
            continue
        left = seq.prev(i, nl=0)
        if left in reported:
            continue
        if left is not None and items[left].kind == "word" and number_word(items[left].text):
            # lead ruling 2026-12-22 (b2): number words with a currency are recognised,
            # compounds included ("zehntausend Euro"), and held, never turned into a value
            report(word_run_start(left), i)
            continue
        if (
            i >= 2
            and items[i - 1].kind == "p"
            and items[i - 1].text == "-"
            and items[i - 2].kind == "word"
            and items[i - 2].end == items[i - 1].start
            and items[i - 1].end == it.start
            and number_word(items[i - 2].text)
        ):
            # "a fifty-euro credit", "five-hundred-dollar", "fünf-Prozent"
            report(word_run_start(i - 2), i)
            continue
        if it.kind == "cur" and i in taken:
            continue
        right = seq.next(i, nl=0)
        if right is None or items[right].kind != "word" or not number_word(items[right].text):
            if (
                it.kind == "pct"
                and right is not None
                and items[right].kind == "num"
                and right not in reported
                and items[right].start not in percent_starts
                and (left is None or items[left].kind != "num")
            ):
                report(i, right)  # "percent 5"
            continue
        run_end = right
        while True:
            k = seq.next(run_end, nl=0)
            if k is not None and items[k].kind == "p" and items[k].text == "-":
                k = seq.next(k, nl=0)
            if k is not None and items[k].kind == "word" and number_word(items[k].text):
                run_end = k
                continue
            break
        after = seq.next(run_end, nl=0)
        before = seq.prev(i, nl=0)
        if word(before) in lex.payment_prepositions and word(after) in lex.unit_words:
            continue  # "in EUR one week after"
        if (
            it.kind == "pct"
            and left is not None
            and items[left].start in percent_starts
            and word(after) in lex.unit_words
        ):
            continue  # "a 5 % drei Paletten": the percent is read, the words count pallets
        if (
            right == run_end
            and items[right].text.lower() in lex.articles
            and not is_boundary(items[after] if after is not None else None)  # type: ignore[arg-type]
        ):
            continue  # "payable in EUR due on receipt"
        report(i, run_end)

    # a currency with no number of its own and a number after it beyond a blank line ("refund
    # EUR\n\n37.00"): which number belongs to it cannot be read, so it is reported (R4)
    for i in range(n):
        if is_cur(i) and i not in taken and i not in reported and items[i].code:
            j = seq.next(i, brackets=True, nl=3)
            if (
                j is not None
                and items[j].kind == "num"
                and j not in paired
                and any(items[q].kind == "nl" for q in range(i + 1, j))
            ):
                report(i, j)

    def _beside_number(k: int) -> bool:  # "50 cents", not a lone "cent" (French 100)
        return any(j is not None and items[j].kind == "num" for j in (seq.prev(k), seq.next(k)))

    return Reading(
        amounts=tuple(m for _, m in sorted(amounts, key=lambda x: x[0])),
        percentages=tuple(p for _, p in sorted(percents, key=lambda x: x[0])),
        unreadable=tuple(f for _, f in sorted(bad, key=lambda x: x[0])),
        read_spans=tuple(sorted(read_spans)),
        reported_spans=tuple(sorted(reported_spans)),
        money_spans=tuple(
            (x.start, x.end)
            for k, x in enumerate(items)
            if x.kind == "pct"
            or (
                is_cur(k)
                and (x.code or x.kind != "cur" or not x.text.isalpha() or _beside_number(k))
            )
        ),
        weight_spans=tuple(
            (items[k].start, items[k].end)
            for k in range(n)
            if items[k].kind == "cur" and items[k].pound and weight[k]
        ),
    )


def _decimals(code: str) -> int:
    return minor_units(code)


def amounts_in_text(text: str, *, lang: str) -> list[Money]:
    """Every money amount of `text` read completely, in order of appearance."""
    return list(read_text(text, lang=lang).amounts)


def percentages_in_text(text: str, *, lang: str) -> list[Decimal]:
    """Every percentage of `text` read completely, in order of appearance."""
    return list(read_text(text, lang=lang).percentages)


def unreadable_amounts(text: str, *, lang: str) -> list[str]:
    """The fragments of `text` where a number beside a currency or percent token cannot be read
    completely; each is a finding of its own (`unreadable_amount`), never an amount."""
    return list(read_text(text, lang=lang).unreadable)


def is_currency_word(word: str, *, lang: str) -> bool:
    """A currency token on its own: a code (any case for the common ones, a plural s allowed), a
    sign or a currency word of `lang` ("EUR", "euros", "€")."""
    if word in SIGN_CURRENCIES or _code_of(word) is not None:
        return True
    m = lexicon(lang).currency_phrase.match(word)
    return m is not None and m.end() == len(word)


__all__ = [
    "CASUAL_CODES",
    "SIGNS",
    "Reading",
    "amounts_in_text",
    "is_currency_word",
    "percentages_in_text",
    "read_text",
    "unreadable_amounts",
]
