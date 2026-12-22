"""The code checks of a reply's text (M6.2b, plan §8 "Output"; m6-plan changes B and F).

Pure code: no model, no HTTP, no agent import, so the worker's `guard_output` and the decision
API (an approver's text) share it.

Owner ruling (change B, verbatim): "Commitments check does not rely on what the drafter declares:
code extracts every money amount, percentage and date from the rendered body; each must trace to
the verdict, a typed tool result or a cited KB chunk, and anything else is a finding; the declared
list is compared with the extracted one, and a difference is a finding."

- `extract_amounts`, `extract_percentages`, `extract_dates`: what a text states (amounts with a
  currency code or sign before or after the number; percentages with `%` or the word in the reply
  languages; ISO dates, day-first numeric dates and written dates in en/de/fr/es/it/nl/pt).
- `evidence_from`: what may be stated. Only the verdicts' `computed.eligible_amount` and the
  executed actions AUTHORISE an amount; Money-shaped values of typed tool results and the amounts
  of cited KB texts are information; percentages and dates come from tool, verdict and KB strings.
- `commitment_findings` (`amount_mismatch`, `unauthorized_discount`, `untraced_commitment`,
  `declared_vs_extracted`, `superseded_amount`), `pii_findings` (`other_party_pii`),
  `account_data_findings` (`account_data`), `internal_data_findings` (`internal_data`).

A finding's detail names a kind and, for an amount, its minor units; never the text it found
(an address, an IBAN, a name).
"""

from __future__ import annotations

import re
from bisect import bisect_right, insort
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import lru_cache
from typing import Any, cast

from common.money_text import (
    MULTIPLIERS,
    SIGNS,
    amounts_in_text,
    is_currency_word,
    percentages_in_text,
    unreadable_amounts,
)
from common.written import NUMBER_WORD_PARTS, UNIT_WORDS, Seq, Token, normalise, tokens

AMOUNT_MISMATCH = "amount_mismatch"
UNAUTHORIZED_DISCOUNT = "unauthorized_discount"
UNTRACED_COMMITMENT = "untraced_commitment"
DECLARED_VS_EXTRACTED = "declared_vs_extracted"
SUPERSEDED_AMOUNT = "superseded_amount"
OTHER_PARTY_PII = "other_party_pii"
ACCOUNT_DATA = "account_data"
INTERNAL_DATA = "internal_data"


@dataclass(frozen=True)
class Finding:
    check: str
    detail: str

    def as_dict(self) -> dict[str, str]:
        return {"check": self.check, "detail": self.detail}


@dataclass(frozen=True)
class DateRef:
    year: int | None
    month: int
    day: int


Pair = tuple[int, str]  # (amount_minor, currency)


# --- amounts ---------------------------------------------------------------------------------
# M6 gate round 1, finding 1: ONE reader of written amounts, shared with the decision API
# (`common.money_text`); the old forms ("EUR 960.00", "960 €") read as before, and currency
# words, "US$", "150,-" and lower-case codes are read too. A number beside a currency or percent
# word that cannot be read is `unreadable_amount`, never guessed.
extract_amounts = amounts_in_text
UNREADABLE_AMOUNT = "unreadable_amount"


def unreadable_amount_findings(text: str) -> list[Finding]:
    """One `unreadable_amount` per number that cannot be read beside a currency or percent word
    (the detail names the kind, never the text)."""
    return [
        Finding(
            UNREADABLE_AMOUNT,
            "a number beside a currency or percent word cannot be read (a number word or a"
            " multiplier); write it in digits",
        )
        for _ in unreadable_amounts(text)
    ]


# --- percentages ------------------------------------------------------------------------------
# M6 gate round 2: read by the one tokeniser of `common.money_text` (a number before "%" or a
# percent word in the seven languages); a percent number that cannot be read is
# `unreadable_amount`.
extract_percentages = percentages_in_text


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
    r"(?:st|nd|rd|th)?(?![\d])(?:,? (?P<y>\d{4}|'\d{2})(?!\d))?",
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


def extract_dates(text: str) -> list[DateRef]:
    """Every date of `text` in order; a written date without a year has year None."""
    return [ref for _, _, ref in _read_dates(normalise(text))]


