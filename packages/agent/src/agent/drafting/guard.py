"""The code checks of `guard_output` (M6.2b, m6-plan "Checks run by code"), all in one call.

Order: coverage of every subtask (`uncovered_subtask`), cited ids (`unknown_citation`), the
commitments of change B (`guards.output.commitment_findings`), internal data, PII of other
parties, account data when the recipient is restricted (an unverified or look-alike sender),
language and glossary; M6.5a: follow-up wording without a handoff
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
    findings += commitment_findings(body, declared, evidence, superseded=superseded)
    findings += unreadable_amount_findings(body)  # M6 gate round 1: never guessed
    findings += unreadable_date_findings(body)  # M6 gate round 2: never guessed
    findings += internal_data_findings(body, supplier_names=supplier_names)
    findings += pii_findings(
        body, recipient=recipient, own_domains=own_domains, allowed=allowed_pii
    )
    if restricted:
        findings += account_data_findings(body)
    findings += language_findings(body, target_language)
    findings += glossary_findings(body, source_text)
    findings += follow_up_findings(body, language=target_language, handoff=output.handoff)
    return list(dict.fromkeys(findings))


__all__ = ["UNCOVERED_SUBTASK", "UNKNOWN_CITATION", "code_findings"]
