"""The evidence of a run and the checks code makes with it: web addresses, bank details and dates in
digits (M8.0, owner decision 2026-12-23: what a number means is the model check's).

- `address_findings`: every web address (any "label.label" with a letter-only last part, "//host",
  link targets, the defanged forms) is in the evidence or our own host.
- `bank_detail_findings`: a value after an account, BIC/SWIFT or IBAN label is in the evidence.
- `traced_date_findings`: a date in digits is in the records, one in a promise in the verdict.

The evidence (`ReplyEvidence`) is typed and bound to one message: dates (the verdicts' dates apart:
only they may be promised), identifiers and web addresses. Typed facts are read by field; of the KB
only the cited chunks count; the buyer's text yields identifiers only. It round-trips through JSON
as `reply_drafts.evidence_snapshot`, version 4; another version, shape or message raises ValueError.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
from typing import Any, cast

from common.money_text import read_numbers
from common.written import is_commitment_sentence, normalise
from common.written_dates import DateRef, extract_dates, split_sentences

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


def _ident_key(value: str) -> str:
    return value.strip(".,;:!?()[]\"'").lower()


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


FACT_LANGUAGE = "en"  # the language code writes the fields below in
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
    for text in fact_texts(value, verdict=authorises_dates):
        # web addresses only from the allowed fields, like dates: a PO reference, a note or a
        # not-found reference typed by the buyer never makes an address safe to repeat
        ev.addresses.update(_address(a) for a in _addresses_in(text))
        dates = extract_dates(text)
        ev.dates.update(dates)
        if authorises_dates:
            ev.authorised_dates.update(dates)


def _add_text(ev: ReplyEvidence, text: str) -> None:
    """A cited KB chunk."""
    ev.dates.update(extract_dates(text))
    ev.identifiers.update(_ident_key(m[0]) for m in _idents(text) if len(m[0]) <= 64)
    ev.addresses.update(_address(a) for a in _addresses_in(text))


def _add_buyer_text(ev: ReplyEvidence, text: str) -> None:
    """The buyer's message: identifiers only (rule L4: it never authorises an amount, a
    percentage or a date)."""
    ev.identifiers.update(
        _ident_key(m[0])
        for m in _idents(text)
        if len(m[0]) <= 64 and not _BUYER_UNIT_LIKE.fullmatch(m[0])
    )


# a token of the buyer's that is a number with a unit or a short period code, not a reference
# ("5k", "48h", "10x", "500net", "KW3", "Q1", "w3", ruling A3): no identifier, so "We will
# refund 5k." is never accounted by the buyer's own words
_BUYER_UNIT_LIKE = re.compile(r"\d+[^\W\d_]+|[^\W\d_]{1,2}\d{1,2}")


def reply_evidence_from(
    *,
    verdicts: Iterable[object] = (),
    facts: Iterable[object] = (),
    kb: Iterable[str] = (),
    buyer_texts: Iterable[str] = (),
    message_id: str | None = None,
) -> ReplyEvidence:
    """The evidence of a run: `verdicts` (their dates are the only ones a reply may promise),
    typed `facts` (tool results, executed actions, derived facts), the cited `kb` chunks and the
    buyer's texts."""
    ev = ReplyEvidence(message_id=message_id)
    for verdict in verdicts:
        _add_fact(ev, verdict, authorises_dates=True)
    for fact in facts:
        _add_fact(ev, fact, authorises_dates=False)
    for text in kb:
        _add_text(ev, text)
    for text in buyer_texts:
        _add_buyer_text(ev, text)
    return ev


# --- dates --------------------------------------------------------------------------------------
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
        for s in split_sentences(text)
        if is_commitment_sentence(s, lang=lang)
        for d in extract_dates(s)
    }
    out: list[NumberFinding] = []
    for ref in dict.fromkeys(extract_dates(text)):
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
            out.append(
                NumberFinding(
                    UNTRACED_NUMBER, "a web address that the evidence of this run does not hold"
                )
            )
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
    """Whether `text` has anything the code checks compare with the evidence: an amount, a
    percentage, a date in digits, a web address or a bank detail."""
    return bool(
        read_numbers(text, lang=lang)
        or extract_dates(text)
        or _addresses_in(text)
        or bank_detail_findings(text, ReplyEvidence(), lang=lang)
    )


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
    "fact_texts",
    "in_scope_numbers",
    "reply_evidence_from",
    "traced_date_findings",
]