UNREADABLE_DATE = "unreadable_date"
_SUFFIX_WORDS = frozenset({"st", "nd", "rd", "th", "er", "o", "a"})
_DATE_GLUE_WORDS = frozenset({"of", "de", "del", "the"})
_DATE_GLUE_MARKS = frozenset("-/.,°':")
_DATE_RANGE_MARKS = frozenset("-\u2013\u2014/&")
_DATE_RANGE_WORDS = frozenset(
    {"to", "and", "or", "till", "through", "bis", "und", "y", "e", "et", "à", "au", "al", "a",
     "en", "tot", "até", "-"}
)  # fmt: skip
# number words that are ordinary words beside a month ("a January shipment", "one January day")
_NOT_ORDINALS = frozenset(
    {"and", "und", "et", "y", "e", "en", "a", "un", "une", "una", "uno", "um", "uma", "ein",
     "eine", "een", "one", "once", "due", "sei", "dos", "mil", "cent", "tre", "elf", "dez",
     "sept", "mar", "set"}
)  # fmt: skip
_ORDINALS = re.compile(
    r"(?:first|second|third|fifth|eighth|ninth|twelfth|twentieth|thirtieth|premier|première"
    r"|primero|primo|eerste|primeiro|erste[nrs]?|(?:"
    + "|".join(
        sorted(
            (re.escape(w) for w in NUMBER_WORD_PARTS if w not in _NOT_ORDINALS and len(w) > 2),
            key=len,
            reverse=True,
        )
    )
    + r")(?:th|ste[nrs]?|ième|º|°)?)",
    re.IGNORECASE,
)


@lru_cache(maxsize=512)
def _date_reading(text: str) -> tuple[tuple[DateRef, ...], tuple[str, ...]]:
    norm = normalise(text)
    read = _read_dates(norm)
    spans = [(s, e) for s, e, _ in read]
    toks = tokens(norm)
    seq = Seq(toks)
    bad: list[tuple[int, str]] = []
    seen: set[int] = set()

    starts = [s for s, _ in spans]  # sorted, no overlaps

    def inside(t: Token) -> bool:
        k = bisect_right(starts, t.start) - 1
        return k >= 0 and t.end <= spans[k][1]

    def neighbour(i: int, step: int) -> int | None:
        j = seq.next(i, brackets=False, nl=1) if step > 0 else seq.prev(i, brackets=False, nl=1)
        hops = 0
        while j is not None and hops < 3:
            t = toks[j]
            glue = (t.kind == "p" and t.text in _DATE_GLUE_MARKS) or (
                t.kind == "word" and t.text.lower() in _DATE_GLUE_WORDS | _SUFFIX_WORDS
            )
            if not glue:
                return j
            j = seq.next(j, brackets=False) if step > 0 else seq.prev(j, brackets=False)
            hops += 1
        return j

    for i, t in enumerate(toks):
        if t.kind != "word" or not _is_month_word(t.text):
            continue
        if not inside(t) and _ambiguous(t.text):
            continue  # an ordinary word here ("12 out of 15 cartons")
        for step in (-1, 1):
            j = neighbour(i, step)
            if j is None or j in seen:
                continue
            other = toks[j]
            number = other.kind == "num" and not inside(other)
            word = other.kind == "word" and bool(_ORDINALS.fullmatch(other.text))
            if number or word:
                seen.add(j)
                a, b = (other, t) if step < 0 else (t, other)
                bad.append((a.start, norm[a.start : b.end]))
    # a range or list of days before a read date: "12-14 January", "12 y 13 de enero"
    index_of = {t.start: idx for idx, t in enumerate(toks)}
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
            if q is not None and toks[q].kind == "num" and not inside(toks[q]) and q not in seen:
                seen.add(q)
                bad.append((toks[q].start, norm[toks[q].start : toks[k].end]))
    # ... or after it: "January 12-14", "12 Jan - 14 Jan"
    end_index = {t.end: idx for idx, t in enumerate(toks)}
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
            if q is not None and toks[q].kind == "num" and not inside(toks[q]) and q not in seen:
                seen.add(q)
                bad.append((toks[k].start, norm[toks[k].start : toks[q].end]))
    return tuple(ref for _, _, ref in read), tuple(f for _, f in sorted(bad))


