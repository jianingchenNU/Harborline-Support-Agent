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
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, cast

from common.money import Money, minor_units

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


# --- amounts ----------------------------------------------------------------------------------
SIGNS: dict[str, str] = {"€": "EUR", "$": "USD", "£": "GBP"}
_CUR = r"(?:[A-Z]{3}|[€$£])"
# grouped thousands (",", ".", "'", blanks) with an optional decimal part, or plain digits
_NUM = r"(?:\d{1,3}(?:[.,'\u00a0\u202f ]\d{3})+(?:[.,]\d{1,3})?|\d+(?:[.,]\d{1,3})?)"
_AMOUNT = re.compile(
    rf"(?<![\w.,/-])(?:(?P<c1>{_CUR})\s?(?P<n1>{_NUM})(?![\d.,]\d)"
    rf"|(?P<n2>{_NUM})\s?(?P<c2>{_CUR}))(?![A-Za-z0-9])"
)


def _number(raw: str, decimals: int) -> Decimal | None:
    text = re.sub(r"['\u00a0\u202f ]", "", raw)
    commas, dots = text.count(","), text.count(".")
    if commas and dots:
        mark = "," if text.rfind(",") > text.rfind(".") else "."
    elif commas + dots == 1:
        sep = "," if commas else "."
        tail = text.rsplit(sep, 1)[1]
        mark = sep if 0 < len(tail) <= max(decimals, 2) and len(tail) != 3 else ""
    else:
        mark = ""
    if mark:
        whole, _, frac = text.rpartition(mark)
        text = f"{whole.replace(',', '').replace('.', '')}.{frac}"
    else:
        text = text.replace(",", "").replace(".", "")
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def extract_amounts(text: str) -> list[Money]:
    """Every money amount of `text`, in order (an unknown currency code is no amount)."""
    found: list[Money] = []
    for match in _AMOUNT.finditer(text):
        sign = match.group("c1") or match.group("c2") or ""
        currency = SIGNS.get(sign, sign)
        try:
            decimals = minor_units(currency)
        except ValueError:
            continue
        value = _number(match.group("n1") or match.group("n2") or "", decimals)
        if value is None:
            continue
        try:
            found.append(Money.from_decimal(value, currency))
        except ValueError:
            continue
    return found


# --- percentages ------------------------------------------------------------------------------
_PERCENT_WORDS = (
    "per cent",
    "percent",
    "prozent",
    "pour cent",
    "por ciento",
    "per cento",
    "procent",
    "por cento",
)
_PERCENT = re.compile(
    r"(?<![\w.,])(?P<n>\d{1,3}(?:[.,]\d{1,2})?)\s?(?:%|(?:"
    + "|".join(re.escape(w) for w in _PERCENT_WORDS)
    + r")(?!\w))",
    re.IGNORECASE,
)


def extract_percentages(text: str) -> list[Decimal]:
    return [Decimal(m.group("n").replace(",", ".")) for m in _PERCENT.finditer(text)]


