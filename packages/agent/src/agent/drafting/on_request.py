"""A draft that a person asked for on a ticket they have taken (M8.0b; m8-plan §3).

Pure: no database, no tool, no ticket. The worker's job (`worker.suggest`) reads the facts and
stores the result; the evaluation (`evals.request`) calls `write_draft` directly.

One request to the "reasoning" role: the unchanged system prompt `draft_reply` with the addendum
`draft_on_request`, and a context in the drafter's grammar (`agent.drafting.context`) with the
person's instruction as one line of JSON, so that no text in it can look like a fact. There is no
policy verdict in it. The code checks and the model check run once and only inform the person;
nothing is written again and nothing is stopped.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any, cast

from agent.classify import human_content
from agent.drafting.context import KbBlock
from agent.drafting.decline import apply_declines
from agent.drafting.facts import Fact, render_fact
from agent.drafting.glossary import protected_terms
from agent.drafting.guard import GUARD_FAILED, code_findings
from agent.drafting.guard_model import (
    DEFAULT_TIMEOUT_S,
    GUARD_UNAVAILABLE,
    GuardOutcome,
    judge_statements,
)
from agent.drafting.guard_model import ROLE as GUARD_ROLE
from agent.drafting.models import DraftOutput
from agent.drafting.ports import name_ports
from agent.drafting.render import render_reply, split_signature
from agent.llm.cassette import CassetteMiss
from agent.llm.failures import MODEL_UNAVAILABLE, failure_reason
from agent.llm.router import ModelRouter
from agent.nodes.draft_reply import PROMPT, ROLE, DraftFailed, ask_drafter
from agent.prompt_files import load_prompt
from common.logging import get_logger
from common.reply_numbers import reply_evidence_from
from guards.output import Finding, evidence_from, pii_values

ADDENDUM = "draft_on_request"
NEUTRAL_SUBTASK = "other"  # the message has no stored intent
# why there is no draft
NOT_RECORDED = "not_recorded"  # replay mode, and nobody recorded this request
DRAFT_FAILED = "draft_failed"  # two answers that did not fit
NO_CHECK = "the model check gave no answer; read the draft with care"

_log = get_logger(__name__)


@dataclass(frozen=True)
class DraftRequest:
    subject: str
    email: str  # the buyer's text, not wrapped
    language: str  # of the reply
    facts: Sequence[Fact] = ()  # `tool:`, `derived:`, `not_found:`, `executed:`
    kb: Sequence[KbBlock] = ()
    intents: Sequence[str] = ()
    instruction: str = ""
    attachments: Sequence[tuple[str, str]] = ()  # (file name, text)
    run_date: date | None = None
    own_domains: Iterable[str] = ()
    recipient: str | None = None
    offer_english: bool = False  # the buyer's language is none of ours

    @property
    def all_facts(self) -> list[Fact]:
        return [*self.facts, *(Fact(f"kb:{k.chunk_id}", k.block) for k in self.kb)]

    @property
    def subtasks(self) -> list[str]:
        return list(dict.fromkeys(self.intents)) or [NEUTRAL_SUBTASK]


@dataclass(frozen=True)
class DraftResult:
    """`reason` says why there is no text; the text has no subject and no signature."""

    reason: str | None
    body_text: str | None = None
    findings: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    model_check: GuardOutcome | None = None  # None: the model wrote no paragraph to judge
    facts: Sequence[Fact] = ()  # what the text is judged by: of the KB texts, the cited ones


def system_text() -> str:
    return f"{load_prompt(PROMPT).text}\n\n{load_prompt(ADDENDUM).text}"


def _email(request: DraftRequest) -> str:
    subject = request.subject.strip()
    parts = [f"Subject: {subject}" if subject else "", request.email]
    return human_content("\n\n".join(p for p in parts if p), request.attachments)


def render(request: DraftRequest) -> str:
    lines = [f"[language:{request.language}]"]
    lines += [f"[subtask:{s}]" for s in request.subtasks]
    lines += ["[glossary]", *protected_terms()]
    for fact in request.all_facts:
        lines += render_fact(fact)
    if request.instruction.strip():
        line = json.dumps(" ".join(request.instruction.split()), ensure_ascii=False)
        lines += ["[instruction]", line]
    lines += ["The message to answer:", _email(request)]
    return "\n".join(lines)


def _contents(request: DraftRequest, *prefixes: str) -> list[Mapping[str, Any]]:
    return [
        cast(Mapping[str, Any], f.content)
        for f in request.facts
        if f.id.startswith(prefixes) and isinstance(cast(object, f.content), Mapping)
    ]


def _code_checks(request: DraftRequest, output: DraftOutput, body: str) -> list[Finding]:
    email = _email(request)
    cited = {c for p in output.paragraphs for c in p.citations}
    kb = [(k.block, k.lang) for k in request.kb if f"kb:{k.chunk_id}" in cited]
    try:
        evidence = evidence_from(
            executed=_contents(request, "executed:"),
            tools=_contents(request, "tool:"),
            kb=kb,
            derived=_contents(request, "derived:", "not_found:"),
        )
        numbers = reply_evidence_from(
            facts=[f.content for f in request.facts],
            kb=[block for block, _ in kb],
            buyer_texts=[email],
        )
    except Exception as err:
        _log.warning("draft_request_evidence_failed", error=type(err).__name__)
        return [Finding(GUARD_FAILED, "the evidence of the draft could not be built")]
    return code_findings(
        output=output,
        body=body,
        target_language=request.language,
        subtasks=request.subtasks,
        known_ids={f.id for f in request.all_facts},
        evidence=evidence,
        source_text="\n".join(
            [email, *(line for f in request.all_facts for line in render_fact(f))]
        ),
        recipient=request.recipient,
        own_domains=request.own_domains,
        restricted=False,  # only a verified contact's message gets a draft
        allowed_pii=pii_values(email),
        number_evidence=numbers,
    )


async def _model_check(
    models: ModelRouter,
    request: DraftRequest,
    output: DraftOutput,
    facts: Sequence[Fact],
    timeout_s: float,
) -> GuardOutcome | None:
    paragraphs = [p.text for p in output.paragraphs if p.decline is None]
    if not paragraphs:
        return None
    try:
        model = models.get(GUARD_ROLE)
    except Exception as err:
        _log.warning("draft_request_no_guard_model", error=type(err).__name__)
        return GuardOutcome(findings=(), unavailable=True)
    return await judge_statements(
        model,
        paragraphs,
        facts,
        language=request.language,
        run_date=request.run_date,
        timeout_s=timeout_s,
    )


async def write_draft(
    models: ModelRouter, request: DraftRequest, *, guard_timeout_s: float = DEFAULT_TIMEOUT_S
) -> DraftResult:
    """One draft with its findings, or the reason why there is none; never raises for a model."""
    try:
        output = await ask_drafter(
            models.get(ROLE),
            system_text(),
            render(request),
            frozenset(f.id for f in request.all_facts),
        )
    except DraftFailed:
        return DraftResult(DRAFT_FAILED)
    except CassetteMiss:
        return DraftResult(NOT_RECORDED)
    except Exception as err:
        _log.warning("draft_request_model_unavailable", error=type(err).__name__)
        return DraftResult(failure_reason(err))
    # the language is the code's decision, as in the graph
    output = apply_declines(output.model_copy(update={"language": request.language}))
    output = name_ports(output)
    rendered = render_reply(
        output,
        ticket_ref="",
        original_subject=request.subject,
        offer_english=request.offer_english,
    )
    body = split_signature(rendered.body_text)[0]
    findings = [{**f.as_dict(), "source": "code"} for f in _code_checks(request, output, body)]
    cited = {c for p in output.paragraphs for c in p.citations}
    # as for the agent's draft (`nodes.draft_reply.facts_of`)
    facts = [f for f in request.all_facts if not f.id.startswith("kb:") or f.id in cited]
    checked = await _model_check(models, request, output, facts, guard_timeout_s)
    if checked is not None:
        findings += [{**f.as_dict(), "source": "guard"} for f in checked.findings]
        if checked.unavailable:
            findings.append({"check": GUARD_UNAVAILABLE, "detail": NO_CHECK, "source": "guard"})
    return DraftResult(None, body, findings, checked, facts)


__all__ = [
    "ADDENDUM",
    "DRAFT_FAILED",
    "MODEL_UNAVAILABLE",
    "NOT_RECORDED",
    "DraftRequest",
    "DraftResult",
    "render",
    "system_text",
    "write_draft",
]