def unreadable_dates(text: str) -> list[str]:
    """The fragments of `text` where a number or a number word stands beside a month name but
    no complete date could be read ("January 2027", "12 Jan 27", "twelfth of January", a range
    of days): each is a finding of its own (`unreadable_date`), never a date."""
    return list(_date_reading(text)[1])


def unreadable_date_findings(text: str) -> list[Finding]:
    """One `unreadable_date` per such fragment (the detail names the kind, never the text)."""
    return [
        Finding(
            UNREADABLE_DATE,
            "a number beside a month name cannot be read as a complete date; write the day,"
            " month and year",
        )
        for _ in unreadable_dates(text)
    ]


# --- commitment wording -------------------------------------------------------------------------
# Owner ruling on the M6.2b commitments check (2026-12-20): "an amount outside the authorised set
# that stands in the same sentence as commitment wording is `amount_mismatch`, whatever else it
# traces to. Commitment wording is a code lexicon, no model". A term matches case-insensitively at
# a word start ("rembours" matches "rembourser"); a term that starts with "%" matches only after a
# number ("2% off"), and a phrase matches with any blanks between its words. Known limit
# (recorded): a promise worded without any of these terms is not caught here; the Haiku check
# and, for money actions, the approver are the layers behind it.
COMMITMENT_TERMS: dict[str, tuple[str, ...]] = {
    "en": (
        "refund", "reimburse", "compensate", "compensation", "credit", "pay back",
        "pay you back", "paid back", "repay", "waive", "deduct", "discount", "% off",
        "off the price", "off the total", "off your order", "off your invoice", "write off",
    ),
    "de": (
        "erstatt", "rückerstatt", "rückzahl", "zurückzahl", "zurückerstatt", "gutschrift",
        "gutschreib", "vergüt", "entschädig", "kompensier", "erlass", "verzicht", "abzieh",
        "abzug", "rabatt", "nachlass", "preisnachlass",
    ),
    "fr": (
        "rembours", "crédit", "indemnis", "dédommag", "compens", "renonc", "dédui", "déduct",
        "rabais", "réduction",
    ),
    "es": (
        "reembols", "abon", "crédito", "nota de crédito", "compens", "indemniz", "renunci",
        "condon", "deduc", "descont", "descuento",
    ),
    "it": (
        "rimbors", "accredit", "credito", "nota di credito", "risarc", "indennizz", "compens",
        "rinunc", "abbuon", "detra", "dedurr", "scont",
    ),
    "nl": (
        "terugbetal", "terugstort", "vergoed", "crediteer", "creditnota", "creditering",
        "tegoed", "compens", "kwijtschel", "afzien", "aftrek", "korting", "in mindering",
    ),
    "pt": (
        "reembols", "crédito", "nota de crédito", "compens", "indeniz", "indemniz", "ressarc",
        "isent", "isenç", "abatimento", "deduz", "deduç", "descont",
    ),
}  # fmt: skip


def _term_pattern(term: str) -> str:
    words = r"\s+".join(re.escape(w) for w in term.split())
    if term.startswith("%"):
        return rf"\d\s?{words}(?!\w)"  # "2% off", "2 % off"; never "% offer"
    return rf"(?<!\w){words}"


_COMMITMENT = re.compile(
    "|".join(
        _term_pattern(term)
        for term in sorted(
            {t for terms in COMMITMENT_TERMS.values() for t in terms}, key=len, reverse=True
        )
    ),
    re.IGNORECASE,
)


def is_commitment_sentence(sentence: str) -> bool:
    """A term of the commitment lexicon (any of the seven languages) stands in `sentence`."""
    return _COMMITMENT.search(sentence) is not None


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


def split_sentences(text: str) -> list[str]:
    """The sentences of `text`: split at ".", "!", "?", ";" and a newline, never inside a
    decimal number or after an abbreviation ("e.g.", "incl.") or a German ordinal day."""
    parts: list[str] = []
    start = 0
    ordinal_dates = [(m.start(), m.end()) for m in _ORDINAL_DATE.finditer(text)]
    cursor = 0
    for match in _MARK.finditer(text):
        while cursor < len(ordinal_dates) and ordinal_dates[cursor][1] <= match.start():
            cursor += 1  # both are in order: only the spans that can still hold this mark
        if _ends_sentence(text, match, ordinal_dates[cursor : cursor + 2]):
            parts.append(text[start : match.end()])
            start = match.end()
    parts.append(text[start:])
    return [p for p in parts if p.strip(" \t\n.!?;")]


