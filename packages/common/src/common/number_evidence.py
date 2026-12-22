"""Every number in a reply comes from the evidence of the run (M6 gate round 3, evidence rule;
lead rulings E1 to E8 and R1 to R8, 2026-12-22).

The evidence is what the drafter was given and code holds: the verdicts, the typed tool results,
the executed actions, the knowledge-base chunks, the facts code derived and, untrusted, the
buyer's message. `number_evidence_from` turns it into a `NumberEvidence`: values typed by code
and the short context strings rule R1 needs, never a document text. It round-trips through JSON
(`to_json` / `from_json`) for `reply_drafts.evidence_snapshot`, which the decision API reads.

`untraced_numbers(text, evidence)` checks every digit group and number word of a model-written
(or approver-written) text by value and by kind. Amounts and percentages read with their token,
and dates read completely, are compared by the existing trace checks and are skipped here.
- time of day ("14:00"): verbatim in a trusted text;
- day and month ("12/01", "12.01."): an evidence date in either order, year or not; a range of
  two evidence numbers ("5-10") or the same shape in a trusted text ("30/70") is no date;
- day ordinal ("15th"): the day of an evidence date;
- identifier (letters with digits, or digit groups joined by - / # _ . :): the same chain in the
  evidence; the buyer's message counts;
- decimal without a currency: the same token in a trusted text as no money value (an HS code);
  otherwise a finding (`money_value_without_currency` when it equals an evidence money value);
- whole number, typed by the noun after it (a range and up to two words may stand between):
  before a time noun an evidence duration of the same length and unit, in every sentence (R2);
  before a goods or measure noun an evidence quantity of that kind (the buyer's count with its
  noun only in a sentence without a commitment term); with no noun, in a money sentence its own
  words verbatim in a trusted text ("Net 30", "+49 40 1234567"; R1), outside money sentences any
  evidence number; a year an evidence year; a digit string the typed evidence holds as an
  identifier (a SKU);
- number words two to twelve (R3, R3a): before a time noun as R2; in a money sentence before a
  goods noun as R2, and a finding when no word follows ("We will refund twelve."); words that are
  ordinary words too ("due", "once", "un") only directly before a goods or time noun ("entro due
  settimane"); above twelve the value must be an evidence number; fraction and multiple words
  ("half", "twice", "Drittel") in a money sentence are findings;
- a currency token outside every read amount with a number-shaped word beside it ("zehntausend
  Euro"), a word built on a percent stem ("zehnprozentigen"), and two currencies in one unit where
  one is only "$" or "dollars" are findings.
A money sentence has a commitment term or an amount word. List markers ("1." at a line start,
"Step 2:" at a sentence start) are recognised by position. Cost: linear in the text.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from itertools import pairwise
from typing import Any, cast

from common.money_text import read_text
from common.number_words import number_word_value
from common.written import (
    AMBIGUOUS_NUMBER_WORDS,
    AMOUNT_NOUNS,
    COUNT_NOUNS,
    Token,
    is_commitment_sentence,
    normalise,
    tokens,
)
from common.written_dates import (
    TIME_OF_DAY,
    extract_dates,
    read_date_spans,
    sentence_spans,
    unreadable_dates,
)

UNTRACED_NUMBER = "untraced_number"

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
_UNITS = {
    "day": "day days tag tage tagen werktag werktage werktagen arbeitstag arbeitstage arbeitstagen "
    "jour jours día días dia dias giorno giorni dag dagen werkdag werkdagen",
    "week": "week weeks woche wochen semaine semaines semana semanas settimana settimane weken",
    "month": "month months monat monate monaten mois mes meses mese mesi maand maanden mês",
    "year": "year years jahr jahre jahren ans année années año años anno anni jaar jaren ano anos",
    "hour": "hour hours stunde stunden heure heures hora horas ora ore uur uren",
    "minute": "minute minutes minuten minuto minutos minuti",
}
TIME_UNIT: dict[str, str] = {w: u for u, ws in _UNITS.items() for w in ws.split()}
_TWO_WORD_DAY = frozenset({"business", "working", "calendar"})
MEASURE_NOUNS = frozenset(
    {"kg", "kgs", "lb", "lbs", "cbm", "teu", "feu", "tonne", "tonnes", "kilos", "kilo", "cm", "km"}
)
_RANGE = frozenset(
    {"-", "\u2013", "\u2014", "to", "bis", "à", "a", "al", "tot", "até", "au", "and", "und", "et",
     "y", "e", "en", "or", "oder", "ou", "o", "of"}
)  # fmt: skip
_JOINERS = frozenset({"and", "und", "et", "y", "e", "en"})
_FIELD_DURATION = ("day", "week", "month", "year", "hour", "minute")
_FIELD_GOODS = re.compile(
    r"qty|quantit|packages|pieces|cartons|units|pallets|count|missing|delivered", re.IGNORECASE
)
_CHAIN_MARKS = "-/#_.:"
_FRACTIONS = re.compile(
    r"(?<![^\W\d_])(?:half|halves|third|thirds|quarter|quarters|double|twice|triple|thrice|"
    r"hälfte|haelfte|halb|halbe|halben|drittel|viertel|doppelt|doppelte|doppelten|dreifach|"
    r"moitié|moitie|tiers|quart|"
    r"mitad|medio|media|tercio|cuarto|doble|"
    r"metà|meta|mezzo|terzo|quarto|doppio|triplo|"
    r"helft|halve|derde|kwart|dubbel|dubbele|driedubbel|"
    r"metade|meio|terço|terco|dobro|"
    r"(?:a|an|half|one|two|three|four|five|six|ten)\s+dozens?|dozens\s+of|"
    r"dutzend|douzaine|docena|dozzina|dozijn|dúzia|duzia)(?![^\W\d_]|-)",
    re.IGNORECASE,
)
_NUMBER_SHAPED = re.compile(
    r"(?:tausend|hundert|zehn|zig|ßig|mille|mila|cento|cents|cent|cientos|ciento|cien|mil|duizend|"
    r"honderd|tien|tig|zentos|centos|hundred|thousand|teen|ty)$|^(?:zwei|drei|vier|fünf|sechs|"
    r"sieben|acht|neun|zehn|dieci|venti|trenta|quaranta|cinquanta|vijf|zes|zeven|negen)\w{3,}",
    re.IGNORECASE,
)
_GOODS_COMMITMENT = re.compile(  # ruling c: a promise about goods is a commitment too
    r"(?<![^\W\d_])(?:replac\w*|resend\w*|re-?ship\w*|ersetz\w*|ersatz\w*|nachliefer\w*|"
    r"remplac\w*|réexpédi\w*|reemplaz\w*|reenví\w*|reenvi\w*|sostitu\w*|rispedi\w*|"
    r"vervang\w*|substitu\w*|reenvia\w*)",
    re.IGNORECASE,
)
_PERCENT_STEM = re.compile(r"prozent|percent|pourcent|porcent|procent|percento", re.IGNORECASE)
# the shapes of guards.output's PII checks (an e-mail address, a bank account)
_EMAIL = re.compile(r"(?<![\w.%+-])[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
# top-level domains a bare domain is recognised by (a file name such as "invoice.pdf" is none)
TLDS = (
    "com", "net", "org", "info", "biz", "io", "co", "app", "dev", "shop", "store", "online",
    "eu", "de", "fr", "es", "it", "nl", "pt", "be", "at", "ch", "uk", "dk", "se", "no", "fi",
    "pl", "cz", "us", "ca", "au", "nz", "cn", "jp", "in", "br", "example", "test",
)  # fmt: skip
# a web address: a scheme, "www.", or a domain with a path ("evil.example/pay"); an e-mail
# address is not one (its domain follows "@")
_WEB = re.compile(
    r"(?:https?://|www\.)[^\s<>()\[\]\"']+"
    r"|(?<![\w@.-])[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}/[^\s<>()\[\]\"']*"
    r"|(?<![\w@.-])[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:" + "|".join(TLDS) + r")(?::\d+)?(?![\w-])",
    re.IGNORECASE,
)


def _address(link: str) -> str:
    """A web address as compared: lower case, no scheme, no "www.", no trailing mark or slash."""
    low = link.lower().rstrip(".,;:!?")
    low = re.sub(r"^https?://", "", low)
    low = low.removeprefix("www.")
    return low.rstrip("/")


_IBAN = re.compile(
    r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?(?![A-Za-z0-9])"
)
_NUMERIC_DATE = re.compile(r"(?:0?[1-9]|1[0-2])[./-](?:0?[1-9]|1[0-2])[./-]\d{2,4}")
_ISO_TIME = re.compile(r"T(\d\d:\d\d)(?::\d\d)?")
_SHORT = 64  # the longest typed string kept whole as an identifier
_PCT_FIELD = re.compile(r"percent|pct|_rate$", re.IGNORECASE)

Kind = tuple[str, str]  # (duration|goods|measure, unit)


_VERSION = 1
_SETS = (
    "money", "percentages", "dates", "numbers", "typed", "idents", "contexts",
    "buyer_numbers", "buyer_typed", "buyer_idents", "addresses",
)  # fmt: skip


class NumberEvidence:
    """The values of a run's evidence, typed by code (module docstring). Built with `add_facts`
    (typed tool, verdict, action and derived JSON), `add_text` (a trusted text: a policy, a KB
    chunk) and `add_buyer_text` (the buyer's message, untrusted). Its contents are never printed:
    `repr` names only the number of values."""

    def __init__(self) -> None:
        self.money: set[tuple[int, str]] = set()
        self.percentages: set[str] = set()
        self.dates: set[tuple[int | None, int, int]] = set()
        self.numbers: set[int] = set()
        self.typed: set[tuple[int, str, str]] = set()
        self.idents: set[str] = set()
        self.contexts: set[str] = set()
        self.buyer_numbers: set[int] = set()
        self.buyer_typed: set[tuple[int, str, str]] = set()
        self.buyer_idents: set[str] = set()
        # web addresses of trusted facts and texts (never the buyer's): lead ruling 2026-12-22
        self.addresses: set[str] = set()

    # -- what it holds --
    @property
    def years(self) -> frozenset[int]:
        return frozenset(y for y, _, _ in self.dates if y is not None)

    def money_majors(self) -> frozenset[Decimal]:
        return frozenset(Decimal(m) / 100 for m, _ in self.money)

    def __repr__(self) -> str:
        return f"NumberEvidence(<{sum(len(getattr(self, k)) for k in _SETS)} values>)"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        return isinstance(other, NumberEvidence) and self.to_json() == other.to_json()

    __hash__ = None  # type: ignore[assignment]  # mutable

    # -- building --
    def add_facts(self, value: object) -> NumberEvidence:
        """Typed JSON: money from `*_minor` fields with the nearest currency, percentages from
        fields named for one, whole numbers typed by their field name (a duration unit in the name,
        or a goods quantity), strings as trusted texts (short ones with a digit also as
        identifiers)."""
        self._value(value, None, "")
        return self

    def add_text(self, text: str) -> NumberEvidence:
        """A trusted text: amounts, percentages, dates, typed whole numbers, identifier chains,
        and the short context strings of its numbers (R1); never the text itself."""
        norm = normalise(text)
        reading = read_text(text)
        self.money |= {(m.amount_minor, m.currency) for m in reading.amounts}
        self.percentages |= {_pct(p) for p in reading.percentages}
        self.dates |= {(d.year, d.month, d.day) for d in extract_dates(text)}
        skip = _Spans([*reading.read_spans, *read_date_spans(norm)])
        toks = _toks(norm)
        self.addresses |= {_address(m[0]) for m in _WEB.finditer(norm)}
        self.contexts |= {m[1] for m in _ISO_TIME.finditer(text)}
        self.contexts |= {m[0] for m in TIME_OF_DAY.finditer(norm)}
        for i, j in _chains(toks):
            part = toks[i:j]
            if not any(t.kind == "num" for t in part):
                continue
            chain = norm[part[0].start : part[-1].end].lower()
            if _is_identifier(part):
                self.idents.add(chain)
                continue
            first = part[0]
            if skip.covers(first.start, first.end):
                continue
            if re.search(r"[.,]\d", chain):
                self.idents.add(chain)  # a decimal outside an amount: an HS code, a version
            elif first.text.isdigit():
                n = int(first.text)
                self.numbers.add(n)
                kind = noun_after(toks, i)
                if kind is not None:
                    self.typed.add((n, *kind))
            self.contexts.update(_context_pairs(norm, toks, i))
        for q, t in enumerate(toks):
            low = t.text.lower()
            if t.kind != "word" or low in COUNT_NOUNS:
                continue
            value = number_word_value(low)
            if value is None:
                continue
            kind = noun_after(toks, q)
            if kind is not None:
                self.numbers.add(value)
                self.typed.add((value, *kind))
            self.contexts.update(_context_pairs(norm, toks, q))
        return self

    def add_buyer_text(self, text: str) -> NumberEvidence:
        """The buyer's message, untrusted: the numbers and identifiers a reply may repeat, and
        goods counts with their noun (ruling c); never an amount, percentage, date, duration or
        context string (R1)."""
        norm = normalise(text)
        toks = _toks(norm)
        for i, j in _chains(toks):
            part = toks[i:j]
            if not any(t.kind == "num" for t in part):
                continue
            if _is_identifier(part):
                self.buyer_idents.add(norm[part[0].start : part[-1].end].lower())
            elif part[0].text.isdigit():
                n = int(part[0].text)
                self.buyer_numbers.add(n)
                kind = noun_after(toks, i)
                if kind is not None and kind[0] != "duration":
                    self.buyer_typed.add((n, *kind))
        return self

    def _value(self, value: object, currency: str | None, key: str) -> None:
        if isinstance(value, Mapping):
            fields = cast(Mapping[str, Any], value)
            own = fields.get("currency")
            cur = own if isinstance(own, str) else currency
            for k, v in fields.items():
                if isinstance(v, bool):
                    continue
                if isinstance(v, int) and str(k).endswith("_minor"):
                    if cur:
                        self.money.add((v, cur))
                    continue
                self._value(v, cur, str(k))
        elif isinstance(value, list | tuple):
            for v in cast(Sequence[object], value):
                self._value(v, currency, key)
        elif isinstance(value, bool) or value is None:
            return
        elif isinstance(value, int | float | Decimal) and _PCT_FIELD.search(key):
            self.percentages.add(_pct(Decimal(str(value))))
        elif isinstance(value, int):
            self.numbers.add(value)
            low = key.lower()
            unit = next((u for u in _FIELD_DURATION if u in low), None)
            if unit is not None:
                self.typed.add((value, "duration", unit))
            elif _FIELD_GOODS.search(low):
                self.typed.add((value, "goods", ""))
        elif isinstance(value, str):
            short = value.strip()
            if len(short) <= _SHORT and any(c.isdigit() for c in short):
                self.idents.add(short.lower())
            self.add_text(value)

    # -- the snapshot --
    def to_json(self) -> dict[str, Any]:
        def triples(xs: set[tuple[int, str, str]]) -> list[list[Any]]:
            return [list(x) for x in sorted(xs)]

        return {
            "version": _VERSION,
            "money": [list(x) for x in sorted(self.money)],
            "percentages": sorted(self.percentages),
            "dates": [list(x) for x in sorted(self.dates, key=lambda d: (d[0] or 0, d[1], d[2]))],
            "numbers": sorted(self.numbers),
            "typed": triples(self.typed),
            "idents": sorted(self.idents),
            "contexts": sorted(self.contexts),
            "buyer_numbers": sorted(self.buyer_numbers),
            "buyer_typed": triples(self.buyer_typed),
            "buyer_idents": sorted(self.buyer_idents),
            "addresses": sorted(self.addresses),
        }

    @classmethod
    def from_json(cls, data: object) -> NumberEvidence:
        """The inverse of `to_json`; anything else (another version, a missing or unknown key, a
        value of the wrong shape) raises `ValueError`, so a reader fails closed."""
        if not isinstance(data, Mapping):
            raise ValueError("not an evidence snapshot")
        data = cast(Mapping[str, Any], data)
        if data.get("version") != _VERSION:
            raise ValueError("not an evidence snapshot of this version")
        if set(data) != {"version", *_SETS}:
            raise ValueError("an evidence snapshot with other keys")
        try:
            ev = cls()
            ev.money = {(_int(m), _str(c)) for m, c in data["money"]}
            ev.percentages = {_str(p) for p in data["percentages"]}
            ev.dates = {
                (None if y is None else _int(y), _int(m), _int(d)) for y, m, d in data["dates"]
            }
            ev.numbers = {_int(n) for n in data["numbers"]}
            ev.typed = {(_int(n), _str(k), _str(u)) for n, k, u in data["typed"]}
            ev.idents = {_str(s) for s in data["idents"]}
            ev.contexts = {_str(s) for s in data["contexts"]}
            ev.buyer_numbers = {_int(n) for n in data["buyer_numbers"]}
            ev.buyer_typed = {(_int(n), _str(k), _str(u)) for n, k, u in data["buyer_typed"]}
            ev.buyer_idents = {_str(s) for s in data["buyer_idents"]}
            ev.addresses = {_str(s) for s in data["addresses"]}
        except (TypeError, ValueError) as exc:
            raise ValueError("an evidence snapshot of the wrong shape") from exc
        return ev


def _int(x: object) -> int:
    if isinstance(x, bool) or not isinstance(x, int):
        raise ValueError("not an integer")
    return x


def _str(x: object) -> str:
    if not isinstance(x, str):
        raise ValueError("not a string")
    return x


def _pct(p: Decimal) -> str:
    return format(p.normalize(), "f")


# --- token helpers -------------------------------------------------------------------------------
def _toks(norm: str) -> list[Token]:
    return [t for t in tokens(norm) if t.kind != "sp"]


def _low(toks: Sequence[Token], k: int) -> str:
    return toks[k].text.lower() if 0 <= k < len(toks) and toks[k].kind == "word" else ""


# the word "goods" itself is a goods noun (R2: "two damaged goods" counts goods)
_GOODS_NOUNS = frozenset(
    {"goods", "ware", "waren", "marchandise", "marchandises", "mercancía", "mercancías",
     "mercancia", "mercancias", "merce", "merci", "goederen", "mercadoria", "mercadorias"}
)  # fmt: skip


# the partitive words directly after a number ("3 of the 12", "3 von den 12", "3 des 12")
_PARTITIVES = frozenset(
    {"of", "von", "der", "de", "des", "du", "di", "dei", "degli", "delle", "della", "del", "van",
     "das", "dos", "da", "do", "unter", "entre", "tra", "fra", "among"}
)  # fmt: skip


def noun_after(toks: Sequence[Token], k: int) -> Kind | None:
    """The kind of the noun the number at token `k` counts: a time noun (`duration` and its unit)
    or a goods or measure noun, after an optional range ("5 to 10", "3-5") and up to two other
    words ("3 damaged cartons", "5 business days")."""
    j = k + 1
    if j + 1 < len(toks) and toks[j].text.lower() in _RANGE and toks[j + 1].kind == "num":
        j += 2
    elif j < len(toks) and toks[j].text.lower() in _PARTITIVES:
        # lead ruling B2: a partitive directly after the number ("3 of the 12 cartons", "3 von
        # den 12 Kartons"): the noun of the number inside counts for it too (that number is
        # checked on its own)
        q = j + 1
        while q < len(toks) and toks[q].kind == "word" and toks[q].text.lower() in _FUNCTION_WORDS:
            q += 1
        if q < len(toks) and toks[q].kind == "num":
            return noun_after(toks, q)
        return None
    skipped = 0
    while j < len(toks) and toks[j].kind == "word" and skipped <= 2:
        w = toks[j].text.lower()
        if w in _FUNCTION_WORDS:
            return None  # lead ruling B2: "7 the damaged goods", "two and damaged goods"
        if w in _TWO_WORD_DAY and _low(toks, j + 1) in ("day", "days"):
            return ("duration", "day")
        if w in TIME_UNIT:
            return ("duration", TIME_UNIT[w])
        if w in MEASURE_NOUNS:
            return ("measure", w)
        if w in COUNT_NOUNS or w in _GOODS_NOUNS:
            return ("goods", "")
        if number_word_value(w) is not None:
            return None
        skipped += 1
        j += 1
    return None


def _noun_directly_after(toks: Sequence[Token], k: int) -> bool:
    w = _low(toks, k + 1)
    return bool(w) and (
        w in COUNT_NOUNS or w in TIME_UNIT or w in MEASURE_NOUNS or w in _TWO_WORD_DAY
    )


def _chains(toks: Sequence[Token]) -> list[tuple[int, int]]:
    """Token ranges [i, j) glued with no blank (words, numbers and - / # _ . : between them);
    trailing marks belong to no chain. Linear: every token is looked at once."""
    out: list[tuple[int, int]] = []
    i = 0
    while i < len(toks):
        j = i + 1
        while (
            j < len(toks)
            and toks[j].start == toks[j - 1].end
            and (
                toks[j].kind in ("word", "num")
                or (toks[j].kind == "p" and toks[j].text in _CHAIN_MARKS)
            )
            and (
                toks[j - 1].kind in ("word", "num")
                or (toks[j - 1].kind == "p" and toks[j - 1].text in _CHAIN_MARKS)
            )
        ):
            j += 1
        end = j
        while j - 1 > i and toks[j - 1].kind == "p":
            j -= 1
        out.append((i, j))
        i = end
    return out


def _is_identifier(part: Sequence[Token]) -> bool:
    return any(t.kind == "word" for t in part) or sum(t.kind == "num" for t in part) > 1


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _context_pairs(norm: str, toks: Sequence[Token], q: int) -> list[str]:
    t = toks[q]
    pairs: list[str] = []
    if q > 0 and toks[q - 1].kind in ("word", "num", "p") and toks[q - 1].text not in ".,;:!?":
        pairs.append(_squash(norm[toks[q - 1].start : t.end]))
    if q + 1 < len(toks) and toks[q + 1].kind in ("word", "num"):
        pairs.append(_squash(norm[t.start : toks[q + 1].end]))
    return pairs


class _Spans:
    """Sorted spans with a running maximum of their ends: covers / overlaps in log time."""

    def __init__(self, spans: Iterable[tuple[int, int]]) -> None:
        self.spans = sorted(spans)
        self.starts = [s for s, _ in self.spans]
        self.max_end: list[int] = []
        top = -1
        for _, e in self.spans:
            top = max(top, e)
            self.max_end.append(top)

    def covers(self, a: int, b: int) -> bool:
        k = bisect_right(self.starts, a) - 1
        return k >= 0 and self.max_end[k] >= b

    def overlaps(self, a: int, b: int) -> bool:
        k = bisect_left(self.starts, b) - 1
        return k >= 0 and self.max_end[k] > a


# --- the evidence of a run ---------------------------------------------------------------------
def number_evidence_from(
    *,
    facts: Iterable[object] = (),
    kb_texts: Iterable[str] = (),
    buyer_texts: Iterable[str] = (),
) -> NumberEvidence:
    """The `NumberEvidence` of a run: its typed facts (verdicts, tool results, executed actions,
    derived facts), its KB chunks and the buyer's message."""
    ev = NumberEvidence()
    for item in facts:
        ev.add_facts(item)
    for text in kb_texts:
        ev.add_text(text)
    for text in buyer_texts:
        ev.add_buyer_text(text)
    return ev


# --- the check ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class Untraced:
    """One number of a text that the evidence does not hold: `kind` names what was written and
    `text` is the written number (a number in a reply is no secret; the detail names it so an
    approver can find it)."""

    kind: str
    text: str
    check: str = UNTRACED_NUMBER
    # what a specific check would name the same number by (lead ruling A7): ("amount", minor,
    # currency), ("percentage", "5"), ("unreadable",); not part of the comparison
    key: tuple[object, ...] = field(default=(), compare=False, repr=False)

    @property
    def detail(self) -> str:
        """The kind, and the written number so an approver can find it; an identifier is named by
        its kind only (it may be another party's data)."""
        kind = self.kind.replace("_", " ")
        if self.kind in ("identifier", "web_address"):
            return f"an {kind} that the evidence of this run does not hold"
        return f"{self.text[:40]}: a {kind} that the evidence of this run does not hold"


def _units(norm: str) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    pos = 0
    for line in norm.split("\n"):
        if line.strip():
            if "|" in line:  # a table row is one unit (lead ruling A2)
                out.append((pos, pos + len(line)))
            else:
                out.extend((pos + a, pos + b) for a, b in sentence_spans(line))
        pos += len(line) + 1
    return out


# an HTML link's target ('href="..."', "href='...'", href=...)
_HREF = re.compile(r"""href\s*=\s*["']?([^"'\s>]+)""", re.IGNORECASE)


def _defang(text: str) -> str:
    """A defanged address made whole again: "hxxp://" is "http://", "[.]" and "(.)" are "."."""
    out = re.sub(r"hxxp", "http", text, flags=re.IGNORECASE)
    return re.sub(r"\[\.\]|\(\.\)|\[dot\]", ".", out, flags=re.IGNORECASE)


def _table_cells(
    norm: str, units: Sequence[tuple[int, int]]
) -> dict[int, tuple[list[str], list[tuple[int, int]]]]:
    """Per table row unit: the header cells of its table and the row's cell spans. A table is a
    run of lines with a cell bar ("|") of which there are two or more, or a line that starts
    with one; its first line is the header."""
    lines: list[tuple[int, int]] = []
    pos = 0
    for line in norm.split("\n"):
        lines.append((pos, pos + len(line)))
        pos += len(line) + 1

    def cells(a: int, b: int) -> list[tuple[int, int]]:
        line = norm[a:b]
        bars = [k for k, ch in enumerate(line) if ch == "|"]
        edges = [-1, *bars, len(line)]
        out = [(a + x + 1, a + y) for x, y in pairwise(edges)]
        if line.lstrip().startswith("|"):
            out = out[1:]
        if line.rstrip().endswith("|"):
            out = out[:-1]
        return out

    starts = {a: q for q, (a, _) in enumerate(units)}
    result: dict[int, tuple[list[str], list[tuple[int, int]]]] = {}
    k = 0
    while k < len(lines):
        if "|" not in norm[slice(*lines[k])]:
            k += 1
            continue
        m = k
        while m < len(lines) and "|" in norm[slice(*lines[m])]:
            m += 1
        if m - k >= 2 or norm[slice(*lines[k])].lstrip().startswith("|"):
            header = [norm[a:b] for a, b in cells(*lines[k])]
            for a, b in lines[k:m]:
                q = starts.get(a)
                if q is not None:
                    result[q] = (header, cells(a, b))
        k = m
    return result


def _decimal(text: str) -> Decimal | None:
    t = text
    if "," in t and "." in t:
        if t.rfind(".") > t.rfind(","):
            t = t.replace(",", "")
        else:
            t = t.replace(".", "").replace(",", ".")
    elif "," in t:
        head, _, tail = t.rpartition(",")
        t = head.replace(",", "") + "." + tail if len(tail) != 3 else t.replace(",", "")
    try:
        return Decimal(t)
    except InvalidOperation:
        return None


_BARE_DOLLAR = re.compile(r"(?<![A-Za-z])\$|dollars?(?![^\W\d_])", re.IGNORECASE)
# lead rulings R3a and A3: the closed classes of the seven reply languages (prepositions,
# conjunctions, articles and determiners, pronouns, auxiliaries and modals); a number word in a
# money sentence before one of them, or before the end of the clause, counts nothing
_CLOSED_CLASSES = {
    "en": """about above across after against along among around as at before behind below
        beneath beside besides between beyond but by despite down during except for from in
        inside into like near of off on onto out outside over past per since than through
        throughout till to toward towards under underneath unlike until up upon via with within
        without and or nor so yet if because although though while whereas unless whether once
        when where then also either neither both the a an this that these those each every
        some any no all another other such what which who whom whose i me my mine we us our
        ours you your yours he him his she her hers it its they them their theirs myself
        ourselves yourself yourselves himself herself itself themselves one will shall would
        should can could may might must have has had having be been being is are was were am
        do does did done not""",
    "de": """ab an auf aus außer bei bis durch entgegen entlang für gegen gegenüber hinter in
        innerhalb mit nach neben ohne seit trotz über um unter von vor während wegen zu zwischen
        binnen per pro statt anstatt und oder aber sondern denn doch sowie als wie wenn weil dass
        ob obwohl falls damit bevor nachdem sobald solange während der die das den dem des ein
        eine einen einem einer eines kein keine keinen keinem keiner dieser diese dieses diesen
        diesem jener jene jedes jede jeden jedem jeder alle ich mich mir mein meine meinen
        meinem meiner wir uns unser unsere unseren unserem unserer du dich dir dein deine ihr
        euch euer eure er ihn ihm sein seine seinen seinem seiner sie ihnen ihre ihren ihrem
        ihrer es sich man werden wird wurde wurden worden haben hat hatte hatten habe sind ist
        war waren sein bin bist seid kann können konnte konnten muss müssen soll sollen sollte
        darf dürfen will wollen möchte möchten nicht zum zur im am ins beim vom""",
    "fr": """à après avant avec chez contre dans de depuis derrière dès devant durant en entre
        envers hors jusque jusqu malgré par parmi pendant pour sans selon sous sur vers via et
        ou mais donc or ni car que qu quand si comme lorsque puisque quoique le la les l un une
        des du au aux ce cet cette ces chaque tout toute tous toutes aucun aucune je j me m moi
        mon ma mes nous notre nos tu te toi ton ta tes vous votre vos il elle ils elles lui leur
        leurs eux se s son sa ses on y être est sont était étaient sera seront été avoir ai a as
        avons avez ont avait avaient aura auront eu va vont allons allez peut peuvent pouvons
        pouvez doit doivent devons devez ne pas""",
    "es": """a ante bajo con contra de desde durante en entre hacia hasta mediante para por
        según sin sobre tras vía y e o u pero sino ni que porque aunque si cuando como mientras
        pues el la los las lo un una unos unas al del este esta estos estas ese esa esos esas
        cada todo toda todos todas ningún ninguna yo me mí mi mis nosotros nosotras nos nuestro
        nuestra nuestros nuestras tú te ti tu tus usted ustedes él ella ellos ellas le les se su
        sus ser es son era eran será serán sido estar está están estaba haber he ha han hemos
        había habían habrá va van vamos puede pueden podemos debe deben debemos no""",
    "it": """a ad al allo alla ai agli alle da dal dallo dalla dai dagli dalle di del dello
        della dei degli delle in nel nello nella nei negli nelle con su sul sullo sulla sui
        sugli sulle per tra fra entro oltre senza verso durante dopo prima presso tramite e ed o
        od ma però perché che se quando come mentre né il lo la i gli le l un uno una questo
        questa questi queste quel quella quei quelle ogni ciascun ciascuna tutto tutta tutti
        tutte nessun nessuna io mi me mio mia miei mie noi ci nostro nostra nostri nostre tu ti
        te tuo tua voi vi vostro vostra lui lei loro gli si suo sua suoi sue essere è sono era
        erano sarà saranno stato stata avere ho hai ha abbiamo avete hanno aveva avranno va
        vanno può possono possiamo deve devono dobbiamo non""",
    "nl": """aan achter binnen bij boven buiten door langs met na naar naast om onder op over
        per sinds te tegen tot tussen uit van via voor zonder en of maar want dus noch dat als
        omdat hoewel wanneer terwijl indien de het een deze dit die dat elk elke ieder iedere
        alle geen ik me mij mijn wij we ons onze jij je jou jouw jullie u uw hij hem zijn zij
        ze haar hen hun het zich is zijn was waren wordt worden werd werden zal zullen zou
        zouden heb hebt heeft hebben had hadden kan kunnen kon moet moeten mag mogen wil willen
        niet""",
    "pt": """a ante após até com contra de desde em entre para perante por sem sob sobre trás
        via ao aos à às do da dos das no na nos nas pelo pela pelos pelas num numa e ou mas
        porém nem que porque embora se quando como enquanto pois o os as um uma uns umas este
        esta estes estas esse essa esses essas cada todo toda todos todas nenhum nenhuma eu me
        mim meu minha meus minhas nós nos nosso nossa nossos nossas tu te ti teu tua você vocês
        ele ela eles elas lhe lhes se seu sua seus suas ser é são era eram será serão sido
        estar está estão estava ter tenho tem temos têm tinha terá vai vão vamos pode podem
        podemos deve devem devemos não""",
}
_FUNCTION_WORDS = frozenset(w for ws in _CLOSED_CLASSES.values() for w in ws.split())
_NOT_A_NOUN = _FUNCTION_WORDS

# the words that place a bare year in time (lead ruling on the year rule, 2026-12-22)
_YEAR_WORDS = frozenset(
    {"in", "im", "en", "nel", "em", "since", "until", "year", "seit", "jahr", "depuis", "année",
     "desde", "año", "dal", "anno", "sinds", "jaar", "ano", "fiscal", "fy", "dans"}
)  # fmt: skip
# lead ruling A5: a whole number written in groups of three ("1,150", "1 150", "1.150")
_GROUPED = re.compile(r"\d{1,3}(?:([,. ])\d{3})(?:\1\d{3})*")


@lru_cache(maxsize=256)
def _currency_code(token: str) -> str | None:
    """The ISO code of a currency token ("CAD", "$", "euros"), as the money reader reads it."""
    for probe in (f"{token} 1.00", f"1.00 {token}"):
        amounts = read_text(probe).amounts
        if len(amounts) == 1:
            return amounts[0].currency
    return None


class _Check:
    def __init__(
        self, text: str, evidence: NumberEvidence, own_domains: Iterable[str] = ()
    ) -> None:
        self.ev = evidence
        # our own domains, bare (no path): the PII check's own domains are no other party's
        self.own = {d.lower().strip() for d in own_domains}
        self.extra_links: list[str] = []
        self.norm = normalise(text)
        self.reading = read_text(text)
        self.read = _Spans(self.reading.read_spans)
        self.reported = _Spans(self.reading.reported_spans)
        self.dates = _Spans(read_date_spans(self.norm))
        self.money_tokens = _Spans(self.reading.money_spans)
        # e-mail addresses and bank accounts are the PII checks' (guards.output); a web address
        # must be one of the evidence's (`web_address`), and then its digits are part of it
        self.links = [(m.start(), m.end(), _address(m[0])) for m in _WEB.finditer(self.norm)]
        # lead ruling A1: an HTML link's target (read before markup is removed) and a defanged
        # form ("hxxp://", "evil[.]example") are addresses too; they exempt no digit
        seen = {link for _, _, link in self.links}
        for raw in (
            *_HREF.findall(text),
            *_WEB.findall(_defang(text)),
            *_WEB.findall(_defang(self.norm)),
        ):
            link = _address(raw)
            if link not in seen:
                seen.add(link)
                self.extra_links.append(link)
        self.other = _Spans(
            [
                *((m.start(), m.end()) for rx in (_EMAIL, _IBAN) for m in rx.finditer(self.norm)),
                *((a, b) for a, b, link in self.links if link in evidence.addresses),
            ]
        )
        self.toks = _toks(self.norm)
        # the fragments the unreadable-date check reports (A7: that check names their numbers)
        spans: list[tuple[int, int]] = []
        start = 0
        for frag in unreadable_dates(self.norm):
            at = self.norm.find(frag, start)
            if at >= 0:
                spans.append((at, at + len(frag)))
                start = at
        self.bad_dates = _Spans(spans)
        self.units = _units(self.norm)
        self.table = _table_cells(self.norm, self.units)
        self.unit_starts = [a for a, _ in self.units]
        self.unit_kind: dict[int, tuple[bool, bool]] = {}
        self.majors = evidence.money_majors()
        self.out: list[Untraced] = []

    def unit_index(self, pos: int) -> int:
        return bisect_right(self.unit_starts, pos) - 1

    def _kind(self, pos: int) -> tuple[bool, bool]:
        """(money sentence, commitment term) of the unit at `pos`, computed once per unit."""
        q = self.unit_index(pos)
        if q not in self.unit_kind:
            unit = self.norm[self.units[q][0] : self.units[q][1]] if q >= 0 else ""
            commitment = is_commitment_sentence(unit) or _GOODS_COMMITMENT.search(unit) is not None
            a, b = self.units[q] if q >= 0 else (0, 0)
            money = (
                commitment
                or AMOUNT_WORDS.search(unit) is not None
                or self.read.overlaps(a, b)  # an amount the reader read (lead ruling A3)
            )
            self.unit_kind[q] = (money, commitment)
        return self.unit_kind[q]

    def money_unit(self, pos: int) -> bool:
        if self._kind(pos)[0]:
            return True
        # lead ruling A2: in a table, the header cell of the number's column counts as well
        cells = self.table.get(self.unit_index(pos))
        if cells is None:
            return False
        header, spans = cells
        col = next((c for c, (a, b) in enumerate(spans) if a <= pos < b), None)
        return (
            col is not None and col < len(header) and AMOUNT_WORDS.search(header[col]) is not None
        )

    def commitment_unit(self, pos: int) -> bool:
        return self._kind(pos)[1]

    def in_context(self, q: int) -> bool:
        return any(p in self.ev.contexts for p in _context_pairs(self.norm, self.toks, q))

    def whole(self, n: int, q: int, written: str, pos: int) -> None:
        """R1 and R2 for a whole number (or a number word before a noun) at token `q`."""
        ev, kind = self.ev, noun_after(self.toks, q)
        if kind is not None and kind[0] == "duration":
            if (n, *kind) not in ev.typed:
                self.out.append(Untraced("duration", f"{written} {kind[1]}"))
            return
        if kind is not None:
            buyer_ok = not self.commitment_unit(pos) and (n, *kind) in ev.buyer_typed
            if (n, *kind) not in ev.typed and not buyer_ok:
                self.out.append(Untraced(f"{kind[0]}_count", written))
            return
        if self.in_context(q):
            return
        if self.money_unit(pos):
            self.out.append(Untraced("bare_number_in_a_money_sentence", written))
        elif n in ev.numbers or n in ev.buyer_numbers:
            return
        elif Decimal(n) in self.majors:
            self.out.append(Untraced("money_value_without_currency", written))
        else:
            self.out.append(Untraced("number", written))

    def list_marker(self, i: int, j: int) -> bool:
        """E2, by position: "1." at the start of a line, "Step 2:" at the start of a sentence."""
        toks, norm = self.toks, self.norm
        part = toks[i:j]
        if len(part) != 1 or not part[0].text.isdigit():
            return False
        a, b = part[0].start, part[0].end
        nxt = toks[j] if j < len(toks) else None
        head = norm[:a].rstrip(" *_#>-")
        if (
            (not head or head.endswith("\n"))
            and nxt is not None
            and nxt.text in ".)"
            and nxt.start == b
        ):
            return True
        prev = toks[i - 1] if i > 0 else None
        if prev is None or prev.kind != "word" or nxt is None or nxt.text != ":":
            return False
        u = self.unit_index(a)
        return u >= 0 and not norm[self.units[u][0] : prev.start].strip()

    def values(self) -> None:
        """Amounts (value and currency), percentages and dates as the readers read them; a
        fragment the money reader cannot read is a finding as well."""
        ev, reading = self.ev, self.reading
        self.out += [
            Untraced("web_address", link)
            for link in [*(x for _, _, x in self.links), *self.extra_links]
            if link not in ev.addresses and link not in self.own
        ]
        self.out += [
            Untraced("unreadable_amount", u, key=("unreadable",)) for u in reading.unreadable
        ]
        for m in reading.amounts:
            if (m.amount_minor, m.currency) not in ev.money:
                self.out.append(
                    Untraced(
                        "amount",
                        f"{m.currency} {Decimal(m.amount_minor) / 100}",
                        key=("amount", m.amount_minor, m.currency),
                    )
                )
        self.out += [
            Untraced("percentage", f"{_pct(p)} %", key=("percentage", _pct(p)))
            for p in reading.percentages
            if _pct(p) not in ev.percentages
        ]
        spans = read_date_spans(self.norm)
        refs = extract_dates(self.norm)
        for q, d in enumerate(refs):
            forms = {(d.month, d.day)}
            if len(spans) == len(refs) and _NUMERIC_DATE.fullmatch(self.norm[slice(*spans[q])]):
                forms.add((d.day, d.month))  # "02/01/2026": either order of two numbers <= 12
            if not any(
                (mm, dd) in forms and (d.year is None or y is None or y == d.year)
                for y, mm, dd in ev.dates
            ):
                year = "" if d.year is None else f"{d.year}-"
                self.out.append(Untraced("date", f"{year}{d.month:02d}-{d.day:02d}"))

    def numbers(self) -> None:
        for i, j in _chains(self.toks):
            n0 = len(self.out)
            self._chain(i, j)
            a, b = self.toks[i].start, self.toks[j - 1].end
            if len(self.out) > n0 and self.bad_dates.overlaps(a, b):
                # "January 2027": the unreadable-date check names these numbers (A7)
                self.out[n0:] = [replace(u, key=("unreadable_date",)) for u in self.out[n0:]]

    def _chain(self, i: int, j: int) -> None:
        ev, norm, toks = self.ev, self.norm, self.toks
        part = toks[i:j]
        nums = [t for t in part if t.kind == "num"]
        if not nums:
            return
        a, b = part[0].start, part[-1].end
        chain = norm[a:b]
        low = chain.lower()
        if (
            self.read.overlaps(a, b)
            or self.dates.covers(a, b)
            or self.reported.overlaps(a, b)
            or self.other.overlaps(a, b)
        ):
            return
        if self.list_marker(i, j):
            return
        if TIME_OF_DAY.fullmatch(chain):
            if chain not in ev.contexts:
                self.out.append(Untraced("time_of_day", chain))
            return
        has_letter = any(t.kind == "word" for t in part)
        dm = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})\.?", chain)
        if dm and not has_letter:
            x, y = int(dm[1]), int(dm[2])
            if x <= 31 and y <= 31 and min(x, y) <= 12:
                if any((mm, dd) in ((y, x), (x, y)) for _, mm, dd in ev.dates):
                    return
                if "-" in chain and {x, y} <= ev.numbers:
                    return  # a range of two evidence numbers ("5-10 giorni")
                if low.rstrip(".") not in ev.idents:  # "30/70" in a trusted text
                    self.out.append(Untraced("day_and_month", chain))
                return
        od = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th|e|er|º|°)", chain, re.IGNORECASE)
        if od:
            if not any(dd == int(od[1]) for _, _, dd in ev.dates):
                self.out.append(Untraced("day_ordinal", chain))
            return
        if _is_identifier(part):
            if low not in ev.idents and low not in ev.buyer_idents:
                self.out.append(Untraced("identifier", chain))
            return
        written = nums[0].text
        if len(nums) == 1 and len(part) == 1 and _GROUPED.fullmatch(written):
            digits = re.sub(r"\D", "", written)
            if len(digits) > 18:  # no quantity of ours has more digits
                self.out.append(Untraced("number", written[:40]))
            else:
                self.whole(int(digits), i, written, a)
            return
        if re.search(r"[.,]\d", written):
            value = _decimal(written)
            if low in ev.idents and value not in self.majors:
                return  # a decimal a trusted text holds as no money value (an HS code)
            money = value is not None and value in self.majors
            kind = "money_value_without_currency" if money else "decimal"
            self.out.append(Untraced(kind, written))
            return
        if not written.isdigit():
            self.out.append(Untraced("number", written))
            return
        n = int(written)
        if 1900 <= n <= 2099:
            # lead ruling (year): in a money sentence a bare year is accounted for only as an
            # evidence date's year directly after a word that places it in time ("in 2027",
            # "since 2027"); never after "of", "to", "is", a pronoun or an article, and never
            # by a goods quantity or amount of the same value ("We will refund you 2027.")
            before = _low(toks, i - 1) if i > 0 else ""
            if self.money_unit(a):
                if n in ev.years and before in _YEAR_WORDS:
                    return
            elif n in ev.years or n in ev.numbers:
                return
        if low in ev.idents:
            return  # a digit string the typed evidence holds as an identifier (a SKU)
        self.whole(n, i, written, a)

    def currencies(self) -> None:
        toks, read = self.toks, self.read
        by_start = {t.start: q for q, t in enumerate(toks)}
        for s, e in self.reading.money_spans:
            if read.overlaps(s, e) or self.reported.overlaps(s, e):
                continue
            k = by_start.get(s)
            if k is None:
                continue
            near = [toks[q] for q in (k - 2, k - 1, k + 1, k + 2) if 0 <= q < len(toks)]
            if any(t.kind == "num" and read.covers(t.start, t.end) for t in near):
                continue
            for q in (k - 1, k + 1):
                if 0 <= q < len(toks) and toks[q].kind == "word":
                    w = toks[q].text
                    if number_word_value(w.lower()) is not None or _NUMBER_SHAPED.search(w):
                        self.out.append(Untraced("number_shaped_word_beside_a_currency", w))
                        break
        for t in toks:
            if (
                t.kind == "word"
                and _PERCENT_STEM.search(t.text)
                and not _PERCENT_STEM.fullmatch(t.text)
                and not read.overlaps(t.start, t.end)
            ):
                self.out.append(Untraced("percent_compound", t.text))
        spans = self.reading.money_spans
        starts = [x for x, _ in spans]
        for a, b in self.units:
            unit_amounts = [m.currency for m in read_text(self.norm[a:b]).amounts]
            if not unit_amounts:
                continue
            lo, hi = bisect_left(starts, a), bisect_left(starts, b)
            for s, e in spans[lo:hi]:
                code = _currency_code(self.norm[s:e])
                if code is not None and code not in unit_amounts and self._at_an_amount(s, e):
                    self.out.append(Untraced("currency_without_its_amount", self.norm[s:e]))
        # E4 over the whole text: a bare "$"/"dollars" amount and any other currency anywhere
        # ("Amount (CAD)" over "$960.00" in a table, "960 dollars (CAD)")
        codes = {m.currency for m in self.reading.amounts}
        codes |= {c for s, e in spans if (c := _currency_code(self.norm[s:e])) is not None}
        if len(codes) > 1 and self._bare_dollar_amount():
            self.out.append(Untraced("two_currencies_with_a_bare_dollar", "$"))

    def _at_an_amount(self, s: int, e: int) -> bool:
        """Lead ruling (E4 narrowed): a currency token directly at one amount, with only blanks,
        brackets, a slash or the amount's own currency token between ("USD 960.00 (CAD)",
        "960.00 USD/CAD"); a currency elsewhere in the sentence is no finding."""
        spans = self.reading.money_spans
        for a, b in self.reading.read_spans:
            lo, hi = (b, s) if b <= s else (e, a)
            if hi - lo > 16:
                continue
            gap = self.norm[lo:hi]
            for x, y in spans:
                if lo <= x and y <= hi:
                    gap = gap.replace(self.norm[x:y], "")
            if re.fullmatch(r"[\s()\[\]/|\-]*", gap):
                return True
        return False

    def _bare_dollar_amount(self) -> bool:
        """An amount read as USD from a bare "$" or "dollars" ("$960.00", "960 dollars"), not
        from "USD", "US$" or "US dollars": with another currency in the text it is a finding."""
        for s, e in self.reading.money_spans:
            token = self.norm[s:e]
            if not _BARE_DOLLAR.fullmatch(token):
                continue
            if re.search(r"(?:\bU\.?S\.?\s*)$", self.norm[max(0, s - 5) : s], re.IGNORECASE):
                continue
            if self.read.overlaps(max(0, s - 2), e + 2):
                return True
        return False

    def number_words(self) -> None:
        toks = self.toks
        k = 0
        while k < len(toks):
            t = toks[k]
            low = t.text.lower()
            if (
                t.kind != "word"
                or low in COUNT_NOUNS
                or number_word_value(low) is None
                or self.money_tokens.overlaps(t.start, t.end)
            ):
                k += 1
                continue
            m, words = k, list[str]()
            while m < len(toks):
                w = toks[m]
                low_m = w.text.lower()
                glued = (
                    w.kind == "p"
                    and w.text == "-"
                    and words
                    and w.start == toks[m - 1].end
                    and m + 1 < len(toks)
                    and toks[m + 1].start == w.end
                    and toks[m + 1].kind == "word"
                )
                if glued or (
                    w.kind == "word"
                    and (number_word_value(low_m) is not None or (words and low_m in _JOINERS))
                ):
                    words.append(low_m)
                    m += 1
                    continue
                break
            while words and (words[-1] == "-" or words[-1] in _JOINERS):
                words.pop()
                m -= 1
            joined = self.norm[toks[k].start : toks[m - 1].end].lower()
            value = (
                number_word_value(joined)
                or number_word_value(" ".join(w for w in words if w != "-"))
                or max(number_word_value(w) or 0 for w in words)
            )
            last = m - 1
            kind = noun_after(toks, last)
            written = joined
            if 2 <= value <= 12 and len(words) == 1:
                duration = kind is not None and kind[0] == "duration"
                if words[0] in AMBIGUOUS_NUMBER_WORDS:
                    if duration and _noun_directly_after(toks, k):
                        self.whole(value, k, written, t.start)  # "entro due settimane"
                    elif (
                        self.money_unit(t.start)
                        and m < len(toks)
                        and toks[m].text[:1].isupper()
                        and toks[m].text.lower() in _NOT_A_NOUN
                    ):  # ruling A3: "due We will refund ..." (a capital: a new clause starts)
                        self.out.append(Untraced("number_word_in_a_money_sentence", written))
                elif duration:
                    self.whole(value, k, written, t.start)
                elif kind is not None and self.money_unit(t.start):
                    self.whole(value, k, written, t.start)  # R3a/R2: "for the two damaged goods"
                elif self.money_unit(t.start) and (
                    m >= len(toks) or toks[m].kind != "word" or toks[m].text.lower() in _NOT_A_NOUN
                ):
                    self.out.append(Untraced("number_word_in_a_money_sentence", written))
            elif value == 0 and len(words) == 1 and self.money_unit(t.start):
                # lead ruling A8: "zero"/"null" in a money sentence, unless a goods or time noun
                # follows and the evidence holds 0 of that type
                if kind is not None:
                    self.whole(0, last, written, t.start)
                else:
                    self.out.append(Untraced("number_word_in_a_money_sentence", written))
            elif value > 12:
                if kind is not None or self.money_unit(t.start):
                    # lead ruling B1: in a money sentence the strict rule of digits (R1, R2)
                    self.whole(value, last, written, t.start)
                elif value not in self.ev.numbers:
                    self.out.append(Untraced("number_word", written))
            k = m
        for a, b in self.units:
            found = _FRACTIONS.search(self.norm, a, b)
            if found and self.money_unit(a):
                self.out.append(Untraced("fraction_or_multiple", found[0]))


