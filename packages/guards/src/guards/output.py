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
from decimal import Decimal
from typing import Any, cast

from common.money_text import (
    SIGNS,
    amounts_in_text,
    percentages_in_text,
    unreadable_amounts,
)
from common.number_evidence import NumberEvidence, untraced_numbers
from common.written import COMMITMENT_TERMS, is_commitment_sentence
from common.written_dates import (
    UNREADABLE_DATE,
    DateRef,
    extract_dates,
    split_sentences,
    unreadable_dates,
)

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
# M6 gate round 3: the date reader and the sentence splitter live in `common.written_dates`,
# the commitment lexicon in `common.written`; re-exported here.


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


def account_data_findings(
    body: str, *, known_refs: Iterable[str] = (), evidence: NumberEvidence | None = None
) -> list[Finding]:
    """`account_data`: a reply to an unverified or look-alike sender may carry no money amount,
    date, SO number, B/L number or reference of the context. Evidence rule U12: nor a goods or
    document quantity, unless a KB chunk or policy text of the run's `evidence` holds it."""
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
        + [  # M6 gate 3, R5: with no evidence at all, every money or date number is one
            Finding(
                ACCOUNT_DATA,
                f"{u.text[:40]}: {'an' if u.kind[0] in 'aeiou' else 'a'}"
                f" {u.kind.replace('_', ' ')} in a reply to a"
                " sender who is not verified",
            )
            for u in untraced_numbers(body, NumberEvidence())
            if u.kind in ACCOUNT_KINDS or u.committed
        ]
        + [  # U12: goods and document quantities, unless a KB chunk or policy text holds them
            Finding(
                ACCOUNT_DATA,
                f"{u.text[:40]}: a goods quantity in a reply to a sender who is not verified",
            )
            for u in untraced_numbers(
                body, evidence.text_only() if evidence is not None else NumberEvidence()
            )
            if u.kind == "goods" and not u.committed
        ]
    )


# the kinds of `untraced_numbers` that are money, date or account data (R5; evidence rule v2,
# ruling T8): amounts, percentages, every date part, times, numbers held only verbatim, fractions,
# quantities before an unknown noun, long identifiers and a failed check. Durations, goods counts,
# list markers and identifiers with their label are not (identifiers have their own patterns
# above); any number in a sentence with a commitment term is (`Untraced.committed`).
ACCOUNT_KINDS = frozenset(
    {
        "amount", "percentage", "date", "day", "day_month", "week", "year", "time", "unreadable",
        "unreadable_date", "verbatim", "number", "fraction", "percent_compound", "unknown_noun",
        "long_identifier", "check_failed", "second_currency", "two_currencies_with_a_bare_dollar",
    }
)  # fmt: skip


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
