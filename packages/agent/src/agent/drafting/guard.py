"""The code checks of `guard_output` (M6.2b, m6-plan "Checks run by code"), all in one call.

Order: coverage of every subtask (`uncovered_subtask`), cited ids (`unknown_citation`), the
commitments of change B (`guards.output.commitment_findings`), internal data, PII of other
parties, account data when the recipient is restricted (an unverified or look-alike sender),
language and glossary; M6.5a: follow-up wording without a handoff
(`agent.drafting.followup`). Every finding is a `guards.output.Finding`; a detail names a kind, an
intent or an amount in minor units, never the text it found.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from decimal import Decimal

from agent.drafting.checks import (
    glossary_findings,
    language_findings,
    uncovered_subtasks,
    unknown_citations,
)
from agent.drafting.followup import follow_up_findings
from agent.drafting.models import DraftOutput
from common.logging import get_logger
from common.number_evidence import (
    UNTRACED_NUMBER,
    NumberEvidence,
    untraced_numbers,
    without_specific,
)
from guards.output import (
    Evidence,
    Finding,
    Pair,
    account_data_findings,
    commitment_findings,
    internal_data_findings,
    pii_findings,
    unreadable_amount_findings,
    unreadable_date_findings,
)

UNCOVERED_SUBTASK = "uncovered_subtask"
GUARD_FAILED = "guard_failed"  # S4: a code check raised
_log = get_logger(__name__)
UNKNOWN_CITATION = "unknown_citation"


def code_findings(
    *,
    output: DraftOutput,
    body: str,
    target_language: str,
    subtasks: Sequence[str],
    known_ids: Collection[str],
    evidence: Evidence,
    source_text: str,
    recipient: str | None,
    own_domains: Iterable[str],
    restricted: bool,
    supplier_names: Iterable[str] = (),
    allowed_pii: Iterable[str] = (),
    superseded: Iterable[Pair] = (),
    number_evidence: NumberEvidence | None = None,
) -> list[Finding]:
    """The code checks of a draft. Evidence rule v2, S4: a check that raises is one
    `guard_failed` finding, so the draft is redrafted once and then held; it never fails the
    run."""
    try:
        return _code_findings(
            output=output,
            body=body,
            target_language=target_language,
            subtasks=subtasks,
            known_ids=known_ids,
            evidence=evidence,
            source_text=source_text,
            recipient=recipient,
            own_domains=tuple(own_domains),
            restricted=restricted,
            supplier_names=supplier_names,
            allowed_pii=allowed_pii,
            superseded=superseded,
            number_evidence=number_evidence,
        )
    except Exception as err:  # S4
        _log.warning("code_findings_failed", error=type(err).__name__)
        return [Finding(GUARD_FAILED, "the code checks of the draft failed")]


def _code_findings(
    *,
    output: DraftOutput,
    body: str,
    target_language: str,
    subtasks: Sequence[str],
    known_ids: Collection[str],
    evidence: Evidence,
    source_text: str,
    recipient: str | None,
    own_domains: tuple[str, ...],
    restricted: bool,
    supplier_names: Iterable[str],
    allowed_pii: Iterable[str],
    superseded: Iterable[Pair],
    number_evidence: NumberEvidence | None,
) -> list[Finding]:
    findings: list[Finding] = [
        Finding(UNCOVERED_SUBTASK, f"no paragraph answers the subtask {intent}")
        for intent in uncovered_subtasks(output, subtasks)
    ]
    unknown = unknown_citations(output, known_ids)
    if unknown:
        findings.append(
            Finding(UNKNOWN_CITATION, f"{len(unknown)} cited id(s) are not in the context")
        )
    declared = [c.model_dump() for c in output.commitments]
    committed = commitment_findings(body, declared, evidence, superseded=superseded)
    findings += committed
    unreadable = unreadable_amount_findings(body)  # M6 gate round 1: never guessed
    unreadable_date = unreadable_date_findings(body)  # M6 gate round 2: never guessed
    if number_evidence is not None:  # M6 gate 3: every number comes from the run's evidence
        findings += untraced_number_findings(
            output,
            number_evidence,
            committed=committed,
            unreadable=bool(unreadable),
            unreadable_date=bool(unreadable_date),
            own_domains=own_domains,
        )
    findings += unreadable
    findings += unreadable_date
    findings += internal_data_findings(body, supplier_names=supplier_names)
    findings += pii_findings(
        body, recipient=recipient, own_domains=own_domains, allowed=allowed_pii
    )
    if restricted:
        findings += account_data_findings(body, evidence=number_evidence)
    findings += language_findings(body, target_language)
    findings += glossary_findings(body, source_text)
    findings += follow_up_findings(body, language=target_language, handoff=output.handoff)
    return list(dict.fromkeys(findings))


def untraced_number_findings(
    output: DraftOutput,
    evidence: NumberEvidence,
    *,
    committed: Sequence[Finding] = (),
    unreadable: bool = False,
    unreadable_date: bool = False,
    own_domains: Iterable[str] = (),
) -> list[Finding]:
    """M6 gate round 3 (ruling R6): the numbers of the model-written paragraphs that the run's
    evidence does not hold; the sentences code writes (a decline, the signature, the offer to
    continue in English) are not checked. Lead ruling A7: a number the commitments check
    (`committed`) or the unreadable-amount check already names gets no second finding."""
    text = "\n\n".join(p.text for p in output.paragraphs if not p.decline)
    amounts: set[tuple[int, str]] = set()
    percentages: set[Decimal] = set()
    for f in committed:
        if (m := _NAMED_AMOUNT.match(f.detail)) is not None:
            amounts.add((int(m[2]), m[1]))
        elif (p := _NAMED_PERCENTAGE.match(f.detail)) is not None:
            percentages.add(Decimal(p[1]))
    items = without_specific(
        untraced_numbers(text, evidence, own_domains=own_domains),
        amounts=amounts,
        percentages=percentages,
        unreadable=unreadable,
        unreadable_date=unreadable_date,
    )
    return [Finding(UNTRACED_NUMBER, u.detail) for u in items]


# how the commitments check names an amount and a percentage (`guards.output`)
_NAMED_AMOUNT = re.compile(r"(?:declared )?([A-Z]{3}) (\d+) \(minor units\)")
_NAMED_PERCENTAGE = re.compile(r"a percentage of (\S+) (?:is promised|has no source)")


__all__ = [
    "GUARD_FAILED",
    "UNCOVERED_SUBTASK",
    "UNKNOWN_CITATION",
    "code_findings",
    "untraced_number_findings",
]