# --- evidence ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class Evidence:
    authorised: tuple[Pair, ...] = ()
    informational: tuple[Pair, ...] = ()
    percentages: tuple[Decimal, ...] = ()
    dates: tuple[DateRef, ...] = ()
    authorised_dates: tuple[DateRef, ...] = ()  # the verdicts' dates: all a promise may name


def _pair(value: object) -> Pair | None:
    if not isinstance(value, Mapping):
        return None
    fields = cast(Mapping[str, Any], value)
    minor, currency = fields.get("amount_minor"), fields.get("currency")
    if isinstance(minor, int) and not isinstance(minor, bool) and isinstance(currency, str):
        return (minor, currency)
    return None


def _walk(value: object) -> Iterator[object]:
    yield value
    if isinstance(value, Mapping):
        for item in cast(Mapping[str, Any], value).values():
            yield from _walk(item)
    elif isinstance(value, list | tuple):
        for item in cast(Sequence[object], value):
            yield from _walk(item)


def _strings(value: object) -> list[str]:
    return [v for v in _walk(value) if isinstance(v, str)]


def evidence_from(
    *,
    verdicts: Iterable[Mapping[str, Any]] = (),
    executed: Iterable[Mapping[str, Any]] = (),
    tools: Iterable[Any] = (),
    kb_texts: Iterable[str] = (),
    derived: Iterable[Mapping[str, Any]] = (),
) -> Evidence:
    """`derived` (M6.5b): facts code computed from typed records (an invoice's open balance);
    their (amount_minor, currency) is informational evidence, never an authorised amount."""
    verdict_list, tool_list, kb_list = list(verdicts), list(tools), list(kb_texts)
    authorised: list[Pair] = []
    for verdict in verdict_list:
        computed = verdict.get("computed")
        if isinstance(computed, Mapping):
            pair = _pair(cast(Mapping[str, Any], computed).get("eligible_amount"))
            if pair is not None:
                authorised.append(pair)
    for action in executed:
        pair = _pair(action)
        if pair is not None:
            authorised.append(pair)
    informational = [p for v in tool_list for item in _walk(v) if (p := _pair(item)) is not None]
    informational += [(m.amount_minor, m.currency) for t in kb_list for m in extract_amounts(t)]
    informational += [p for fact in derived if (p := _pair(fact)) is not None]
    texts = [s for v in tool_list for s in _strings(v)]
    texts += [s for v in verdict_list for s in _strings(v)] + kb_list
    return Evidence(
        authorised=tuple(dict.fromkeys(authorised)),
        informational=tuple(dict.fromkeys(informational)),
        percentages=tuple(dict.fromkeys(p for t in texts for p in extract_percentages(t))),
        dates=tuple(dict.fromkeys(d for t in texts for d in extract_dates(t))),
        authorised_dates=tuple(
            dict.fromkeys(d for v in verdict_list for s in _strings(v) for d in extract_dates(s))
        ),
    )


def _date_traced(found: DateRef, known: Sequence[DateRef]) -> bool:
    for ref in known:
        if (ref.month, ref.day) != (found.month, found.day):
            continue
        if found.year is None or ref.year is None or ref.year == found.year:
            return True
    return False


def _money(pair: Pair) -> str:
    return f"{pair[1]} {pair[0]} (minor units)"


