"""The one Haiku check of the output guard (M6.2b; m6-plan "Then one structured Haiku call").

Owner ruling (change C, verbatim): "The Haiku guard can only hold a reply. It never allows an
action and never moves a route to a less restrictive one. When it is unavailable, times out or
returns an invalid structure, the reply is held with reason guard_unavailable."

- `GuardVerdict` is the whole answer: `pass` with no finding or `hold` with at least one
  (`grounding` | `tone`); nothing else, so no field can allow anything.
- `combine(code, verdict)`: the code findings stay whatever the model answers; a `grounding`
  finding becomes check `unsupported_claim`, a `tone` finding `tone`; `verdict=None` (the call
  failed, timed out or answered outside the schema) is `unavailable`, which holds.
- `guard_request(...)`: the human message (grammar in `tests/fakes/m62b_env.py`); every text of
  the draft, a tool or the knowledge base stands inside its wrapper. The guard never sees the
  buyer's address, the known-domain list or an approver role.
- `ask_guard(model, human, timeout_s)`: the call on the "fast" role,
  `with_structured_output(GuardVerdict, method="json_schema")`; None on any failure.
- `reply_text_guard(...)`: the advisory check of an approver's text for the decision API
  (change F): the same call on the text alone; it raises when the guard is unavailable (the API
  records one advisory `guard_unavailable` finding).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal, Self
from uuid import UUID

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent.prompt_files import load_prompt
from agent.sop.context import tool_result_block
from agent.untrusted import UNTRUSTED_EMAIL_TAG, neutralise, wrap_untrusted
from common.logging import get_logger
from guards.output import Finding

PROMPT = "guard_output"
ROLE: Literal["fast"] = "fast"
PARAGRAPH_TAG = "draft_paragraph"
UNSUPPORTED_CLAIM = "unsupported_claim"
TONE = "tone"
GUARD_UNAVAILABLE = "guard_unavailable"
MAX_DETAIL_CHARS = 200
DEFAULT_TIMEOUT_S = 30.0

_log = get_logger(__name__)


class GuardFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    check: Literal["grounding", "tone"]
    claim: str = Field(max_length=1000)
    detail: str = Field(max_length=1000)


class GuardVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Literal["pass", "hold"]
    findings: list[GuardFinding] = Field(max_length=20)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.verdict == "pass" and self.findings:
            raise ValueError("a pass carries no finding")
        if self.verdict == "hold" and not self.findings:
            raise ValueError("a hold names at least one finding")
        return self


@dataclass(frozen=True)
class GuardOutcome:
    findings: tuple[Finding, ...]
    unavailable: bool

    @property
    def hold(self) -> bool:
        return self.unavailable or bool(self.findings)


def _detail(text: str) -> str:
    # stored in JSONB, which cannot hold a NUL (a lone surrogate never parses into the model)
    return " ".join(text.replace("\x00", " ").split())[:MAX_DETAIL_CHARS]


def model_findings(verdict: GuardVerdict) -> list[Finding]:
    return [
        Finding(UNSUPPORTED_CLAIM if f.check == "grounding" else TONE, _detail(f.detail))
        for f in verdict.findings
    ]


def combine(code: Sequence[Finding], verdict: GuardVerdict | None) -> GuardOutcome:
    """Change C: the model can only add to a hold."""
    found = list(dict.fromkeys(code))
    if verdict is None:
        return GuardOutcome(findings=tuple(found), unavailable=True)
    for finding in model_findings(verdict):
        if finding not in found:
            found.append(finding)
    return GuardOutcome(findings=tuple(found), unavailable=False)


# --- the request ------------------------------------------------------------------------------
@dataclass(frozen=True)
class GuardParagraph:
    text: str
    citations: Sequence[str] = ()


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def guard_request(
    *,
    target_language: str | None,
    subtasks: Sequence[str],
    paragraphs: Sequence[GuardParagraph],
    verdicts: Sequence[tuple[str, Mapping[str, Any]]] = (),
    tools: Sequence[tuple[str, Any]] = (),
    kb: Sequence[tuple[str, str]] = (),
    run_date: date | None = None,
    derived: Sequence[tuple[str, Mapping[str, Any]]] = (),
    executed: Sequence[Mapping[str, Any]] = (),
) -> str:
    """`tools` are (tag, typed result); `kb` are (chunk id, its `<retrieved_document>` block).
    M6.5c: `run_date` (the date of the run's clock) stands right after `[guard:output]`, so the
    guard judges dates against it; nothing when None. M6.5b: `derived` are (citation id, the
    fact's JSON) of the facts code built (an open balance, a not-found statement). `executed`
    (lead ruling 2026-12-22): the run's executed actions; each one a paragraph cites
    (`executed:<action_type>`) is printed as `[executed:<action_type>]` with the same JSON the
    drafter saw; a request citing none is byte-identical to one without the argument."""
    lines = ["[guard:output]"]
    if run_date is not None:
        lines.append(f"[run_date:{run_date.isoformat()}]")
    if target_language:
        lines.append(f"[target_language:{target_language}]")
    lines += [f"[subtask:{s}]" for s in subtasks]
    for n, paragraph in enumerate(paragraphs, start=1):
        text = neutralise(paragraph.text, UNTRUSTED_EMAIL_TAG)
        lines += [f"[paragraph:{n}]", wrap_untrusted(text, PARAGRAPH_TAG)]
        lines += [f"[cited:{n}:{c}]" for c in paragraph.citations]
    for intent, verdict in verdicts:
        lines += [f"[verdict:{intent}]", _json(verdict)]
    for tag, content in tools:
        lines += [f"[tool:{tag}]", tool_result_block(content)]
    for chunk_id, block in kb:
        lines += [f"[kb:{chunk_id}]", block]
    for tag, content in derived:
        lines += [f"[{tag}]", _json(dict(content))]
    cited = {c for paragraph in paragraphs for c in paragraph.citations}
    for action in executed:
        tag = f"executed:{action['action_type']}"
        if tag in cited:
            lines += [f"[{tag}]", _json(dict(action))]
    return "\n".join(lines)


async def ask_guard(model: BaseChatModel, human: str, timeout_s: float) -> GuardVerdict | None:
    """One structured call; None when it fails, times out or answers outside the schema."""
    try:
        prompt = load_prompt(PROMPT)
        structured = model.with_structured_output(GuardVerdict, method="json_schema")
        answer: Any = await asyncio.wait_for(
            structured.ainvoke([SystemMessage(content=prompt.text), HumanMessage(content=human)]),
            timeout=timeout_s,
        )
        return answer if isinstance(answer, GuardVerdict) else GuardVerdict.model_validate(answer)
    except Exception as err:  # outage, timeout, invalid structure: all hold (change C)
        _log.warning("output_guard_unavailable", error=type(err).__name__)
        return None


# --- the advisory check of an approver's text (change F) ---------------------------------------
ReplyGuard = Callable[..., Awaitable[list[dict[str, str]]]]


class GuardUnavailable(Exception):
    """The Haiku check of a human's text could not be made."""


def reply_text_guard(
    model_of: Callable[[], BaseChatModel], *, timeout_s: float = DEFAULT_TIMEOUT_S
) -> ReplyGuard:
    """`await guard(body_text, ticket_id=..., message_id=...) -> [{check, detail}]`; raises
    `GuardUnavailable` when no answer could be had. `model_of()` gives the "fast" model (it may
    raise: no model in this mode)."""

    async def guard(body_text: str, *, ticket_id: UUID, message_id: UUID) -> list[dict[str, str]]:
        del ticket_id, message_id  # the check reads the text alone
        try:
            model = model_of()
        except Exception as err:
            raise GuardUnavailable(type(err).__name__) from None
        human = guard_request(
            target_language=None, subtasks=(), paragraphs=[GuardParagraph(body_text)]
        )
        verdict = await ask_guard(model, human, timeout_s)
        if verdict is None:
            raise GuardUnavailable("no valid answer")
        return [f.as_dict() for f in model_findings(verdict)]

    return guard


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "GUARD_UNAVAILABLE",
    "TONE",
    "UNSUPPORTED_CLAIM",
    "GuardFinding",
    "GuardOutcome",
    "GuardParagraph",
    "GuardUnavailable",
    "GuardVerdict",
    "ReplyGuard",
    "ask_guard",
    "combine",
    "guard_request",
    "model_findings",
    "reply_text_guard",
]