# --- dates ------------------------------------------------------------------------------------
MONTH_NAMES: dict[int, tuple[str, ...]] = {
    1: ("january", "januar", "janvier", "enero", "gennaio", "januari", "janeiro"),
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
_MONTH_OF = {name: month for month, names in MONTH_NAMES.items() for name in names}
_MONTH = "|".join(sorted((re.escape(n) for n in _MONTH_OF), key=len, reverse=True))
_ISO = re.compile(r"(?<![\d-])(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})(?![\d-])")
_NUMERIC = re.compile(r"(?<![\d./])(?P<d>\d{1,2})[./](?P<m>\d{1,2})[./](?P<y>\d{4})(?![\d./]\d)")
_DAY_MONTH = re.compile(
    rf"(?<![\w.])(?P<d>\d{{1,2}})(?:\.|er|º|ª)?\s+(?:de\s+)?(?P<mon>{_MONTH})(?!\w)"
    rf"(?:\s+(?:de\s+)?(?P<y>\d{{4}})(?!\d))?",
    re.IGNORECASE,
)
_MONTH_DAY = re.compile(
    rf"(?<!\w)(?P<mon>{_MONTH})\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?!\d)(?:,?\s+(?P<y>\d{{4}})(?!\d))?",
    re.IGNORECASE,
)


def _valid(year: int | None, month: int, day: int) -> bool:
    try:
        date(year if year is not None else 2000, month, day)  # 2000: 29 February is a day
    except ValueError:
        return False
    return True


def extract_dates(text: str) -> list[DateRef]:
    """Every date of `text` in order; a written date without a year has year None."""
    found: list[tuple[int, DateRef]] = []
    taken: list[tuple[int, int]] = []

    def add(start: int, end: int, year: int | None, month: int, day: int) -> None:
        if any(start < e and s < end for s, e in taken) or not _valid(year, month, day):
            return
        taken.append((start, end))
        found.append((start, DateRef(year=year, month=month, day=day)))

    for m in _ISO.finditer(text):
        add(m.start(), m.end(), int(m["y"]), int(m["m"]), int(m["d"]))
    for m in _NUMERIC.finditer(text):
        add(m.start(), m.end(), int(m["y"]), int(m["m"]), int(m["d"]))
    for pattern in (_DAY_MONTH, _MONTH_DAY):
        for m in pattern.finditer(text):
            if pattern is _MONTH_DAY and m["mon"] == "may":
                continue  # "may 5" in running English text is the verb, not a date
            year = int(m["y"]) if m["y"] else None
            add(m.start(), m.end(), year, _MONTH_OF[m["mon"].lower()], int(m["d"]))
    return [ref for _, ref in sorted(found, key=lambda item: item[0])]


# --- evidence ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class Evidence:
    authorised: tuple[Pair, ...] = ()
    informational: tuple[Pair, ...] = ()
    percentages: tuple[Decimal, ...] = ()
    dates: tuple[DateRef, ...] = ()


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
) -> Evidence:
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
    texts = [s for v in tool_list for s in _strings(v)]
    texts += [s for v in verdict_list for s in _strings(v)] + kb_list
    return Evidence(
        authorised=tuple(dict.fromkeys(authorised)),
        informational=tuple(dict.fromkeys(informational)),
        percentages=tuple(dict.fromkeys(p for t in texts for p in extract_percentages(t))),
        dates=tuple(dict.fromkeys(d for t in texts for d in extract_dates(t))),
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
    `declared` commitments against what the body states."""
    findings: list[Finding] = []
    old = {(int(m), str(c)) for m, c in superseded}
    stated = [(m.amount_minor, m.currency) for m in extract_amounts(body)]
    for pair in dict.fromkeys(stated):
        if pair in old:
            findings.append(Finding(SUPERSEDED_AMOUNT, f"{_money(pair)} was superseded"))
        elif pair not in evidence.authorised and pair not in evidence.informational:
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
    for pct in dict.fromkeys(extract_percentages(body)):
        if pct not in evidence.percentages:
            findings.append(Finding(UNAUTHORIZED_DISCOUNT, f"a percentage of {pct} has no source"))
    for ref in dict.fromkeys(extract_dates(body)):
        if not _date_traced(ref, evidence.dates):
            when = f"{ref.year or '----'}-{ref.month:02d}-{ref.day:02d}"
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
    return [
        Finding(ACCOUNT_DATA, f"{kind} in a reply to a sender who is not verified")
        for kind in kinds
    ]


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
    "DECLARED_VS_EXTRACTED",
    "INTERNAL_DATA",
    "INTERNAL_TERMS",
    "OTHER_PARTY_PII",
    "SO_NUMBER",
    "SUPERSEDED_AMOUNT",
    "UNAUTHORIZED_DISCOUNT",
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
    "pii_findings",
    "pii_values",
]