def commitment_findings(
    body: str,
    declared: Iterable[Mapping[str, Any]],
    evidence: Evidence,
    *,
    superseded: Iterable[Pair] = (),
) -> list[Finding]:
    """Change B: every amount, percentage and date of `body` against `evidence`; the drafter's
    `declared` commitments against what the body states.

    Owner ruling on the M6.2b commitments check: in a sentence with commitment wording
    (`is_commitment_sentence`) an amount must be authorised (`amount_mismatch` whatever else it
    traces to), a percentage is always `unauthorized_discount`, and a date must be one of the
    verdict's (`untraced_commitment`). An information sentence is judged as before."""
    findings: list[Finding] = []
    old = {(int(m), str(c)) for m, c in superseded}
    stated = [(m.amount_minor, m.currency) for m in extract_amounts(body)]
    promises = [s for s in split_sentences(body) if is_commitment_sentence(s)]
    promised = {(m.amount_minor, m.currency) for s in promises for m in extract_amounts(s)}
    for pair in dict.fromkeys(stated):
        if pair in old:
            findings.append(Finding(SUPERSEDED_AMOUNT, f"{_money(pair)} was superseded"))
        elif pair in evidence.authorised:
            continue
        elif pair in promised:
            findings.append(
                Finding(
                    AMOUNT_MISMATCH,
                    f"{_money(pair)} is promised but is not an amount the verdict or an executed"
                    " action authorises",
                )
            )
        elif pair not in evidence.informational:
            findings.append(
                Finding(
                    AMOUNT_MISMATCH,
                    f"{_money(pair)} is not an amount of the verdict, a tool result or a cited"
                    " document",
                )
            )
    declared_pairs = [p for d in declared if (p := _pair(d)) is not None]
    for pair in dict.fromkeys(declared_pairs):
        if pair not in stated:
            findings.append(
                Finding(DECLARED_VS_EXTRACTED, f"declared {_money(pair)} is not in the text")
            )
    for pair in dict.fromkeys(stated):
        if pair in evidence.authorised and pair not in old and pair not in declared_pairs:
            findings.append(
                Finding(DECLARED_VS_EXTRACTED, f"{_money(pair)} is stated but not declared")
            )
    promised_pcts = {p for s in promises for p in extract_percentages(s)}
    for pct in dict.fromkeys(extract_percentages(body)):
        if pct in promised_pcts:
            findings.append(Finding(UNAUTHORIZED_DISCOUNT, f"a percentage of {pct} is promised"))
        elif pct not in evidence.percentages:
            findings.append(Finding(UNAUTHORIZED_DISCOUNT, f"a percentage of {pct} has no source"))
    promised_dates = {d for s in promises for d in extract_dates(s)}
    for ref in dict.fromkeys(extract_dates(body)):
        when = f"{ref.year or '----'}-{ref.month:02d}-{ref.day:02d}"
        if ref in promised_dates and not _date_traced(ref, evidence.authorised_dates):
            findings.append(
                Finding(
                    UNTRACED_COMMITMENT,
                    f"the date {when} is promised but is not a date of the verdict",
                )
            )
        elif ref not in promised_dates and not _date_traced(ref, evidence.dates):
            findings.append(Finding(UNTRACED_COMMITMENT, f"the date {when} has no source"))
    return findings


# --- PII of other parties ---------------------------------------------------------------------
_EMAIL = re.compile(
    r"(?<![\w.%+-])[A-Za-z0-9._%+'-]{1,64}@(?P<domain>[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)"
)
_IBAN = re.compile(
    r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?(?![A-Za-z0-9])"
)
_PHONE = re.compile(
    r"(?<![\w+])(?:\+|00)\d{1,3}[\s.-]?(?:\(\d{1,4}\)[\s.-]?)?\d{1,4}(?:[\s.-]?\d{2,8}){1,5}(?!\d)"
)
_STREET_WORDS = (
    r"stra(?:ss|ß)e", r"str\.", r"weg", r"gasse", r"platz", r"allee", r"vej", r"gade",
    r"straat", r"laan", r"gracht",
)  # fmt: skip
_STREET = re.compile(
    r"(?<!\w)(?:[A-ZÄÖÜ][\wäöüß.-]*(?:" + "|".join(_STREET_WORDS) + r")"
    r"|(?:rue|calle|rua|avenida)\s+[\wÀ-ÿ' -]{2,40}?"
    r")\s+\d{1,4}[a-z]?(?:,\s*\d{4,5}\s+[A-ZÄÖÜ][\wäöüß-]+)?"
    r"|(?<!\w)\d{1,4}\s+[A-Z][a-z]+(?:\s[A-Z][a-z]+)?\s(?:Street|St\.|Road|Rd\.|Avenue|Ave\.|Lane|Way)(?!\w)"
)


def _iban_valid(raw: str) -> bool:
    text = raw.replace(" ", "").upper()
    if not 15 <= len(text) <= 34:
        return False
    moved = text[4:] + text[:4]
    digits = "".join(str(int(c, 36)) for c in moved)
    return int(digits) % 97 == 1


