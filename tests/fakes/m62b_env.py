"""Environment of the M6.2b tests (the output guards). Fake models only: no model call, no network.

Owner rulings these tests rest on (quoted):
- change B: "Commitments check does not rely on what the drafter declares: code extracts every
  money amount, percentage and date from the rendered body; each must trace to the verdict, a
  typed tool result or a cited KB chunk, and anything else is a finding; the declared list is
  compared with the extracted one, and a difference is a finding."
- change C: "The Haiku guard can only hold a reply. It never allows an action and never moves a
  route to a less restrictive one. When it is unavailable, times out or returns an invalid
  structure, the reply is held with reason guard_unavailable. A test for each."
- change F: "Approver-edited reply text: the code checks block (422 with the findings; nothing
  stored as approved); the Haiku check on a human's text is advisory (stored and shown, not
  blocking); the decision event records that the text was edited and by whom."
- rules: "a process statement is never a promise; the known-domain list never reaches any sink."

THE INTERFACE THESE TESTS FIX for the implementer (m6-plan "M6.2b" leaves it open; every name
below is covered by a test).

Pure checks, `guards.output` (packages/guards; no model, HTTP or agent import, so the decision API
can use it too):
- `Finding(check: str, detail: str)` frozen dataclass, `.as_dict()` -> {"check", "detail"}.
  A detail names a kind and a minor-unit amount, never the text it found (no PII in a detail).
- `extract_amounts(text) -> list[Money]`, `extract_percentages(text) -> list[Decimal]`,
  `extract_dates(text) -> list[DateRef]` with `DateRef(year: int | None, month, day)`: ISO dates,
  "21 December 2026", "December 21, 2026", "21.12.2026", "21/12/2026" (day first) and the month
  names of en/de/fr/es/it/nl/pt; a date without a year has year None.
- `Evidence(authorised, informational, percentages, dates)` and
  `evidence_from(*, verdicts=(), executed=(), tools=(), kb_texts=()) -> Evidence`:
  `authorised` = the `computed.eligible_amount` of each verdict view (the dicts of
  `draft_reply._verdict_view`) and each executed action {amount_minor, currency}; `informational`
  = every Money-shaped dict ({amount_minor, currency}) anywhere in the typed tool results and
  every amount written in a cited KB text; `percentages` and `dates` = those of tool strings,
  verdict strings and KB texts. Other verdict amounts (e.g. `requested_amount`) authorise nothing.
- `commitment_findings(body, declared, evidence, *, superseded=()) -> list[Finding]` where
  `declared` = [{kind, amount_minor, currency}]. Checks: `amount_mismatch` (an amount of the body
  that is in neither set), `unauthorized_discount` (a percentage not in the evidence),
  `untraced_commitment` (a date not in the evidence), `declared_vs_extracted` (a declared amount
  the body does not state, or an authorised amount the body states without declaring it; an
  informational amount needs no declaration), `superseded_amount` (an amount of `superseded`
  in the body, also when another source carries it).
- `pii_findings(body, *, recipient, own_domains=(), allowed=()) -> list[Finding]`: check
  `other_party_pii` for an email, phone number, valid IBAN or street address that is not the
  recipient's, ours (`own_domains` incl. subdomains) or in `allowed`.
- `account_data_findings(body, *, known_refs=()) -> list[Finding]`: check `account_data` for any
  money amount, date, SO number, B/L number or `known_refs` entry (a reply to an unverified or
  look-alike sender may carry none).
- `internal_data_findings(text, *, supplier_names=()) -> list[Finding]`: check `internal_data`
  (the denylist of plan 8: cost price, margin, supplier names, internal notes, tool and system
  names, rule ids).

Agent side:
- `agent.drafting.checks.language_findings(body, target) -> list[Finding]` (`wrong_language`),
  `glossary_findings(body, source) -> list[Finding]` (`glossary_term_altered`: a term of the
  glossary that the source states exactly and the body writes in another casing; and
  `identifier_altered`: an SO number or B/L number of the body that the source does not carry).
- `agent.drafting.guard.code_findings(*, output, body, target_language, subtasks, known_ids,
  evidence, source_text, recipient, own_domains, restricted, supplier_names=(), allowed_pii=(),
  superseded=()) -> list[Finding]`: all code checks (coverage `uncovered_subtask`,
  `unknown_citation` and every check above).
- `agent.drafting.guard_model` (M8.0): `GuardVerdict(statements, tone)`; a statement is {quote,
  kind, fact, reason, supported}. `findings_of(verdict, fact_ids)` makes the findings:
  `unsupported_claim` for a statement that is not supported, that names no fact although it is
  about money, a discount, a date or an action, or that names a fact that is not there; `tone`
  for a tone problem. `GuardOutcome(findings, unavailable)` has `.hold`; a failed call is
  `unavailable`.
- `agent.nodes.guard_output.is_restricted(state) -> bool`: True for a run whose sender is not a
  verified contact of a buyer or carries `lookalike_domain` among its reasons.
- prompt `packages/agent/prompts/guard_output.md` (version header; "a process statement is never
  a promise"; the guard only holds).

The Haiku call (role "fast", `with_structured_output(GuardVerdict, method="json_schema")`), once
per `guard_output` pass that the code checks pass (lead ruling: a code finding goes straight to the
redraft or to guard_failed, with no Haiku call). Its human message (every tag at the start of its
own line; the guard never sees the buyer's address, the known-domain list or an approver role):
    [guard:output]
    [run_date:<date>]
    [target_language:<code>]
    [paragraph:<n>]                    then one <draft_paragraph> block (1-based); a paragraph code
                                       wrote (a declined internal question) is left out
    every fact of the run (M8.0, `agent.drafting.facts`): [verdict:<intent>], [executed:<action>],
    [approved:<action>], [tool:<id>], [derived:...], [not_found:...], [kb:<chunk_id>]
  The buyer's email, if included at all, only inside <untrusted_email>.

Graph (`agent.graph`): `draft_reply -> guard_output`; `guard_output -> draft_reply` when the pass
has findings and none was redone yet (state `guard_findings`: [{check, detail, source}], cleared
by a clean pass; `guard_attempts`: int passes of this round); `guard_output -> human_review` with
review reason `guard_failed` (a second failing pass) or `guard_unavailable` (the Haiku call
failed, timed out or answered an invalid structure; never a redraft); otherwise the M6.1 routes.
An earlier review reason of the run is kept (`unverified_sender`, `needs_info`, ...). A hold marks
the draft `held`, writes event `draft.held` {draft_id, reason} and enters neither `send_gate` nor
`send_reply`. A redraft puts `[finding:<check>]` + one detail line per finding into the drafter's
context; nothing of the buyer's text. `GraphDeps.guard_timeout_s: float` bounds the Haiku call.
A pass with a code finding makes no Haiku call, so `guard_unavailable` can only follow a
code-clean pass.

Storage (migration 0009): `app.reply_drafts.findings jsonb not null default '[]'`: [{check,
detail, source: "code" | "guard"}] of the pass that judged that version ([] when clean; a
guard hold stores `guard_unavailable` with source "guard"). GET /v1/approvals/{id} returns the
findings in `draft_reply.findings`.

Decision API (change F): `api.app.create_app(..., reply_guard=<async callable>)`; the callable is
`await reply_guard(body_text, ticket_id=..., message_id=...) -> list[{check, detail}]` (the Haiku
check of the human's text); it is awaited only after the code checks passed; an exception or a
timeout is stored as one advisory finding `guard_unavailable`; the findings are stored on the new
`approved` draft version with source "guard" and never change the response (200).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.runnables import Runnable, RunnableLambda

from fakes import fake_chat_model as fcm
from fakes.fake_chat_model import FakeResponse
from fakes.per_object import PerObject

REPO = Path(__file__).resolve().parents[2]
GUARD_PROMPT = REPO / "packages" / "agent" / "prompts" / "guard_output.md"
GUARD_SCHEMA = "GuardVerdict"
TAG = re.compile(r"^\[(?P<kind>[a-z_]+)(?::(?P<id>[^\]\s]+))?\]", re.MULTILINE)
PARAGRAPH_BLOCK = re.compile(r"<draft_paragraph>(.*?)</draft_paragraph>", re.DOTALL | re.IGNORECASE)
EMAIL_BLOCK = re.compile(r"<untrusted_email>(.*?)</untrusted_email>", re.DOTALL | re.IGNORECASE)
ATTACHMENT_BLOCK = re.compile(
    r"<untrusted_attachment(?:\s[^>]*)?>(.*?)</untrusted_attachment>", re.DOTALL | re.IGNORECASE
)
TOOL_BLOCK = re.compile(
    r"<untrusted_tool_result>(.*?)</untrusted_tool_result>", re.DOTALL | re.IGNORECASE
)
KB_BLOCK = re.compile(r"<retrieved_document>(.*?)</retrieved_document>", re.DOTALL | re.IGNORECASE)
GUARD_WRAPPERS = (PARAGRAPH_BLOCK, EMAIL_BLOCK, ATTACHMENT_BLOCK, TOOL_BLOCK, KB_BLOCK)

HANG = "hang"  # a guard answer that never comes (the node's timeout must fire)


# --- what the Haiku guard was sent ------------------------------------------------------------
@dataclass(frozen=True)
class GuardContext:
    text: str
    system: str
    paragraphs: dict[int, str]
    cited: dict[int, tuple[str, ...]]
    subtasks: tuple[str, ...]
    tools: tuple[str, ...]
    kbs: tuple[str, ...]
    target_language: str | None

    @property
    def all_cited(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(c for n in sorted(self.cited) for c in self.cited[n]))


def _human(messages: Sequence[BaseMessage]) -> str:
    return "\n".join(str(m.content) for m in messages if m.type != "system")


def _system(messages: Sequence[BaseMessage]) -> str:
    return "\n".join(str(m.content) for m in messages if m.type == "system")


def outside_guard_wrappers(text: str) -> str:
    for pattern in GUARD_WRAPPERS:
        text = pattern.sub("", text)
    return text


def parse_guard(messages: Sequence[BaseMessage]) -> GuardContext:
    body = _human(messages)
    tags = [(m["kind"], m["id"] or "") for m in TAG.finditer(body)]
    blocks = PARAGRAPH_BLOCK.findall(body)
    numbers = [int(i) for k, i in tags if k == "paragraph" and i.isdigit()]
    cited: dict[int, list[str]] = {}
    for kind, ident in tags:
        if kind == "cited":
            n, _, ref = ident.partition(":")
            if n.isdigit():
                cited.setdefault(int(n), []).append(ref)
    languages = [i for k, i in tags if k == "target_language"]
    return GuardContext(
        text=body,
        system=_system(messages),
        paragraphs={n: blocks[i].strip() for i, n in enumerate(numbers) if i < len(blocks)},
        cited={n: tuple(v) for n, v in cited.items()},
        subtasks=tuple(dict.fromkeys(i for k, i in tags if k == "subtask")),
        tools=tuple(dict.fromkeys(i for k, i in tags if k == "tool")),
        kbs=tuple(dict.fromkeys(i for k, i in tags if k == "kb")),
        target_language=languages[0] if languages else None,
    )


def is_guard_call(messages: Sequence[BaseMessage]) -> bool:
    return re.search(r"^\[guard:output\]", _human(messages), re.MULTILINE) is not None


# --- answers ------------------------------------------------------------------------------------
def passing() -> dict[str, Any]:
    thanks = {"quote": "Thank you", "kind": "other", "fact": None, "supported": True, "reason": "-"}
    return {"statements": [thanks], "tone": []}


def hold(check: str = "grounding", claim: str = "a claim", detail: str = "not supported") -> Any:
    if check == "tone":
        return {"statements": [], "tone": [{"quote": claim, "detail": detail}]}
    unsupported = {
        "quote": claim, "kind": "other", "fact": None, "reason": detail, "supported": False
    }  # fmt: skip
    return {"statements": [unsupported], "tone": []}


GuardAnswer = Mapping[str, Any] | Callable[[GuardContext], Mapping[str, Any]] | FakeResponse | str

# scripted answers (consumed per model, in order; the last one repeats); empty = always pass
GUARD_ANSWERS: list[GuardAnswer] = []
GUARD_REQUESTS: PerObject[list[list[BaseMessage]]] = PerObject()


def script_guard(*answers: GuardAnswer) -> None:
    """The Haiku guard's answers for every fake model of the test, in order (a dict, a callable of
    the parsed request, a `FakeResponse` for an outage or a raw invalid body, or `HANG`)."""
    GUARD_ANSWERS[:] = list(answers)


def reset_guard() -> None:
    GUARD_ANSWERS.clear()
    GUARD_REQUESTS.clear()


def guard_requests(model: Any) -> list[list[BaseMessage]]:
    """Every request the Haiku guard sent through `model` (not counted in `model.calls`)."""
    return GUARD_REQUESTS.get(model, []) or []


def guard_runnable(model: Any, schema: Any, include_raw: bool) -> Runnable[Any, Any]:
    """What `FakeChatModel.with_structured_output(GuardVerdict, ...)` returns."""

    async def arun(value: Any) -> Any:
        messages = list(value) if isinstance(value, list) else [value]
        sent = GUARD_REQUESTS.setdefault(model, list)
        sent.append(messages)
        index = len(sent) - 1
        answer: GuardAnswer = (
            passing() if not GUARD_ANSWERS else GUARD_ANSWERS[min(index, len(GUARD_ANSWERS) - 1)]
        )
        if isinstance(answer, str):
            assert answer == HANG
            await asyncio.sleep(3600)
            raise AssertionError("a hanging guard answer must be cut off by the node's timeout")
        if isinstance(answer, FakeResponse):
            resp = answer
            if resp.error == "unavailable":
                raise fcm.FakeModelUnavailable("simulated provider outage")
            if resp.error == "rate_limited":
                raise fcm.FakeRateLimited("simulated rate limit")
        else:
            raw: Mapping[str, Any] = answer(parse_guard(messages)) if callable(answer) else answer
            payload: dict[str, Any] = dict(raw)
            resp = FakeResponse(
                structured=payload, usage={"input_tokens": 700, "output_tokens": 60}
            )
        message: AIMessage = fcm._to_message(resp)  # pyright: ignore[reportPrivateUsage]
        if not include_raw:
            return fcm._parse_structured(message, schema)  # pyright: ignore[reportPrivateUsage]
        try:
            parsed = fcm._parse_structured(message, schema)  # pyright: ignore[reportPrivateUsage]
            return {"raw": message, "parsed": parsed, "parsing_error": None}
        except Exception as exc:
            return {"raw": message, "parsed": None, "parsing_error": exc}

    def run(value: Any) -> Any:
        return asyncio.new_event_loop().run_until_complete(arun(value))

    return RunnableLambda(run, afunc=arun)


# --- reading what a run did ----------------------------------------------------------------------
def findings_of(draft: Mapping[str, Any]) -> list[dict[str, Any]]:
    import json

    value = draft.get("findings")
    found = json.loads(value) if isinstance(value, str) else list(value or [])
    return [dict(f) for f in found]


def checks_of(draft: Mapping[str, Any]) -> set[str]:
    return {str(f["check"]) for f in findings_of(draft)}


def drafter_finding_tags(context_text: str) -> list[str]:
    """The `[finding:<check>]` tags of a drafter request (the redraft's feedback)."""
    return [m["id"] for m in TAG.finditer(context_text) if m["kind"] == "finding"]


def all_guard_requests(*models: Any) -> list[list[BaseMessage]]:
    found: list[list[BaseMessage]] = []
    for model in models:
        if model is not None:
            found += guard_requests(model)
    return found


__all__ = [
    "GUARD_PROMPT",
    "GUARD_SCHEMA",
    "HANG",
    "GuardContext",
    "all_guard_requests",
    "checks_of",
    "drafter_finding_tags",
    "findings_of",
    "guard_requests",
    "guard_runnable",
    "hold",
    "is_guard_call",
    "outside_guard_wrappers",
    "parse_guard",
    "passing",
    "reset_guard",
    "script_guard",
]
