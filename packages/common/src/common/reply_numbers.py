"""The reply number check inside the owner's scope (owner ruling 2026-12-22, rule B), and the
evidence of a run it needs.

Purpose: a reply never promises money the policy did not allow. The reply's language is decided by
code; every reader here reads with that language's lists only (`common.lexicon`, rule A).

B1, anywhere in a reply (not here: `guards.output.commitment_findings` in the drafter, the
decision API's amount and percentage checks and `traced_date_findings` for an approver's text):
an amount with a currency, a percentage and a calendar date written with digits are read
completely or held (`unreadable_amount`, `unreadable_date`), and each traces to the verdict, a
typed fact or a cited KB chunk.

B2, in a commitment sentence (`commitment_number_findings`): every number written with digits is
ACCOUNTED FOR, else it is `untraced_number`:
 (a) read by `common.money_text` as an amount or percentage, or reported there;
 (b) part of a date read by `common.written_dates`, a time of day, or beside a month name (the
     date reader's `unreadable_date`);
 (c) an identifier the run holds: a token of letters and digits ("SO-2026-14903", "MSCU1234567")
     or digits after an identifier label of the language ("order 4471", "Nr. 4471"), held by the
     evidence (typed facts, cited chunks, the buyer's text);
 (d) a list marker ("1." or "1)" at the start of a line);
 (e) directly followed by a goods, count or time word of the language ("12 cartons", "5 business
     days"), also as the first number of a range or part of such a count ("5-10 days", "12 of 15
     cartons"), or the number of a weight ("50 pounds" beside "weighs"): a quantity or a
     duration, accounted for, its value NOT checked (rule B3).
A table whose header names money (a currency or an amount word) is a commitment context in each
of its rows: a bare number there is a finding. A list after a commitment line ending in ":" and a
line without a letter beside a commitment line are in the context too (a line break does not hide
an amount).

B3, out of scope of the code check (known limits, plan §8): quantities of goods, durations, counts,
numbers in sentences that are no commitment sentences, number words without a currency, days
written as words. They are left to the Haiku guard and, for actions, to the policy engine and the
approval.

Kept from gate rounds 1 to 3: web addresses (any "label.label" with a letter-only last part,
"//host", link targets, the defanged forms) must be in the evidence or be our own host
(`address_findings`).

The evidence (`ReplyEvidence`) is typed and bound to one message: dates (the verdicts' dates apart:
only they may be promised), identifiers and web addresses. Typed facts are read by field; KB chunks
with their own language; the buyer's text yields identifiers only. It round-trips through JSON as
`reply_drafts.evidence_snapshot`, version 4; another version, shape or message raises ValueError.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
from typing import Any, cast

from common.lexicon import LANGUAGES, Lexicon, lexicon
from common.money_text import is_currency_word, read_text
from common.written import Token, is_commitment_sentence, normalise, tokens
from common.written_dates import (
    DateRef,
    extract_dates,
    read_date_spans,
    sentence_spans,
    split_sentences,
    time_of_day,
    unreadable_dates,
)

UNTRACED_NUMBER = "untraced_number"
UNTRACED_COMMITMENT = "untraced_commitment"
SNAPSHOT_VERSION = 4
_MAX_DIGITS = 18
_KEYS = frozenset(
    {"version", "message_id", "dates", "authorised_dates", "identifiers", "addresses"}
)


# --- findings ----------------------------------------------------------------------------------
@dataclass(frozen=True)
class NumberFinding:
    """One finding of this module; `detail` names the number (it reaches only the redraft and the
    approver), never other text."""

    check: str
    detail: str

    def as_dict(self) -> dict[str, str]:
        return {"check": self.check, "detail": self.detail}


def _untraced(kind: str, text: str) -> NumberFinding:
    if kind in ("identifier", "web_address"):
        article = "an" if kind[0] in "aeiou" else "a"
        what = kind.replace("_", " ")
        return NumberFinding(
            UNTRACED_NUMBER, f"{article} {what} that the evidence of this run does not hold"
        )
    return NumberFinding(
        UNTRACED_NUMBER,
        f"{text[:40]}: a number in a commitment sentence that is no amount, percentage, date,"
        " identifier of this run or quantity",
    )


# --- web addresses (kept from gate round 3, S5) -----------------------------------------------
_DOC_EXT = frozenset({"pdf", "docx", "xlsx", "csv", "jpg", "png"})
_ADDR = re.compile(
    r"(?:(?<![a-z0-9+.-])[a-z][a-z0-9+.-]{0,30}:)?//[^\s<>\"'()\[\]]+"
    r"|\bftp:[^\s<>\"']*"
    r"|(?<![\w@.%+-])[\w-]+(?:\.[\w-]+)*\.(?P<tld>[^\W\d_]{2,})(?![\w@-])(?::\d+)?"
    r"(?:[/?#][^\s<>\"'()\[\]]*)?"
    # an IPv4 host ("185.12.33.4", "185.12.33.4:8080/pay"): an address, never four numbers
    r"|(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\w]|\.\d)"
    r"(?::\d+)?(?:[/?#][^\s<>\"'()\[\]]*)?",
    re.IGNORECASE,
)
_TARGET = re.compile(r"\]\(\s*([^)\s]+)|href\s*=\s*[\"']?([^\"'\s>]+)", re.IGNORECASE)
_DEFANG = re.compile(
    r"\[\.\]|\(\.\)|\[dot\]|\(dot\)|%2e|[\u3002\uff0e\u2024\ufe52]"
    r"|(?<=[a-z0-9]),(?=(?:com|net|org|info|biz|io|de|uk|eu|fr|nl|pt|cn|ch|pl|se|dk|fi"
    r"|example)\b)",  # S5: "harborline,com"
    re.IGNORECASE,
)


def _is_address(m: re.Match[str]) -> bool:
    tld = (m["tld"] or "").lower()
    return not (tld in _DOC_EXT and not re.search(r"[/?#:]", m[0][m.end("tld") - m.start() :]))


def _address(link: str) -> str:
    low = _DEFANG.sub(".", link.lower()).rstrip(".,;:!?)")
    low = re.sub(r"^[a-z][a-z0-9+.-]*:(?://)?|^//", "", low).removeprefix("www.")
    return low.rstrip("/")


def _host(addr: str) -> str:
    return re.split(r"[/?#:]", addr, maxsplit=1)[0]


def _addresses_in(text: str) -> list[str]:
    norm = _DEFANG.sub(".", normalise(text))
    links = [m[0] for m in _ADDR.finditer(norm) if _is_address(m)]
    links += [m[1] or m[2] for m in _TARGET.finditer(text)]  # before tags are stripped
    return links


# --- identifiers -------------------------------------------------------------------------------
# a token of letters and digits, or digit groups joined to letters ("SO-2026-14903", "HL-#12")
_IDENT_RUN = re.compile(r"[\w#/-]+")
_IDENT_CHAIN = re.compile(r"(?<![\w#])[\w#]+(?:[-/][\w#]+)*")


def _idents(text: str) -> Iterator[re.Match[str]]:
    """The identifier tokens of `text`: a chain of letters and digits joined by "-" or "/" whose
    run (up to the next blank) holds a letter and a digit. Linear: each run is scanned once (a
    look-ahead per start was quadratic on "1-1-1-...", S6)."""
    for run in _IDENT_RUN.finditer(text):
        last_letter = last_digit = -1
        for k, c in enumerate(run[0]):
            if c.isdecimal():  # \d
                last_digit = k
            elif c.isalnum():  # \w without \d and "_"
                last_letter = k
        if last_letter < 0 or last_digit < 0:
            continue
        for m in _IDENT_CHAIN.finditer(text, run.start(), run.end()):
            at = m.start() - run.start()
            if last_letter >= at and last_digit >= at:
                yield m


_INT_IDENT = re.compile(r"(?:^|_)(?:id|no|nr|number|ref|version|sku|code)$")
_LABEL_MARKS = frozenset({"#", ":", ".", "(", "[", "°"})
_LIST_LINE = re.compile(r"\s*(?:[-*+\u2022]|\d{1,2}[.)])\s")


def _ident_key(value: str) -> str:
    return value.strip(".,;:!?()[]\"'").lower()


def _labelled_numbers(text: str, lex: Lexicon) -> list[str]:
    """The digit groups directly after an identifier label of the language ("PO 5120")."""
    toks = [t for t in tokens(normalise(text)) if t.kind != "sp"]
    return [
        toks[k].text for k in range(len(toks)) if toks[k].kind == "num" and _labelled(toks, k, lex)
    ]


def _labelled(toks: Sequence[Token], k: int, lex: Lexicon) -> bool:
    """Digits directly after an identifier label ("order 4471", "Nr. 4471", "SKU #12"); after a
    colon they are a value of the label, not an identifier ("Total refund for this order: 318")."""
    j = k - 1
    while j >= 0 and toks[j].kind == "p" and toks[j].text in _LABEL_MARKS:
        if toks[j].text == ":":
            return False
        j -= 1
    if j < 0 or toks[j].kind != "word":
        return False
    w = toks[j].text.lower()
    if w == "n" and j + 1 < k and toks[j + 1].text == "°":
        return True
    if w == "no":
        return j + 1 < k and toks[j + 1].text == "."  # "No. 4471", not "no 960"
    return w in lex.labels


# --- the evidence ------------------------------------------------------------------------------
@dataclass
class ReplyEvidence:
    """What a reply may state beside the amounts (which `guards.output.evidence_from` and the
    decision API trace): dates, identifiers and web addresses, bound to one message."""

    dates: set[DateRef] = field(default_factory=set[DateRef])
    authorised_dates: set[DateRef] = field(default_factory=set[DateRef])
    identifiers: set[str] = field(default_factory=set[str])
    addresses: set[str] = field(default_factory=set[str])
    message_id: str | None = None

    def __repr__(self) -> str:
        n = len(self.dates) + len(self.identifiers) + len(self.addresses)
        return f"ReplyEvidence(<{n} values>)"

    def to_json(self) -> dict[str, Any]:
        def dated(values: set[DateRef]) -> list[list[int | None]]:
            return sorted(([d.year, d.month, d.day] for d in values), key=repr)

        return {
            "version": SNAPSHOT_VERSION,
            "message_id": self.message_id,
            "dates": dated(self.dates),
            "authorised_dates": dated(self.authorised_dates),
            "identifiers": sorted(self.identifiers),
            "addresses": sorted(self.addresses),
        }

    @classmethod
    def from_json(cls, data: object, *, message_id: str | None = None) -> ReplyEvidence:
        """The inverse of `to_json`; another version or shape, or the snapshot of another message,
        raises ValueError (lead ruling L10: an older snapshot is no evidence)."""
        if not isinstance(data, Mapping):
            raise ValueError("not an evidence snapshot")
        d = cast(Mapping[str, Any], data)
        if d.get("version") != SNAPSHOT_VERSION or frozenset(d) != _KEYS:
            raise ValueError("not an evidence snapshot of this version")
        if message_id is not None and d["message_id"] != message_id:
            raise ValueError("the evidence snapshot of another message")
        try:

            def dated(values: object) -> set[DateRef]:
                out: set[DateRef] = set()
                for y, m, day in cast(Sequence[Sequence[Any]], values):
                    year = None if y is None else int(y)
                    out.add(DateRef(year=year, month=int(m), day=int(day)))
                return out

            return cls(
                dates=dated(d["dates"]),
                authorised_dates=dated(d["authorised_dates"]),
                identifiers={str(s) for s in cast(Sequence[object], d["identifiers"])},
                addresses={str(s) for s in cast(Sequence[object], d["addresses"])},
                message_id=None if d["message_id"] is None else str(d["message_id"]),
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("an evidence snapshot of the wrong shape") from exc


def _walk(value: object, key: str = "") -> Iterable[tuple[str, object]]:
    dump = getattr(value, "model_dump", None)
    if callable(dump):  # a tool model as the drafter sees it
        value = dump(mode="json", by_alias=True)
    if isinstance(value, Mapping):
        for k, v in cast(Mapping[str, Any], value).items():
            yield from _walk(v, str(k))
    elif isinstance(value, list | tuple):
        for v in cast(Sequence[object], value):
            yield from _walk(v, key)
    else:
        yield key.lower(), value


# typed facts are read as English: the fields below are written by code (lead ruling 2026-12-22)
FACT_LANGUAGE = "en"
# ALLOW LIST (lead ruling 2026-12-22, as the S and T rulings): the only fields of a typed fact whose
# strings may give a date or a percentage. The typed date fields of the commerce tools (ISO values),
# and of a verdict only the policy's own `reasons`. Every other string (PO and order references,
# notes, customer, contact and product names, the buyer's claim description, a field added later)
# gives identifiers only, never an amount, a percentage or a date.
DATE_FIELDS = frozenset(
    {
        "at",
        "created_at",
        "opened_at",
        "issued_at",
        "etd",
        "eta",
        "due_date",
        "as_of",
        # lead ruling c7 (2026-12-22): the frozen guard eval pair gp-t03 carries `departed_at`;
        # no tool model has it today, a typed ISO departure time if one ever does
        "departed_at",
    }
)
POLICY_TEXT_FIELDS = frozenset({"reasons"})


def fact_texts(value: object, *, verdict: bool) -> list[str]:
    """The strings of a typed fact that may give dates and percentages (`DATE_FIELDS`, and
    `POLICY_TEXT_FIELDS` of a verdict)."""
    allowed = DATE_FIELDS | POLICY_TEXT_FIELDS if verdict else DATE_FIELDS
    texts = [v for key, v in _walk(value) if isinstance(v, str) and key in allowed]
    if verdict:
        texts += _computed_dates(value)
    return texts


# a value of a verdict's `computed` that is, as a whole, an ISO date or timestamp
# ("2026-12-21", "2026-12-21T10:00:00Z"); never a date inside a longer string, because computed
# values can come from facts (lead ruling 2026-12-22)
_ISO_VALUE = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:?\d{2})?)?"
)


def _computed_dates(verdict: object) -> list[str]:
    dump = getattr(verdict, "model_dump", None)
    if callable(dump):
        verdict = dump(mode="json", by_alias=True)
    if not isinstance(verdict, Mapping):
        return []
    computed = cast(Mapping[str, Any], verdict).get("computed")
    out: list[str] = []
    for _key, v in _walk(computed):
        if not isinstance(v, str) or not _ISO_VALUE.fullmatch(v.strip()):
            continue
        try:
            datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
        except ValueError:
            continue
        out.append(v.strip()[:10])
    return out


def _add_fact(ev: ReplyEvidence, value: object, *, authorises_dates: bool) -> None:
    lex = lexicon(FACT_LANGUAGE)
    for key, v in _walk(value):
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, int):
            if _INT_IDENT.search(key) and 0 <= v < 10**_MAX_DIGITS:
                ev.identifiers.add(str(v))
            continue
        if not isinstance(v, str):
            continue
        low = v.strip().lower()
        if len(low) <= 64 and " " not in low and any(c.isdigit() for c in low):
            ev.identifiers.add(_ident_key(low))
        ev.identifiers.update(_ident_key(m[0]) for m in _idents(v) if len(m[0]) <= 64)
        ev.identifiers.update(_labelled_numbers(v, lex))
    for text in fact_texts(value, verdict=authorises_dates):
        # web addresses only from the allowed fields, like dates: a PO reference, a note or a
        # not-found reference typed by the buyer never makes an address safe to repeat
        ev.addresses.update(_address(a) for a in _addresses_in(text))
        dates = extract_dates(text, lang=FACT_LANGUAGE)
        ev.dates.update(dates)
        if authorises_dates:
            ev.authorised_dates.update(dates)


def _add_text(ev: ReplyEvidence, text: str, lang: str) -> None:
    """A cited or retrieved KB chunk, read with its own language."""
    ev.dates.update(extract_dates(text, lang=lang))
    ev.identifiers.update(_ident_key(m[0]) for m in _idents(text) if len(m[0]) <= 64)
    ev.identifiers.update(_labelled_numbers(text, lexicon(lang)))
    ev.addresses.update(_address(a) for a in _addresses_in(text))


def _add_buyer_text(ev: ReplyEvidence, text: str, lang: str) -> None:
    """The buyer's message: identifiers only (rule L4: it never authorises an amount, a
    percentage or a date)."""
    ev.identifiers.update(
        _ident_key(m[0])
        for m in _idents(text)
        if len(m[0]) <= 64 and not _BUYER_UNIT_LIKE.fullmatch(m[0])
    )
    if lang in LANGUAGES:
        ev.identifiers.update(_labelled_numbers(text, lexicon(lang)))


# a token of the buyer's that is a number with a unit or a short period code, not a reference
# ("5k", "48h", "10x", "500net", "KW3", "Q1", "w3", ruling A3): no identifier, so "We will
# refund 5k." is never accounted by the buyer's own words
_BUYER_UNIT_LIKE = re.compile(r"\d+[^\W\d_]+|[^\W\d_]{1,2}\d{1,2}")


def reply_evidence_from(
    *,
    verdicts: Iterable[object] = (),
    facts: Iterable[object] = (),
    kb: Iterable[tuple[str, str]] = (),
    buyer_texts: Iterable[str] = (),
    lang: str,
    message_id: str | None = None,
) -> ReplyEvidence:
    """The evidence of a run: `verdicts` (their dates are the only ones a reply may promise),
    typed `facts` (tool results, executed actions, derived facts), `kb` as (text, language of its
    document) and the buyer's texts, read with the reply language `lang`. A language without a
    lexicon reads no labels in the buyer's texts (the evidence stays buildable; every check of a
    text in that language holds it, rule L2)."""
    ev = ReplyEvidence(message_id=message_id)
    for verdict in verdicts:
        _add_fact(ev, verdict, authorises_dates=True)
    for fact in facts:
        _add_fact(ev, fact, authorises_dates=False)
    for text, kb_lang in kb:
        _add_text(ev, text, kb_lang)
    for text in buyer_texts:
        _add_buyer_text(ev, text, lang)
    return ev


# --- B2: numbers in a commitment sentence -------------------------------------------------------
_DELIMITER_ROW = re.compile(
    r"\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*|\s*\|\s*:?-{3,}:?\s*\|\s*"
)


def _table_rows(lines: list[str]) -> set[int]:
    """The lines of a table: a line that starts with "|", and every line with a "|" in a block
    of such lines that holds a delimiter row ("--- | ---"; GFM allows rows without the outer
    bars, "Item | Refund")."""
    rows = {q for q, line in enumerate(lines) if line.lstrip().startswith("|")}
    q = 0
    while q < len(lines):
        if "|" not in lines[q]:
            q += 1
            continue
        m = q
        while m < len(lines) and "|" in lines[m]:
            m += 1
        if any(_DELIMITER_ROW.fullmatch(lines[r]) for r in range(q, m)):
            rows.update(range(q, m))
        q = m
    return rows


def _clauses_joined(line: str, lang: str) -> list[tuple[int, int]]:
    """The sentences of `line`, with a ";" joining its two sides (lead reading M2: "We agreed the
    refund; 500 will be sent." is one commitment sentence)."""
    spans: list[tuple[int, int]] = []
    for a, b in sentence_spans(line, lang=lang):
        if spans and line[spans[-1][0] : spans[-1][1]].rstrip().endswith(";"):
            spans[-1] = (spans[-1][0], b)
        else:
            spans.append((a, b))
    return spans


def _units(norm: str, lang: str) -> list[tuple[int, int, bool]]:
    """(start, end, is a table row) of every unit: table and list lines whole, other lines by
    sentence."""
    out: list[tuple[int, int, bool]] = []
    pos = 0
    lines = norm.split("\n")
    rows = _table_rows(lines)
    for q, line in enumerate(lines):
        end = pos + len(line)
        if line.strip():
            if q in rows:
                out.append((pos, end, True))
            elif _LIST_LINE.match(line):  # a list line is one unit ("1. EUR 96.00")
                out.append((pos, end, False))
            else:
                out.extend((pos + a, pos + b, False) for a, b in _clauses_joined(line, lang))
        pos = end + 1
    return out


def _has_letter(text: str) -> bool:
    return re.search(r"[^\W\d_]", text) is not None


def _money_header(row: str, lex: Lexicon, money_in_row: bool) -> bool:
    words = {w.lower() for w in re.findall(r"[^\W\d_]+", row)}
    return money_in_row or bool(words & lex.amount_nouns)


def _line_numbers(norm: str, starts: Sequence[int]) -> list[int]:
    """How many newlines come before each start (one pass over the text, then a search)."""
    newlines = [m.start() for m in re.finditer("\n", norm)]
    return [bisect_left(newlines, s) for s in starts]


def _contexts(
    norm: str, units: list[tuple[int, int, bool]], money_spans: list[tuple[int, int]], lang: str
) -> list[bool]:
    lex = lexicon(lang)
    money_starts = [s for s, _ in money_spans]

    def has_money(s: int, e: int) -> bool:
        k = bisect_left(money_starts, s)
        return k < len(money_starts) and money_starts[k] < e

    own = [is_commitment_sentence(norm[s:e], lang=lang) for s, e, _ in units]
    ctx = list(own)
    line_of = _line_numbers(norm, [s for s, _, _ in units])
    # a table: consecutive table rows; in context when a row commits or its header names money
    k = 0
    while k < len(units):
        if units[k][2]:
            m = k
            while m < len(units) and units[m][2] and line_of[m] - line_of[k] == m - k:
                m += 1
            s, e, _ = units[k]
            if any(own[k:m]) or _money_header(norm[s:e], lex, has_money(s, e)):
                for q in range(k, m):
                    ctx[q] = True
            k = m
        else:
            k += 1
    # a list line, or the next line, after a commitment line ending in ":"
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
    # a unit without a letter takes the context of its neighbours
    for k, (s, e, _) in enumerate(units):
        near = (k > 0 and own[k - 1]) or (k + 1 < len(units) and own[k + 1])
        if not ctx[k] and near and not _has_letter(norm[s:e]):
            ctx[k] = True
    return ctx


class _Spans:
    def __init__(self, spans: Iterable[tuple[int, int]]) -> None:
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

    def within(self, a: int, b: int) -> bool:
        k = bisect_right(self.starts, a) - 1
        return k >= 0 and b <= self.spans[k][1]


def commitment_number_findings(
    text: str, evidence: ReplyEvidence, *, lang: str
) -> list[NumberFinding]:
    """B2: the digit numbers of `text`'s commitment sentences that are accounted for by none of
    (a) to (e) of the module docstring, one `untraced_number` each, in order."""
    lex = lexicon(lang)
    norm = normalise(text)
    units = _units(norm, lang)
    if not units:
        return []
    reading = read_text(text, lang=lang)
    ctx = _contexts(norm, units, sorted(reading.money_spans), lang)
    if not any(ctx):
        return []
    toks = [t for t in tokens(norm) if t.kind != "sp"]
    tok_starts = [t.start for t in toks]
    read = _Spans(reading.read_spans)
    reported = _Spans(reading.reported_spans)
    weights = _Spans(reading.weight_spans)
    dates = _Spans(read_date_spans(norm, lang=lang))
    times = _Spans(m.span() for m in time_of_day(lang).finditer(norm))
    idents = list(_idents(norm))
    ident_spans = _Spans(m.span() for m in idents)
    ident_at = {m.span(): m[0] for m in idents}
    line_starts = [0, *(m.end() for m in re.finditer(r"\n", norm))]
    out: list[NumberFinding] = []

    def low(k: int) -> str:
        return toks[k].text.lower() if 0 <= k < len(toks) and toks[k].kind == "word" else ""

    def unit_at(k: int) -> bool:
        """A goods, count or time word of the language at `k`, not followed by an amount word, a
        currency or a commitment term ("960 order credit", "960 day rate", "5 cartons worth" are
        money, no count)."""
        w = low(k)
        last = k
        if w in lex.two_word_time_nouns and low(k + 1) in lex.two_word_time_nouns[w]:
            last = k + 1
        elif w not in lex.unit_words:
            return False
        j = last + 1
        if j < len(toks) and toks[j].kind == "p" and toks[j].text in _DASHES:
            j += 1
        after = low(j)
        return not (
            after in lex.amount_nouns
            or (after and is_currency_word(after, lang=lang))
            or (after and is_commitment_sentence(after, lang=lang))
            or (j < len(toks) and toks[j].kind == "sign")
        )

    def describing(k: int) -> bool:
        """One plain word between a number and its goods word ("2 damaged cartons"): no
        currency, amount, commitment, range, part, payment or article word of the language."""
        if not (0 <= k < len(toks)) or toks[k].kind != "word":
            return False
        w = low(k)
        return not (
            w in lex.amount_nouns
            or w in lex.amount_range_words
            or w in lex.part_words
            or w in lex.payment_prepositions
            or w in lex.articles
            or w in lex.multipliers
            or w in lex.unit_words
            or is_currency_word(toks[k].text, lang=lang)
            or is_commitment_sentence(w, lang=lang)
        )

    def counted(k: int) -> bool:
        """The number at `k` counts the word after it, opens a range of counts ("5-10 days",
        "5 to 10 business days") or is a part of one ("12 of 15 cartons"); a range or part only
        from the smaller number to the larger ("960 of 3 orders" is none)."""
        t = toks[k]
        if unit_at(k + 1) or weights.within(t.start, t.end):
            return True
        if describing(k + 1) and low(k + 2) in lex.count_nouns and unit_at(k + 2):
            return True  # "2 damaged cartons"; never a time word ("72 this week")
        nxt = k + 1
        if nxt >= len(toks):
            return False
        link = toks[nxt].text.lower() if toks[nxt].kind in ("word", "p") else ""
        m = nxt + 1
        if link == "out" and low(m) == "of":
            link, m = "of", m + 1
        if not (link in lex.amount_range_words or link in lex.part_words or link in _DASHES):
            return False
        if not (m < len(toks) and toks[m].kind == "num" and unit_at(m + 1)):
            return False
        low_end, high_end = _count_value(t.text), _count_value(toks[m].text)
        return low_end is not None and high_end is not None and low_end <= high_end

    def list_marker(k: int) -> bool:
        t = toks[k]
        line_start = line_starts[bisect_right(line_starts, t.start) - 1]
        before = norm[line_start : t.start]
        after = toks[k + 1].text if k + 1 < len(toks) else ""
        return not before.strip(" *_") and after in (".", ")") and len(t.text) <= 2

    def held_identifier(t: Token) -> tuple[bool, bool]:
        """(is an identifier, the run holds it)."""
        k = bisect_right(ident_spans.starts, t.start) - 1
        if k >= 0 and t.end <= ident_spans.spans[k][1]:
            value = ident_at[ident_spans.spans[k]]
            return True, _ident_key(value) in evidence.identifiers
        return False, False

    for (start, end, _), in_context in zip(units, ctx, strict=True):
        if not in_context:
            continue
        k = bisect_left(tok_starts, start)
        while k < len(toks) and toks[k].start < end:
            t = toks[k]
            if t.kind != "num":
                k += 1
                continue
            if (
                read.within(t.start, t.end)
                or reported.overlaps(t.start, t.end)
                or dates.within(t.start, t.end)
                or times.within(t.start, t.end)
                or _beside_month(toks, k, lex)
            ):
                k += 1
                continue
            is_ident, held = held_identifier(t)
            if is_ident:
                if not held:
                    out.append(_untraced("identifier", t.text))
                k += 1
                continue
            if _labelled(toks, k, lex):
                if t.text.lower() not in evidence.identifiers:
                    out.append(_untraced("identifier", t.text))
                k += 1
                continue
            if list_marker(k) or counted(k):
                k += 1
                continue
            out.append(_untraced("number", t.text))
            k += 1
    return list(dict.fromkeys(out))


_DASHES = frozenset({"-", "\u2013", "\u2014"})


def _count_value(raw: str) -> int | None:
    """The value of a count written with digits ("12", "1,200"), or None."""
    digits = re.sub(r"(?<=\d)[,.'](?=\d{3}(?!\d))", "", raw)
    return int(digits) if digits.isdigit() and len(digits) <= _MAX_DIGITS else None


def _beside_month(toks: Sequence[Token], k: int, lex: Lexicon) -> bool:
    """A month name of the language next to token `k`, or one mark or glue word away (the date
    reader's `unreadable_date` covers that number)."""
    for j in (k - 1, k + 1, k - 2, k + 2):
        if not (0 <= j < len(toks) and toks[j].kind == "word"):
            continue
        if toks[j].text.lower() not in lex.month_of:
            continue
        between = toks[(j + k) // 2]
        if abs(j - k) == 1 or between.kind == "p" or between.text.lower() in lex.date_glue:
            return True
    return False


# --- B1 for an approver's text: dates -----------------------------------------------------------
def _date_traced(found: DateRef, known: Iterable[DateRef]) -> bool:
    for ref in known:
        if (ref.month, ref.day) != (found.month, found.day):
            continue
        if found.year is None or ref.year is None or ref.year == found.year:
            return True
    return False


def traced_date_findings(text: str, evidence: ReplyEvidence, *, lang: str) -> list[NumberFinding]:
    """B1 for a text no drafter wrote (the decision API): every complete date of `text` traces to
    the run's evidence; one in a commitment sentence to a date of the verdict
    (`untraced_commitment`, the same details as `guards.output.commitment_findings`)."""
    promised = {
        d
        for s in split_sentences(text, lang=lang)
        if is_commitment_sentence(s, lang=lang)
        for d in extract_dates(s, lang=lang)
    }
    out: list[NumberFinding] = []
    for ref in dict.fromkeys(extract_dates(text, lang=lang)):
        when = f"{ref.year or '----'}-{ref.month:02d}-{ref.day:02d}"
        if ref in promised and not _date_traced(ref, evidence.authorised_dates):
            out.append(
                NumberFinding(
                    UNTRACED_COMMITMENT,
                    f"the date {when} is promised but is not a date of the verdict",
                )
            )
        elif ref not in promised and not _date_traced(ref, evidence.dates):
            out.append(NumberFinding(UNTRACED_COMMITMENT, f"the date {when} has no source"))
    return out


# --- web addresses ------------------------------------------------------------------------------
def address_findings(
    text: str, evidence: ReplyEvidence, *, own_domains: Iterable[str] = ()
) -> list[NumberFinding]:
    """Every web address of `text` the evidence does not hold and that is not our own host."""
    own = {d.lower() for d in own_domains}
    out: list[NumberFinding] = []
    for link in _addresses_in(text):
        addr = _address(link)
        if addr not in evidence.addresses and _host(addr) not in own:
            out.append(_untraced("web_address", link))
    return list(dict.fromkeys(out))


# lead reading M1 of the owner's scope ruling: bank details stay held, in the form the number rule
# held them before and no further: a token with a digit directly after an account, BIC/SWIFT,
# BLZ or IBAN label of the reply's language (a colon, "#" or "number" / "no." between), unless
# the evidence holds it. An IBAN itself is also the PII check's (`guards.output`).
_BANK_LABELS_GLOBAL = ("iban", "bic", "swift")
_BANK_LABELS: dict[str, tuple[str, ...]] = {
    "en": ("account number", "account no", "account"),
    "de": ("kontonummer", "konto-nr", "konto", "blz"),
    "fr": ("numéro de compte", "compte"),
    "es": ("número de cuenta", "cuenta"),
    "it": ("numero di conto", "conto"),
    "nl": ("rekeningnummer", "rekening"),
    "pt": ("número de conta", "conta"),
}


@cache
def _bank_label(lang: str) -> re.Pattern[str]:
    words = sorted((*_BANK_LABELS.get(lang, ()), *_BANK_LABELS_GLOBAL), key=len, reverse=True)
    alt = "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in words)
    return re.compile(
        rf"(?<![^\W\d_])(?:{alt})\.?(?:\s*(?:#|:|no\.?|nr\.?|number))?\s*:?\s*"
        r"(?P<value>(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{3,34})(?![A-Za-z0-9])",
        re.IGNORECASE,
    )


def bank_detail_findings(text: str, evidence: ReplyEvidence, *, lang: str) -> list[NumberFinding]:
    """A bank detail (see `_BANK_LABELS`) that the evidence of the run does not hold."""
    norm = normalise(text)
    out = [
        NumberFinding(UNTRACED_NUMBER, "a bank detail that the evidence of this run does not hold")
        for m in _bank_label(lang).finditer(norm)
        if _ident_key(m["value"]) not in evidence.identifiers
    ]
    return out[:1]


def in_scope_numbers(text: str, *, lang: str) -> bool:
    """Whether `text` has anything the checks need evidence for (L10: a text without a valid
    snapshot is refused when it has one): an amount, a percentage or a date, a fragment the
    readers report, a web address, or a number in a commitment sentence that only evidence can
    account for (a quantity, a duration or a list marker needs none: "Refunds follow within 5
    days.")."""
    reading = read_text(text, lang=lang)
    if reading.amounts or reading.percentages or reading.unreadable:
        return True
    if extract_dates(text, lang=lang) or unreadable_dates(text, lang=lang):
        return True
    if _addresses_in(text) or bank_detail_findings(text, ReplyEvidence(), lang=lang):
        return True
    return bool(commitment_number_findings(text, ReplyEvidence(), lang=lang))


__all__ = [
    "DATE_FIELDS",
    "FACT_LANGUAGE",
    "POLICY_TEXT_FIELDS",
    "SNAPSHOT_VERSION",
    "UNTRACED_COMMITMENT",
    "UNTRACED_NUMBER",
    "NumberFinding",
    "ReplyEvidence",
    "address_findings",
    "bank_detail_findings",
    "commitment_number_findings",
    "fact_texts",
    "in_scope_numbers",
    "reply_evidence_from",
    "traced_date_findings",
]
