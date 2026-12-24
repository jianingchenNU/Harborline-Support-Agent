"""The model check of a reply (M8.0; M6.2b before): one structured call on the "fast" role.

The model gets the paragraphs a model or a person wrote and the facts of the run
(`agent.drafting.facts`), and answers one entry per statement: its quote, its kind, the id of the
fact it rests on and whether that fact supports it. Code decides (`findings_of`): a statement that
is not supported, that names a fact that is not there, or that speaks of money, a discount, a date
or an action without naming a fact, is `unsupported_claim`; a tone problem is `tone`.

Owner ruling (M6 change C): "The Haiku guard can only hold a reply. It never allows an action and
never moves a route to a less restrictive one. When it is unavailable, times out or returns an
invalid structure, the reply is held with reason guard_unavailable."

- `judge_statements(...)`: request, call and decision; `unavailable` when no valid answer came.
- `reply_text_guard(...)`: the same check for the decision API, where a person's text is only
  advised on (change F); it raises when no answer came.

Every text of the draft, a tool or the knowledge base stands inside its wrapper. The check never
sees the buyer's address, the known-domain list or an approver role.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field

from agent.drafting.facts import Fact, render_fact
from agent.llm.failures import budget_refused
from agent.llm.ledger import BudgetRefused
from agent.prompt_files import load_prompt
from agent.untrusted import UNTRUSTED_EMAIL_TAG, neutralise, wrap_untrusted
from common.logging import get_logger
from common.time import utcnow
from guards.output import Finding

PROMPT = "guard_output"
ROLE: Literal["fast"] = "fast"
PARAGRAPH_TAG = "draft_paragraph"
UNSUPPORTED_CLAIM = "unsupported_claim"
TONE = "tone"
GUARD_UNAVAILABLE = "guard_unavailable"
MAX_DETAIL_CHARS = 200
MAX_QUOTE_CHARS = 80
DEFAULT_TIMEOUT_S = 30.0

_log = get_logger(__name__)


class Statement(BaseModel):
    """One statement of the text. The reason stands before the answer, so it is given first."""

    model_config = ConfigDict(extra="forbid")

    quote: str = Field(max_length=1000)
    kind: Literal["money", "discount", "date", "action", "other"]
    fact: str | None = Field(max_length=300)
    reason: str = Field(max_length=1000)
    supported: bool


class ToneProblem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quote: str = Field(max_length=1000)
    detail: str = Field(max_length=1000)


class GuardVerdict(BaseModel):
    """The whole answer; it has no field that could allow anything."""

    model_config = ConfigDict(extra="forbid")

    statements: list[Statement] = Field(max_length=60)
    tone: list[ToneProblem] = Field(max_length=20)


@dataclass(frozen=True)
class GuardOutcome:
    findings: tuple[Finding, ...]
    unavailable: bool
    no_budget: bool = False  # unavailable because there is no money left for the call

    @property
    def hold(self) -> bool:
        return self.unavailable or bool(self.findings)


def _detail(text: str) -> str:
    # stored in JSONB, which cannot hold a NUL (a lone surrogate never parses into the model)
    return " ".join(text.replace("\x00", " ").split())[:MAX_DETAIL_CHARS]


def _quoted(quote: str, why: str) -> str:
    return _detail(f'"{" ".join(quote.split())[:MAX_QUOTE_CHARS]}": {why}')


def _names_a_fact(named: str, fact_ids: frozenset[str]) -> bool:
    """The id as given, in its brackets, or without its kind ("t1" for "tool:t1") when exactly
    one fact ends so."""
    named = named.strip("[] ")
    return named in fact_ids or sum(i.partition(":")[2] == named for i in fact_ids) == 1


def _problem(statement: Statement, fact_ids: frozenset[str]) -> str | None:
    if not statement.supported:
        return statement.reason
    if statement.fact is not None and not _names_a_fact(statement.fact, fact_ids):
        return "it names a fact that is not there"
    if statement.fact is None and statement.kind != "other":
        return "it names no fact"
    return None


def findings_of(verdict: GuardVerdict, fact_ids: frozenset[str]) -> list[Finding]:
    """Code decides what the answer means."""
    found = [
        Finding(UNSUPPORTED_CLAIM, _quoted(s.quote, why))
        for s in verdict.statements
        if (why := _problem(s, fact_ids)) is not None
    ]
    found += [Finding(TONE, _quoted(t.quote, t.detail)) for t in verdict.tone]
    return list(dict.fromkeys(found))


def guard_request(
    paragraphs: Sequence[str],
    facts: Sequence[Fact],
    *,
    language: str | None = None,
    run_date: date | None = None,
) -> str:
    lines = ["[guard:output]"]
    if run_date is not None:
        lines.append(f"[run_date:{run_date.isoformat()}]")
    if language:
        lines.append(f"[target_language:{language}]")
    for n, text in enumerate(paragraphs, start=1):
        clean = neutralise(text, UNTRUSTED_EMAIL_TAG)
        lines += [f"[paragraph:{n}]", wrap_untrusted(clean, PARAGRAPH_TAG)]
    for fact in facts:
        lines += render_fact(fact)
    return "\n".join(lines)


async def ask_guard(model: BaseChatModel, human: str, timeout_s: float) -> GuardVerdict | None:
    """One structured call; None when it fails, times out or answers outside the schema.
    `BudgetRefused` propagates: the call was not made."""
    try:
        prompt = load_prompt(PROMPT)
        structured = model.with_structured_output(GuardVerdict, method="json_schema")
        answer: Any = await asyncio.wait_for(
            structured.ainvoke([SystemMessage(content=prompt.text), HumanMessage(content=human)]),
            timeout=timeout_s,
        )
        return answer if isinstance(answer, GuardVerdict) else GuardVerdict.model_validate(answer)
    except Exception as err:  # outage, timeout, invalid structure: all hold (change C)
        if budget_refused(err):
            raise
        _log.warning("output_guard_unavailable", error=type(err).__name__)
        return None


async def judge_statements(
    model: BaseChatModel,
    paragraphs: Sequence[str],
    facts: Sequence[Fact],
    *,
    language: str | None = None,
    run_date: date | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> GuardOutcome:
    human = guard_request(paragraphs, facts, language=language, run_date=run_date)
    try:
        verdict = await ask_guard(model, human, timeout_s)
    except BudgetRefused:
        return GuardOutcome(findings=(), unavailable=True, no_budget=True)
    if verdict is None or not (verdict.statements or verdict.tone):
        # the prompt asks for every statement: an empty answer has checked nothing
        return GuardOutcome(findings=(), unavailable=True)
    ids = frozenset(f.id for f in facts)
    return GuardOutcome(findings=tuple(findings_of(verdict, ids)), unavailable=False)


# --- the advice on a person's text (change F) ---------------------------------------------------
ReplyGuard = Callable[..., Awaitable[list[dict[str, str]]]]


class GuardUnavailable(Exception):
    """The model check of a person's text could not be made."""


