"""The code checks of a text a person wrote for the buyer (M7b.2, owner decision 2026-12-23): one
rule for the release of a held reply, the last approval and a person's own reply. It replaces the
rules of M6 change F. No model, no I/O.

| Finding | Effect |
|---|---|
| in a promising sentence an amount or percentage, not authorised or not readable | block |
| another party's data, bank details, internal data, an empty text | block |
| amounts, percentages, dates elsewhere; web addresses, references, another language | warning |

Code reads only amounts and percentages in digits, with their currency or percent sign, in a
sentence with a word of promise (`common.lexicon`); the page says so. A number in words, one
without a currency and every other statement are named by the model's advice alone (M8.0, owner
decision 2026-12-23).

Authorised are the amounts of `actions`, the percentages of `verdicts`, and every promising
sentence that stands in the agent's own checked draft (`agent_text`) word for word. A sentence in
another supported language than the reply's is read a second time with the lists of its own.

A finding is `{check, detail, effect, passage}` and, for an amount of a promise, `amount`:
`passage` is the place as written, `detail` says in plain words what is wrong and what to change.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

from agent.drafting.checks import language_findings
from agent.drafting.language import foreign_sentence, foreign_text
from common.lexicon import LANGUAGES, UNKNOWN_LANGUAGE, UNKNOWN_LANGUAGE_DETAIL
from common.logging import get_logger
from common.money import Money
from common.money_text import (
    WrittenNumber,
    amounts_in_text,
    percentages_in_text,
    read_numbers,
    unreadable_amounts,
)
from common.reply_numbers import (
    UNTRACED_NUMBER,
    ReplyEvidence,
    address_findings,
    bank_detail_findings,
    in_scope_numbers,
    traced_date_findings,
)
from common.written import is_commitment_sentence, normalise
from common.written_dates import split_sentences
from guards.output import (
    evidence_from,
    internal_data_findings,
    internal_terms,
    pii_findings,
    pii_values,
)

DEFAULT_OWN_DOMAINS = frozenset({"harborline.example"})
CHECK_FAILED = "check_failed"  # a check that raised: the text is refused, the request answers
BLOCK, WARNING = "block", "warning"
Finding = dict[str, Any]

_log = get_logger(__name__)


def action_amounts(actions: Iterable[Mapping[str, Any]]) -> set[tuple[int, str]]:
    found: set[tuple[int, str]] = set()
    for action in actions:
        payload = action.get("payload")
        amount = payload.get("amount") if isinstance(payload, Mapping) else None
        if isinstance(amount, Mapping):
            fields = cast(Mapping[str, Any], amount)
            minor, currency = fields.get("amount_minor"), fields.get("currency")
            if isinstance(minor, int) and isinstance(currency, str):
                found.add((minor, currency))
    return found


def reply_text_findings(
    reply_text: str,
    actions: Sequence[Mapping[str, Any]],
    *,
    language: str | None,
    verdicts: Sequence[Mapping[str, Any]] = (),
    recipient: str | None = None,
    own_domains: Iterable[str] = DEFAULT_OWN_DOMAINS,
    evidence_snapshot: object = None,
    message_id: UUID | str | None = None,
    agent_text: str | None = None,
) -> list[Finding]:
    """See the module's table; the blocks come first. The text is read with the lists of
    `language`; a missing or unknown one blocks, because nothing could be read."""
    if not reply_text.strip():
        return [_finding("empty_reply", "The reply is empty. Write a text.", BLOCK)]
    if language not in LANGUAGES:
        return [_finding(UNKNOWN_LANGUAGE, UNKNOWN_LANGUAGE_DETAIL, BLOCK)]
    try:
        found = _checks(
            reply_text,
            language,
            amounts=action_amounts(actions),
            percentages=set(evidence_from(verdicts=verdicts).percentages),
            recipient=recipient,
            own_domains=tuple(own_domains),
            evidence_snapshot=evidence_snapshot,
            message_id=None if message_id is None else str(message_id),
            agent_text=agent_text or "",
        )
    except Exception as err:  # the text is refused, the request does not fail
        _log.warning("reply_text_check_failed", error=type(err).__name__)
        return [_finding(CHECK_FAILED, "The text could not be checked, so it is refused.", BLOCK)]
    return sorted(found, key=lambda f: f["effect"] != BLOCK)


def _finding(
    check: str, detail: str, effect: str, passage: str | None = None, amount: Money | None = None
) -> Finding:
    found: Finding = {"check": check, "detail": detail, "effect": effect, "passage": passage}
    if amount is not None:
        found["amount"] = amount.model_dump(mode="json")
    return found


def _checks(
    text: str,
    lang: str,
    *,
    amounts: set[tuple[int, str]],
    percentages: set[Decimal],
    recipient: str | None,
    own_domains: tuple[str, ...],
    evidence_snapshot: object,
    message_id: str | None,
    agent_text: str,
) -> list[Finding]:
    evidence, missing = _evidence(evidence_snapshot, message_id)
    promised = _promises(text, lang, agent_text, amounts, percentages)
    foreign: list[Finding] = []
    for other, part in _foreign_parts(text, lang):
        foreign += _promises(part, other, agent_text, amounts, percentages)
    findings = _once([*promised, *foreign])
    for finding in findings:
        if "amount" in finding:  # both readings see the same text, so the larger count
            finding["times"] = max(_times(finding, promised), _times(finding, foreign))

    blocked = {(f["check"], f["passage"]) for f in findings}
    promised_amounts = [f["amount"] for f in findings if "amount" in f]
    known_amounts = amounts_in_text(agent_text, lang=lang)
    known_percentages = {*percentages, *percentages_in_text(agent_text, lang=lang)}
    known_unreadable = unreadable_amounts(agent_text, lang=lang)
    others: list[Finding] = []
    for number in read_numbers(text, lang=lang):
        money, pct = number.amount, number.percentage
        if money is not None:
            if (
                _pair(money) not in amounts
                and money not in known_amounts
                and money.model_dump(mode="json") not in promised_amounts
            ):
                detail = "This amount is not one of an approved or executed action. Check it."
                others.append(_finding("amount_mismatch", detail, WARNING, number.text))
        elif pct is not None:
            if (
                pct not in known_percentages
                and ("unauthorized_discount", _percent(pct)) not in blocked
            ):
                detail = "No policy verdict has this percentage. Check it."
                others.append(_finding("unauthorized_discount", detail, WARNING, _percent(pct)))
        elif (
            number.text not in known_unreadable
            and ("unreadable_amount", number.text) not in blocked
        ):
            detail = "This amount or percentage cannot be read. Write it in digits."
            others.append(_finding("unreadable_amount", detail, WARNING, number.text))
    findings += _once(others)
    if missing:
        if in_scope_numbers(text, lang=lang):
            detail = (
                "The evidence of an agent's run is not available here, so nobody compared the"
                " numbers, dates and links with the records. Check them yourself."
            )
            findings.append(_finding(UNTRACED_NUMBER, detail, WARNING))
    else:
        for f in traced_date_findings(text, evidence, lang=lang):
            detail = f"The records of this ticket do not confirm it: {f.detail}. Check the date."
            findings.append(_finding(f.check, detail, WARNING))
        for f in address_findings(text, evidence, own_domains=own_domains):
            detail = "The text has a web address that is not ours and not in the records. Check it."
            findings.append(_finding(f.check, detail, WARNING))
    if bank_detail_findings(text, evidence, lang=lang):
        detail = "Bank details may not be sent. Remove the account number."
        findings.append(_finding(UNTRACED_NUMBER, detail, BLOCK))
    for f in internal_data_findings(text):
        passage = next(iter(internal_terms(text)), None) if "wording" in f.detail else None
        detail = f"Internal data may not be sent: {f.detail}. Remove it."
        findings.append(_finding(f.check, detail, BLOCK, passage))
    allowed = pii_values(agent_text)  # the draft's checks have allowed them
    for f in pii_findings(text, recipient=recipient, own_domains=own_domains, allowed=allowed):
        passage = next(
            (
                v
                for v in pii_values(text)
                if f in pii_findings(v, recipient=recipient, own_domains=own_domains)
            ),
            None,
        )
        detail = f"Data of others may not be sent: {f.detail}. Remove it."
        findings.append(_finding(f.check, detail, BLOCK, passage))
    for f in language_findings(text, lang, sentences_of=text):
        findings.append(_finding(f.check, f"Check the language: {f.detail}.", WARNING))
    return findings


def _evidence(snapshot: object, message_id: str | None) -> tuple[ReplyEvidence, bool]:
    """(the evidence stored with the agent's draft, whether there is none)."""
    try:
        return ReplyEvidence.from_json(snapshot, message_id=message_id), False
    except ValueError:
        return ReplyEvidence(), True


def _foreign_parts(text: str, lang: str) -> Iterator[tuple[str, str]]:
    """(language, part) of the text, or else of its sentences, in another supported language."""
    whole = foreign_text(text, lang)
    if whole in LANGUAGES:
        yield whole, text
        return
    for sentence in split_sentences(text):
        other = foreign_sentence(sentence, lang)
        if other in LANGUAGES:
            yield other, sentence


# --- promises ---------------------------------------------------------------------------------
_LIST_LINE = re.compile(r"\s*(?:[-*+\u2022]|\d{1,2}[.)])\s")
_LINE_ENDS = (".", "!", "?", ":", ";")


@dataclass(frozen=True)
class _Unit:
    text: str  # a sentence, a list line or a table
    promises: bool

    @property
    def key(self) -> str:
        return " ".join(self.text.split())


def _lines(text: str) -> list[str]:
    """The lines of `text`; one that only wraps belongs to the line before, a table is one line."""
    out: list[str] = []
    before = ""
    for line in normalise(text).split("\n"):
        table = line.lstrip().startswith("|")
        wraps = not table and not _LIST_LINE.match(line) and not before.endswith(_LINE_ENDS)
        same_table = table and before.startswith("|")
        if line.strip() and before and (same_table or (wraps and not before.startswith("|"))):
            out[-1] = f"{out[-1]} {line.strip()}"
        elif line.strip():
            out.append(line.strip())
        before = line.strip()
    return out


def _promises_something(text: str) -> bool:
    # a short sentence of another language is not recognised as one, so all languages are asked
    return any(is_commitment_sentence(text, lang=lang) for lang in LANGUAGES)


def _units_of(text: str) -> list[_Unit]:
    units: list[_Unit] = []
    listing = False  # below a promise that ends with ":"
    for line in _lines(text):
        whole = line.startswith("|") or _LIST_LINE.match(line) is not None
        parts = [line] if whole else split_sentences(line)
        joined: list[str] = []
        for part in parts:  # "We agreed the refund; EUR 500 will be sent." is one promise
            if joined and joined[-1].rstrip().endswith(";"):
                joined[-1] += part
            else:
                joined.append(part)
        units += [_Unit(p, listing or _promises_something(p)) for p in joined]
        if line.endswith(":"):
            listing = bool(units) and units[-1].promises
        elif not _LIST_LINE.match(line):
            listing = False
    return units


def _promises(
    text: str,
    lang: str,
    agent_text: str,
    amounts: set[tuple[int, str]],
    percentages: set[Decimal],
) -> list[Finding]:
    """What the promising sentences of `text` promise without an authority."""
    promising = [u for u in _units_of(text) if u.promises]
    known = {u.key for u in _units_of(agent_text) if u.promises} if promising else set[str]()
    found: list[Finding] = []
    for unit in promising:
        if unit.key not in known:
            for number in read_numbers(unit.text, lang=lang):
                finding = _unapproved(number, amounts, percentages)
                if finding is not None:
                    found.append(finding)
    return found


def _unapproved(
    number: WrittenNumber, amounts: set[tuple[int, str]], percentages: set[Decimal]
) -> Finding | None:
    money, pct = number.amount, number.percentage
    if money is not None:
        if _pair(money) in amounts:
            return None
        detail = (
            f"The reply promises {_digits(money)}, but nobody has approved this amount."
            " Remove it, or write the approved amount."
        )
        return _finding("amount_mismatch", detail, BLOCK, number.text, money)
    if pct is not None:
        if pct in percentages:
            return None
        detail = "The reply promises this percentage, but nobody approved it. Remove it."
        return _finding("unauthorized_discount", detail, BLOCK, _percent(pct))
    detail = (
        "The reply promises an amount or percentage that cannot be read."
        " Write it in digits, with the currency."
    )
    return _finding("unreadable_amount", detail, BLOCK, number.text)


def _once(findings: Iterable[Finding]) -> list[Finding]:
    return list({(f["check"], f["passage"]): f for f in findings}.values())


def _times(finding: Finding, among: Iterable[Finding]) -> int:
    """How often the text promises the amount of `finding` in the same writing."""
    key = finding["check"], finding["passage"]
    return sum((f["check"], f["passage"]) == key for f in among)


def _pair(money: Money) -> tuple[int, str]:
    return money.amount_minor, money.currency


def _percent(value: Decimal) -> str:
    return f"{value} %"


def _digits(money: Money) -> str:
    return f"{money.currency} {money.to_decimal():,}"


__all__ = [
    "BLOCK",
    "CHECK_FAILED",
    "DEFAULT_OWN_DOMAINS",
    "WARNING",
    "Finding",
    "action_amounts",
    "reply_text_findings",
]