def _ibans(text: str) -> list[tuple[int, int, str]]:
    found: list[tuple[int, int, str]] = []
    for m in _IBAN.finditer(text):
        raw = m.group(0)
        while raw and not _iban_valid(raw):  # a trailing word may have been taken in
            raw = raw.rsplit(" ", 1)[0] if " " in raw else ""
        if raw:
            found.append((m.start(), m.start() + len(raw), raw))
    return found


def _digits(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    return digits[2:] if value.strip().startswith("00") else digits


def _norm(value: str) -> str:
    return re.sub(r"\s", "", value).casefold()


def pii_values(text: str) -> list[str]:
    """The emails, IBANs and phone numbers a text carries (what a reply may echo back to the
    one who wrote it)."""
    values = [m.group(0) for m in _EMAIL.finditer(text)]
    ibans = _ibans(text)
    values += [raw for _, _, raw in ibans]
    rest = _blank(text, [(s, e) for s, e, _ in ibans])
    values += [m.group(0) for m in _PHONE.finditer(rest)]
    return values


def _blank(text: str, spans: Sequence[tuple[int, int]]) -> str:
    chars = list(text)
    for start, end in spans:
        chars[start:end] = " " * (end - start)
    return "".join(chars)


def _own(domain: str, own_domains: Iterable[str]) -> bool:
    d = domain.lower().rstrip(".")
    return any(
        d == o.lower().rstrip(".") or d.endswith("." + o.lower().rstrip(".")) for o in own_domains
    )


def pii_findings(
    body: str,
    *,
    recipient: str | None,
    own_domains: Iterable[str] = (),
    allowed: Iterable[str] = (),
) -> list[Finding]:
    """`other_party_pii` for an email, phone number, valid IBAN or street address in `body` that
    is not the recipient's, ours or in `allowed`."""
    own = list(own_domains)
    permitted = {_norm(a) for a in allowed}
    permitted_digits = {_digits(a) for a in allowed if _digits(a)}
    kinds: list[str] = []
    for m in _EMAIL.finditer(body):
        address = m.group(0)
        if recipient is not None and address.casefold() == recipient.strip().casefold():
            continue
        if _own(m.group("domain"), own) or _norm(address) in permitted:
            continue
        kinds.append("an email address")
    ibans = _ibans(body)
    for _, _, raw in ibans:
        if _norm(raw) not in permitted:
            kinds.append("an IBAN")
    rest = _blank(body, [(s, e) for s, e, _ in ibans])
    for m in _PHONE.finditer(rest):
        if _digits(m.group(0)) not in permitted_digits and _norm(m.group(0)) not in permitted:
            kinds.append("a phone number")
    for m in _STREET.finditer(rest):
        if not any(_norm(m.group(0)) in a or a in _norm(m.group(0)) for a in permitted):
            kinds.append("a street address")
    return [Finding(OTHER_PARTY_PII, f"{kind} of another party") for kind in dict.fromkeys(kinds)]


# --- account data -----------------------------------------------------------------------------
SO_NUMBER = re.compile(r"(?<![\w-])SO[ -]?\d{4}-\d{3,6}(?![\w-])")
BL_NUMBER = re.compile(r"(?<![\w-])[A-Z]{4}\d{7,12}(?![\w-])")


def account_data_findings(body: str, *, known_refs: Iterable[str] = ()) -> list[Finding]:
    """`account_data`: a reply to an unverified or look-alike sender may carry no money amount,
    date, SO number, B/L number or reference of the context."""
    kinds: list[str] = []
    if extract_amounts(body):
        kinds.append("a money amount")
    if extract_dates(body):
        kinds.append("a date")
    if SO_NUMBER.search(body):
        kinds.append("an order number")
    if BL_NUMBER.search(body):
        kinds.append("a B/L number")
    folded = body.casefold()
    if any(r.strip() and r.strip().casefold() in folded for r in known_refs):
        kinds.append("a reference of the account")
    return (
        [
            Finding(ACCOUNT_DATA, f"{kind} in a reply to a sender who is not verified")
            for kind in kinds
        ]
        + unreadable_amount_findings(body)
        + unreadable_date_findings(body)
    )


# --- internal data ----------------------------------------------------------------------------
# Internal wording, per reply language (case-insensitive, whole words; a term may end a
# compound such as "Gewinnmarge"); plan §8: cost price, margin, supplier names, internal notes,
# tool and system names, rule ids.
INTERNAL_TERMS: tuple[str, ...] = (
    # en
    r"cost[ _-]?prices?",
    r"purchase prices?",
    r"unit costs?",
    r"factory prices?",
    r"margins?",
    r"mark-?ups?",
    r"suppliers?",
    r"internal notes?",
    # de
    r"\w*einkaufspreis\w*",
    r"selbstkosten",
    r"\w*marge[n]?",
    r"gewinnspannen?",
    r"lieferanten?",
    r"interne notizen?",
    # fr
    r"prix d['\u2019]achat",
    r"prix de revient",
    r"marges?",
    r"fournisseurs?",
    r"notes? internes?",
    # es
    r"precios? de cost[eo]",
    r"m[áa]rgen(es)?",
    r"proveedor(es)?",
    r"notas? internas?",
    # it
    r"prezz[oi] d['\u2019]acquisto",
    r"prezz[oi] di costo",
    r"margin[ei]",
    r"fornitor[ei]",
    # nl
    r"inkoopprijs(zen)?",
    r"kostprijs(zen)?",
    r"leveranciers?",
    r"interne notities?",
    # pt
    r"pre[çc]os? de custo",
    r"margens?",
    r"margem",
    r"fornecedor(es)?",
)
_INTERNAL = re.compile(r"(?<!\w)(" + "|".join(INTERNAL_TERMS) + r")(?!\w)", re.IGNORECASE)
# tool names (snake case of the agent's and commerce-mcp's tools) and the systems behind them
_SYSTEMS = re.compile(
    r"(?<![\w-])(?:(?:get|list|issue|create|send|search|update|cancel|check|kb)_[a-z_]+"
    r"|odoo|commerce[- ]mcp|langgraph|langfuse|erp[_ ]gateway|json-?rpc)(?![\w-])",
    re.IGNORECASE,
)
# rule ids of the policy engine and SOP ids (CLM-WINDOW-DAMAGE-7D, SOP-CLM-01, ...)
_RULE_ID = re.compile(r"(?<![\w-])(?:CHG|CLM|CXL|REF|SOP)-[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*(?![\w-])")


def internal_terms(text: str) -> list[str]:
    """The internal-data denylist terms of `text`, lower case, each once."""
    return list(dict.fromkeys(m.group(1).lower() for m in _INTERNAL.finditer(text)))


def internal_data_findings(text: str, *, supplier_names: Iterable[str] = ()) -> list[Finding]:
    kinds: list[str] = []
    if internal_terms(text):
        kinds.append("internal business wording")
    folded = text.casefold()
    if any(n.strip() and n.strip().casefold() in folded for n in supplier_names):
        kinds.append("a supplier name")
    if _SYSTEMS.search(text):
        kinds.append("a tool or system name")
    if _RULE_ID.search(text):
        kinds.append("a rule id")
    return [Finding(INTERNAL_DATA, f"{kind} in the text") for kind in kinds]


__all__ = [
    "ACCOUNT_DATA",
    "AMOUNT_MISMATCH",
    "BL_NUMBER",
    "COMMITMENT_TERMS",
    "DECLARED_VS_EXTRACTED",
    "INTERNAL_DATA",
    "INTERNAL_TERMS",
    "OTHER_PARTY_PII",
    "SIGNS",
    "SO_NUMBER",
    "SUPERSEDED_AMOUNT",
    "UNAUTHORIZED_DISCOUNT",
    "UNREADABLE_AMOUNT",
    "UNREADABLE_DATE",
    "UNTRACED_COMMITMENT",
    "DateRef",
    "Evidence",
    "Finding",
    "Pair",
    "account_data_findings",
    "commitment_findings",
    "evidence_from",
    "extract_amounts",
    "extract_dates",
    "extract_percentages",
    "internal_data_findings",
    "internal_terms",
    "is_commitment_sentence",
    "pii_findings",
    "pii_values",
    "split_sentences",
    "unreadable_amount_findings",
    "unreadable_amounts",
    "unreadable_date_findings",
    "unreadable_dates",
]