def reply_text_guard(
    model_of: Callable[[], BaseChatModel],
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    clock: Callable[[], datetime] = utcnow,
) -> ReplyGuard:
    """`await guard(body_text, ticket_id=..., message_id=..., facts=...) -> [{check, detail}]`;
    raises `GuardUnavailable` when no answer could be had. `model_of()` gives the "fast" model (it
    may raise: no model in this mode)."""

    async def guard(
        body_text: str, *, ticket_id: UUID, message_id: UUID, facts: Sequence[Fact] = ()
    ) -> list[dict[str, str]]:
        del ticket_id, message_id
        try:
            model = model_of()
        except Exception as err:
            raise GuardUnavailable(type(err).__name__) from None
        outcome = await judge_statements(
            model, [body_text], facts, run_date=clock().date(), timeout_s=timeout_s
        )
        if outcome.unavailable:
            raise GuardUnavailable("no valid answer")
        return [f.as_dict() for f in outcome.findings]

    return guard


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "GUARD_UNAVAILABLE",
    "TONE",
    "UNSUPPORTED_CLAIM",
    "GuardOutcome",
    "GuardUnavailable",
    "GuardVerdict",
    "ReplyGuard",
    "Statement",
    "ToneProblem",
    "ask_guard",
    "findings_of",
    "guard_request",
    "judge_statements",
    "reply_text_guard",
]
