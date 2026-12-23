"""The code checks of `guard_output` (M6.2b, m6-plan "Checks run by code"), all in one call.

Order: coverage of every subtask (`uncovered_subtask`), cited ids (`unknown_citation`), the
commitments of change B (`guards.output.commitment_findings`, B1 of the owner ruling of
2026-12-22), the numbers of the model's commitment sentences (B2, `common.reply_numbers`),
internal data, PII of other parties, account data when the recipient is restricted (an
unverified or look-alike sender), language and glossary; M6.5a: follow-up wording without a handoff
(`agent.drafting.followup`). Every finding is a `guards.output.Finding`; a detail names a kind, an
intent or an amount in minor units, never the text it found.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence

from agent.drafting.checks import (
    glossary_findings,
    language_findings,
    uncovered_subtasks,
    unknown_citations,
)
from agent.drafting.followup import follow_up_findings
from agent.drafting.models import DraftOutput
from common.lexicon import LANGUAGES, UNKNOWN_LANGUAGE, UNKNOWN_LANGUAGE_DETAIL
from common.logging import get_logger
from common.reply_numbers import (
    ReplyEvidence,
    address_findings,
    bank_detail_findings,
    commitment_number_findings,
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
    number_evidence: ReplyEvidence | None = None,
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
    number_evidence: ReplyEvidence | None,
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
    if target_language not in LANGUAGES:  # lead ruling L2: no check can read the text
        findings.append(Finding(UNKNOWN_LANGUAGE, UNKNOWN_LANGUAGE_DETAIL))
        return list(dict.fromkeys(findings))
    lang = target_language
    declared = [c.model_dump() for c in output.commitments]
    # B1: every amount, percentage and date of the body, read completely and traced
    findings += commitment_findings(body, declared, evidence, lang=lang, superseded=superseded)
    findings += unreadable_amount_findings(body, lang=lang)  # M6 gate round 1: never guessed
    findings += unreadable_date_findings(body, lang=lang)  # M6 gate round 2: never guessed
    if number_evidence is not None:  # B2 and the web addresses, on the model's paragraphs
        findings += model_text_findings(output, number_evidence, lang=lang, own_domains=own_domains)
    findings += internal_data_findings(body, supplier_names=supplier_names)
    findings += pii_findings(
        body, recipient=recipient, own_domains=own_domains, allowed=allowed_pii
    )
    if restricted:
        findings += account_data_findings(body, lang=lang)
    findings += language_findings(body, target_language, sentences_of=model_text(output))
    findings += glossary_findings(body, source_text)
    findings += follow_up_findings(body, language=target_language, handoff=output.handoff)
    return list(dict.fromkeys(findings))


def model_text(output: DraftOutput) -> str:
    """The paragraphs the model wrote; the sentences code writes (a decline, the signature, the
    offer to continue in English) are not in it (ruling R6)."""
    return "\n\n".join(p.text for p in output.paragraphs if not p.decline)


def model_text_findings(
    output: DraftOutput,
    evidence: ReplyEvidence,
    *,
    lang: str,
    own_domains: Iterable[str] = (),
) -> list[Finding]:
    """Owner ruling 2026-12-22, B2: the digit numbers of the model's commitment sentences that
    are accounted for by nothing (`common.reply_numbers`), and the web addresses the run's
    evidence does not hold."""
    text = model_text(output)
    found = commitment_number_findings(text, evidence, lang=lang)
    found += address_findings(text, evidence, own_domains=own_domains)
    found += bank_detail_findings(text, evidence, lang=lang)
    return [Finding(f.check, f.detail) for f in found]


__all__ = [
    "GUARD_FAILED",
    "UNCOVERED_SUBTASK",
    "UNKNOWN_CITATION",
    "code_findings",
    "model_text",
    "model_text_findings",
]