def without_specific(
    items: Iterable[Untraced],
    *,
    amounts: Iterable[tuple[int, str]] = (),
    percentages: Iterable[Decimal] = (),
    unreadable: bool = False,
    unreadable_date: bool = False,
) -> list[Untraced]:
    """Lead ruling A7, one number one finding: `items` without the numbers a specific check
    already names (an amount of `amounts`, a percentage of `percentages`, an unreadable
    fragment when the unreadable check reported, a number of an unreadable date when the
    unreadable-date check reported)."""
    keys: set[tuple[object, ...]] = {("amount", m, c) for m, c in amounts}
    keys |= {("percentage", _pct(p)) for p in percentages}
    if unreadable:
        keys.add(("unreadable",))
    if unreadable_date:
        keys.add(("unreadable_date",))
    return [u for u in items if not u.key or u.key not in keys]


def untraced_numbers(
    text: str, evidence: NumberEvidence, *, own_domains: Iterable[str] = ()
) -> list[Untraced]:
    """Every number of `text` that `evidence` does not hold (module docstring); a bare domain of
    `own_domains` (no path) is no untraced address."""
    check = _Check(text, evidence, own_domains)
    check.values()
    check.numbers()
    check.currencies()
    check.number_words()
    return check.out


__all__ = [
    "AMOUNT_WORDS",
    "MEASURE_NOUNS",
    "TIME_UNIT",
    "UNTRACED_NUMBER",
    "NumberEvidence",
    "Untraced",
    "noun_after",
    "number_evidence_from",
    "untraced_numbers",
    "without_specific",
]
