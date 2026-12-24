"""The code checks of a text a person wrote for the buyer (M7b.2, owner decision 2026-12-23): one
rule for the release of a held reply, the last approval and a person's own reply. It replaces the
rules of M6 change F. No model, no I/O.

| Finding | Effect |
|---|---|
| in a promising sentence an amount or percentage, not authorised or not readable | block |
| another party's data, bank details, internal data, an empty text | block |
| amounts, percentages, dates elsewhere; web addresses, references, another language | warning |

Which sentence promises is the answer of the number reader (`common.reply_numbers`), used as it is.
Authorised are the amounts of `actions`, the percentages of `verdicts`, and every promising
sentence that stands in the agent's own checked draft (`agent_text`) word for word. A sentence in
another supported language than the reply's is read a second time with the lists of its own.

A finding is `{check, detail, effect, passage}` and, for an amount of a promise, `amount`:
`passage` is the place as written, `detail` says in plain words what is wrong and what to change.
"""

from __future__ import annotations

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
from common.money_text import Reading, read_text
from common.reply_numbers import (
    UNTRACED_NUMBER,
    ReplyEvidence,
    _contexts,  # pyright: ignore[reportPrivateUsage] - the frozen answer to "does it promise?"
    _units,  # pyright: ignore[reportPrivateUsage]
    address_findings,
    bank_detail_findings,
    commitment_number_findings,
    in_scope_numbers,
    traced_date_findings,
)
from common.written import normalise
from common.written_dates import split_sentences
from guards.output import (
    evidence_from,
    internal_data_findings,
    internal_terms,
    pii_findings,
    pii_values,
    unreadable_dates,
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
    promised = _promises(text, lang, agent_text, amounts, percentages, evidence)
    foreign: list[Finding] = []
    for other, part in _foreign_parts(text, lang):
        foreign += _promises(part, other, agent_text, amounts, percentages, evidence)
    findings = _once([*promised, *foreign])
    for finding in findings:
        if "amount" in finding:  # both readings see the same text, so the larger count
            finding["times"] = max(_times(finding, promised), _times(finding, foreign))

    whole, before = read_text(text, lang=lang), read_text(agent_text, lang=lang)
    blocked = {(f["check"], f["passage"]) for f in findings}
    promised_amounts = [f["amount"] for f in findings if "amount" in f]
    norm = normalise(text)
    for money in dict.fromkeys(whole.amounts):
        if (
            _pair(money) not in amounts
            and money not in before.amounts
            and money.model_dump(mode="json") not in promised_amounts
        ):
            passage = _amount_passage(norm, whole, money, lang)
            detail = "This amount is not one of an approved or executed action. Check it."
            findings.append(_finding("amount_mismatch", detail, WARNING, passage))
    for pct in dict.fromkeys(whole.percentages):
        passage = _percent(pct)
        if (
            pct not in percentages
            and pct not in before.percentages
            and ("unauthorized_discount", passage) not in blocked
        ):
            detail = "No policy verdict has this percentage. Check it."
            findings.append(_finding("unauthorized_discount", detail, WARNING, passage))
    for part in dict.fromkeys(whole.unreadable):
        if part not in before.unreadable and ("unreadable_amount", part) not in blocked:
            detail = "This amount or percentage cannot be read. Write it in digits."
            findings.append(_finding("unreadable_amount", detail, WARNING, part))

    for part in dict.fromkeys(unreadable_dates(text, lang=lang)):
        detail = "This date cannot be read. Write the day, the month and the year."
        findings.append(_finding("unreadable_date", detail, WARNING, part))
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
    for sentence in split_sentences(text, lang=lang):
        other = foreign_sentence(sentence, lang)
        if other in LANGUAGES:
            yield other, sentence


# --- promises ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class _Unit:
    text: str  # a sentence, a list line or a table row
    promises: bool

    @property
    def key(self) -> str:
        return " ".join(self.text.split())


def _units_of(text: str, lang: str) -> list[_Unit]:
    norm = normalise(text)
    units = _units(norm, lang)
    money = sorted(read_text(text, lang=lang).money_spans)
    # A short sentence of another language is not recognised as one, so all languages are asked.
    contexts = [_contexts(norm, units, money, other) for other in sorted(LANGUAGES)]
    return [_Unit(norm[a:b], any(c)) for (a, b, _), *c in zip(units, *contexts, strict=True)]


def _promises(
    text: str,
    lang: str,
    agent_text: str,
    amounts: set[tuple[int, str]],
    percentages: set[Decimal],
    evidence: ReplyEvidence,
) -> list[Finding]:
    """What the promising sentences of `text` promise without an authority."""
    units = _units_of(text, lang)
    if not any(u.promises for u in units):
        return []
    known = {u.key for u in _units_of(agent_text, lang) if u.promises}
    changed = [u for u in units if u.promises and u.key not in known]
    if not changed:
        return []
    readings = [(u.text, read_text(u.text, lang=lang)) for u in changed]
    # What only the whole text shows (the currency stands in the line before) counts too.
    whole, parts = read_text(text, lang=lang), [read_text(u.text, lang=lang) for u in units]
    rest = Reading(
        amounts=tuple(m for m in whole.amounts if all(m not in p.amounts for p in parts)),
        percentages=tuple(
            x for x in whole.percentages if all(x not in p.percentages for p in parts)
        ),
        unreadable=tuple(x for x in whole.unreadable if all(x not in p.unreadable for p in parts)),
        read_spans=whole.read_spans,
        money_spans=whole.money_spans,
    )
    readings.append((normalise(text), rest))
    found: list[Finding] = []
    for source, reading in readings:
        for money in reading.amounts:
            if _pair(money) not in amounts:
                passage = _amount_passage(source, reading, money, lang)
                detail = (
                    f"The reply promises {_digits(money)}, but nobody has approved this amount."
                    " Remove it, or write the approved amount."
                )
                found.append(_finding("amount_mismatch", detail, BLOCK, passage, money))
        for pct in reading.percentages:
            if pct not in percentages:
                detail = "The reply promises this percentage, but nobody approved it. Remove it."
                found.append(_finding("unauthorized_discount", detail, BLOCK, _percent(pct)))
        for part in reading.unreadable:
            detail = (
                "The reply promises an amount or percentage that cannot be read."
                " Write it in digits, with the currency."
            )
            found.append(_finding("unreadable_amount", detail, BLOCK, part))
    for f in commitment_number_findings(text, evidence, lang=lang):
        number, _, rest = f.detail.partition(": ")
        if not rest:  # a reference that the evidence does not hold
            detail = "The records of this ticket do not have a reference in this text. Check it."
            found.append(_finding(f.check, detail, WARNING))
        elif any(number in u.text for u in changed):
            detail = (
                "This number stands in a promise and nobody can tell what it counts."
                " Write what it is, or remove it."
            )
            found.append(_finding(f.check, detail, BLOCK, number))
    return found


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


def _amount_passage(source: str, reading: Reading, money: Money, lang: str) -> str:
    """The amount as written in `source` (the text its spans belong to), else in digits."""
    for a, b in reading.read_spans:
        for c, d in reading.money_spans:
            start, end = min(a, c), max(b, d)
            if max(a, c) - min(b, d) <= 2:
                passage = source[start:end]
                if read_text(passage, lang=lang).amounts == (money,):
                    return passage
    return _digits(money)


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
