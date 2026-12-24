"""Node `guard_output` (graph 1.3; M6.1 placed it, M6.2b gives it its checks; plan §8 "Output").

Every draft passes here before `request_approval` or `send_gate`; nothing skips it (graph
contract). One pass judges the draft `draft_reply` just stored:

1. The code checks (`agent.drafting.guard.code_findings`): coverage, cited ids, the commitments
   of change B (every amount, percentage and date of the rendered body traced to the verdict, a
   typed tool result or a cited KB chunk; the declared list against the extracted one; no
   superseded amount after an edit), internal data, PII of other parties (an address the
   buyer's own message carries may be echoed), account data when the sender is restricted
   (`is_restricted`), language and glossary.
2. Only when the code checks are clean (lead ruling): ONE structured call on the "fast" role
   (`agent.drafting.guard_model`): every statement the model wrote against the facts stored with
   the draft, and the tone, bounded by `GraphDeps.guard_timeout_s`. Change C: it
   can only hold; an outage, a timeout or an answer outside the schema
   holds the draft with `guard_unavailable` (no redraft).

A pass with findings stores them on the draft version ([{check, detail, source}]) and sends the
run back to `draft_reply` once (`guard_findings`, `guard_attempts`); a second failing pass holds
the draft with `guard_failed`. A hold sets the draft `held`, writes event `draft.held`
{draft_id, reason} and goes to `human_review`, never to `send_gate`; the run's own review reason
(`unverified_sender`, `needs_info`, ...) is kept, else the hold reason becomes it. An approver's
text (status `approved`, change F) was checked at the decision API and passes unchanged.

The guard never reads the known-domain list; its request carries no address of the buyer, no
header and no approver role. Logs name checks and counts only.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC
from typing import Any, cast
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import (
    RunContext,
    keep_lease,
    load_ticket,
    record_effect,
    record_update,
    run_context,
)
from agent.drafting.context import tool_blocks
from agent.drafting.facts import Fact, from_json
from agent.drafting.guard import code_findings
from agent.drafting.guard_model import (
    GUARD_UNAVAILABLE,
    ROLE,
    GuardOutcome,
    judge_statements,
)
from agent.drafting.models import Commitment, DraftOutput, Paragraph
from agent.drafting.version import PHASE_EXECUTED, pass_seq, phase_of
from agent.llm.failures import BUDGET_EXCEEDED
from agent.nodes.draft_reply import (
    executed_view,
    read_run,
    records,
    subtask_order,
    verdict_view,
)
from agent.nodes.request_approval import actions_await_request
from agent.state import TicketState
from agent.tools.kb_search import render_retrieved
from common.approvals.models import ReplyDraft
from common.lexicon import UNKNOWN_LANGUAGE, UNKNOWN_LANGUAGE_DETAIL, UnknownLanguage
from common.logging import get_logger
from common.reply_numbers import ReplyEvidence, reply_evidence_from
from common.tickets.events import append_event
from common.tickets.models import Message
from guards.output import Finding, Pair, evidence_from, pii_values
from rag.retrieval import Candidate

NAME = "guard_output"
GUARD_FAILED = "guard_failed"
EVENT_HELD = "draft.held"
HELD, APPROVED = "held", "approved"
MAX_PASSES = 2  # the first draft and one redraft
LOOKALIKE = "lookalike_domain"
SOURCE_CODE, SOURCE_GUARD = "code", "guard"
UNAVAILABLE_DETAIL = "the output guard gave no valid answer in time"
KB_DEFAULT_LANGUAGE = "en"  # lead ruling L4: a document without a language is English

_log = get_logger(__name__)
# M6 gate 3: a fixed order (chunk_id), so the guard request does not depend on the query plan
# (a rolled-back ingest's dead tuples changed the plan and with it the order); chunk_id is the
# order the committed cassettes were recorded in (measured against all replays).
_CHUNKS = text(
    "SELECT c.chunk_id, d.doc_id, d.version, d.title, c.section_path, c.content, d.lang"
    " FROM app.kb_chunks c JOIN app.kb_documents d ON d.id = c.document_id"
    " WHERE c.chunk_id = ANY(CAST(:ids AS text[]))"
    " ORDER BY c.chunk_id"
)


def is_restricted(state: Mapping[str, Any]) -> bool:
    """True for a run whose sender is not a verified contact of a buyer, or is flagged as a
    look-alike: its reply may carry no account data."""
    sender: object = state.get("sender")
    if not isinstance(sender, Mapping):
        return True
    fields = cast(Mapping[str, Any], sender)
    reasons = cast(Sequence[object], fields.get("reasons") or [])
    return not (fields.get("verified") is True and bool(fields.get("buyer_id"))) or (
        LOOKALIKE in reasons
    )


@dataclass
class Inputs:
    """What one short read gives the pass (no session is open during the model call)."""

    status: str
    language: str
    body: str
    output: DraftOutput | None
    recipient: str | None
    from_buyer: bool
    source: list[str] = field(default_factory=list[str])
    allowed_pii: list[str] = field(default_factory=list[str])
    kb: dict[str, tuple[str, str]] = field(default_factory=dict[str, tuple[str, str]])
    # lead ruling L4: a chunk is read with its document's language (English when none is known)
    kb_langs: dict[str, str] = field(default_factory=dict[str, str])
    # M6 gate 3: the evidence the draft was written with (`reply_drafts.evidence_snapshot`)
    evidence_snapshot: Mapping[str, Any] | None = None
    # M8.0: what the model check judges the draft against (`reply_drafts.facts`)
    facts: list[Fact] = field(default_factory=list[Fact])


def _output(row: ReplyDraft, handoff: object = None) -> DraftOutput | None:
    """The stored draft as `DraftOutput`; `handoff` comes from the run's draft record (M6.5a).
    A paragraph stored before M6.5c has no `decline`: it declined nothing."""
    try:
        return DraftOutput(
            language=row.language,
            paragraphs=[
                Paragraph.model_validate({"decline": None, **p}) for p in records(row.paragraphs)
            ],
            commitments=[Commitment.model_validate(c) for c in row.commitments or []],
            handoff=cast(Any, handoff if isinstance(handoff, str) else None),
        )
    except ValueError:
        return None


async def read_inputs(
    ctx: RunContext, state: TicketState, draft_id: str, handoff: object = None
) -> Inputs:
    run = await read_run(ctx, state)
    async with ctx.session() as session:
        row = await session.get(ReplyDraft, UUID(draft_id))
        if row is None:
            raise RuntimeError("the draft of the run does not exist")
        message = await session.get(Message, UUID(state["message_id"]))
        citations: list[object] = [
            c
            for p in records(row.paragraphs)
            for c in cast(Sequence[object], p.get("citations") or [])
        ]
        cited = [c[3:] for c in citations if isinstance(c, str) and c.startswith("kb:")]
        kb: dict[str, tuple[str, str]] = {}
        kb_langs: dict[str, str] = {}
        if cited:
            for r in (await session.execute(_CHUNKS, {"ids": cited})).all():
                candidate = Candidate(
                    chunk_id=r[0],
                    doc_id=r[1],
                    version=r[2],
                    title=r[3],
                    section_path=tuple(r[4]),
                    content=r[5],
                    dense_rank=None,
                    fts_rank=None,
                    rrf_score=0.0,
                    rerank_score=None,
                )
                kb[str(r[0])] = (str(r[5]), render_retrieved(candidate))
                kb_langs[str(r[0])] = str(r[6] or KB_DEFAULT_LANGUAGE)
        inputs = Inputs(
            status=row.status,
            language=row.language,
            body=row.body_text,
            output=_output(row, handoff),
            recipient=message.from_addr if message is not None else None,
            from_buyer=run.from_buyer,
            source=[run.current, *(m.text for m in run.earlier)],
            allowed_pii=pii_values(run.current),
            kb=kb,
            kb_langs=kb_langs,
            evidence_snapshot=row.evidence_snapshot,
            facts=from_json(row.facts),
        )
        await session.rollback()
    return inputs


def draft_facts(draft: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    """M6.5b: the facts code built for the drafter (`draft_reply` keeps them on the draft record):
    (citation id, JSON content)."""
    found: list[tuple[str, Mapping[str, Any]]] = []
    for item in records(draft.get("facts")):
        tag: object = item.get("tag")
        content: object = item.get("content")
        if isinstance(tag, str) and isinstance(content, Mapping):
            found.append((tag, cast(Mapping[str, Any], content)))
    return found


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


@dataclass(frozen=True)
class Context:
    """What the draft was written from, as the drafter saw it."""

    verdicts: list[tuple[str, dict[str, Any]]]
    tools: list[tuple[str, Any]]
    executed: list[dict[str, Any]]
    superseded: list[Pair]


def draft_context(state: TicketState, from_buyer: bool) -> Context:
    sop_results = list(state.get("sop_results") or [])
    all_verdicts = [
        (str(r.get("intent")), verdict_view(cast(Mapping[str, Any], r["verdict"])))
        for r in records(sop_results)
        if isinstance(r.get("verdict"), Mapping)
    ]
    post_execution = phase_of(state) == PHASE_EXECUTED
    executed = executed_view(state) if post_execution and from_buyer else []
    superseded: list[Pair] = []
    if post_execution:  # an amount the verdict allowed that an approver's edit replaced
        done = {(e.get("amount_minor"), e.get("currency")) for e in executed}
        for _, view in all_verdicts:
            computed = cast(Mapping[str, Any], view.get("computed") or {})
            eligible: object = computed.get("eligible_amount")
            if isinstance(eligible, Mapping):
                money = cast(Mapping[str, Any], eligible)
                pair = (money.get("amount_minor"), money.get("currency"))
                if isinstance(pair[0], int) and isinstance(pair[1], str) and pair not in done:
                    superseded.append((pair[0], pair[1]))
    return Context(
        verdicts=[] if post_execution or not from_buyer else all_verdicts,
        tools=[(t.tag, t.content) for t in tool_blocks(sop_results)] if from_buyer else [],
        executed=executed,
        superseded=superseded,
    )


def kb_texts_of(inputs: Inputs) -> list[tuple[str, str]]:
    """(content, language) of the cited chunks, in chunk-id order."""
    return [
        (content, inputs.kb_langs.get(chunk_id, KB_DEFAULT_LANGUAGE))
        for chunk_id, (content, _) in inputs.kb.items()
    ]


def run_number_evidence(
    inputs: Inputs,
    seen: Context,
    facts: Sequence[tuple[str, Mapping[str, Any]]],
    message_id: str,
) -> ReplyEvidence:
    """M6 gate 3: the evidence `draft_reply` stored with the draft; a draft stored without a
    valid one (before snapshot version 4) is judged by the same evidence built from what this
    pass reads. Evidence rule v2 (S3): a snapshot of another message is no evidence of this one."""
    if inputs.evidence_snapshot is not None:
        try:
            return ReplyEvidence.from_json(inputs.evidence_snapshot, message_id=message_id)
        except ValueError:
            _log.warning("evidence_snapshot_invalid")
    return reply_evidence_from(
        verdicts=[v for _, v in seen.verdicts],
        facts=[*(c for _, c in seen.tools), *seen.executed, *(c for _, c in facts)],
        kb=[content for content, _ in kb_texts_of(inputs)],
        buyer_texts=inputs.source,
        message_id=message_id,
    )


async def judge(
    ctx: RunContext, state: TicketState, inputs: Inputs, draft: Mapping[str, Any]
) -> tuple[GuardOutcome, list[Finding]]:
    """The pass: the code checks, then (only when they are clean) the one Haiku call. Returns
    the outcome and the code findings."""
    output = inputs.output
    if output is None:  # the caller passes only a draft with paragraphs
        raise ValueError("the draft has no structured output")
    seen = draft_context(state, inputs.from_buyer)
    # the chunks of the drafter's context (`draft_reply` keeps their ids); a draft stored before
    # M6.2b has none: then the cited chunks that exist
    listed: object = draft.get("kb_ids")
    kb_ids = (
        [str(k) for k in cast(Sequence[object], listed)]
        if isinstance(listed, list | tuple)
        else list(inputs.kb)
    )
    facts = draft_facts(draft)
    known = (
        {f"tool:{tag}" for tag, _ in seen.tools}
        | {f"kb:{k}" for k in kb_ids}
        | {f"verdict:{intent}" for intent, _ in seen.verdicts}  # M6.5c
        | {tag for tag, _ in facts}  # M6.5b
        | {f"executed:{e['action_type']}" for e in seen.executed}  # lead ruling 2026-12-22
    )
    kb = kb_texts_of(inputs)
    try:
        evidence = evidence_from(
            verdicts=[v for _, v in seen.verdicts],
            executed=seen.executed,
            tools=[content for _, content in seen.tools],
            kb=kb,
            derived=[content for _, content in facts],
        )
        number_evidence = run_number_evidence(
            inputs, seen, facts, message_id=str(state["message_id"])
        )
    except UnknownLanguage:  # lead ruling L2: no check can read the text
        held = [Finding(UNKNOWN_LANGUAGE, UNKNOWN_LANGUAGE_DETAIL)]
        return GuardOutcome(findings=tuple(held), unavailable=False), held
    except Exception:  # U9: the evidence cannot be built: the draft is held, the run goes on
        _log.warning("number_evidence_failed", ticket_id=state["ticket_id"])
        failed = [Finding(GUARD_FAILED, "the evidence of the draft could not be built")]
        return GuardOutcome(findings=tuple(failed), unavailable=False), failed
    source = "\n".join(
        [
            *inputs.source,
            *(_json(v) for _, v in seen.verdicts),
            *(_json(c) for _, c in seen.tools),
            *(_json(e) for e in seen.executed),
            *(_json(c) for _, c in facts),
            *(content for content, _ in kb),
        ]
    )
    code = code_findings(
        output=output,
        body=inputs.body,
        target_language=inputs.language,
        subtasks=subtask_order(state),
        known_ids=known,
        evidence=evidence,
        source_text=source,
        recipient=inputs.recipient,
        own_domains=ctx.deps.own_domains,
        restricted=is_restricted(state),
        allowed_pii=inputs.allowed_pii,
        superseded=seen.superseded,
        number_evidence=number_evidence,
    )
    if code:  # lead ruling: a code finding goes to the redraft or the hold, no model call
        return GuardOutcome(findings=tuple(code), unavailable=False), code
    # only what the model wrote: a decline is a sentence of code (owner ruling 2026-12-21)
    written = [p.text for p in output.paragraphs if not p.decline]
    if not written:
        return GuardOutcome(findings=(), unavailable=False), []
    await keep_lease(ctx)  # LeaseLost propagates
    try:
        model = ctx.deps.models.get(ROLE)
    except Exception as err:
        _log.warning("output_guard_no_model", error=type(err).__name__)
        return GuardOutcome(findings=(), unavailable=True), []
    outcome = await judge_statements(
        model,
        written,
        inputs.facts,
        language=inputs.language,
        run_date=ctx.deps.clock().astimezone(UTC).date(),
        timeout_s=ctx.deps.guard_timeout_s,
    )
    return outcome, []


async def guard_output(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    seq = pass_seq(state)
    attempts = int(state.get("guard_attempts") or 0)
    draft = dict(state.get("draft") or {})
    draft_id = draft.get("draft_id")
    clean: dict[str, Any] = {"path": [NAME], "guard_findings": [], "guard_attempts": 0}
    if not isinstance(draft_id, str) or not draft_id or draft.get("status") == APPROVED:
        return await record_update(ctx, NAME, clean, seq=seq)
    inputs = await read_inputs(ctx, state, draft_id, draft.get("handoff"))
    if inputs.status == APPROVED or inputs.output is None:
        # an approver's text (change F): its code checks ran at the decision API
        return await record_update(ctx, NAME, clean, seq=seq)
    outcome, code = await judge(ctx, state, inputs, draft)
    if not outcome.hold:
        return await record_update(ctx, NAME, clean, seq=seq)

    if outcome.unavailable:
        hold: str | None = BUDGET_EXCEEDED if outcome.no_budget else GUARD_UNAVAILABLE
        stored = [
            {"check": GUARD_UNAVAILABLE, "detail": UNAVAILABLE_DETAIL, "source": SOURCE_GUARD}
        ]
    else:
        stored = [
            {**f.as_dict(), "source": SOURCE_CODE if f in code else SOURCE_GUARD}
            for f in outcome.findings
        ]
        hold = GUARD_FAILED if attempts + 1 >= MAX_PASSES else None
    # the hold is model output only when the Haiku guard's findings caused it (M3 ruling 1)
    by_model = not outcome.unavailable and any(f["source"] == SOURCE_GUARD for f in stored)
    actor = "agent" if by_model else "system"
    _log.info(
        "output_guard_findings",
        ticket_id=state["ticket_id"],
        checks=sorted({str(f["check"]) for f in stored}),
        attempt=attempts + 1,
        hold=hold,
    )

    async def write(session: AsyncSession) -> dict[str, Any]:
        values: dict[str, Any] = {"findings": stored}
        out: dict[str, Any] = {
            "path": [NAME],
            "guard_findings": stored,
            "guard_attempts": attempts + 1,
        }
        if hold is not None:
            values["status"] = HELD
            ticket = await load_ticket(session, state)
            await append_event(
                session,
                ticket_id=ticket.id,
                type=EVENT_HELD,
                actor=actor,
                payload={"draft_id": draft_id, "reason": hold},
            )
            out["draft"] = {**draft, "status": HELD}
            out["guard_hold"] = hold
            # while actions wait for an approval the hold is the draft's, not the run's: the
            # approver gets the request, with this draft and its findings
            if not actions_await_request(state, review_reason=state.get("review_reason")):
                out["review_reason"] = state.get("review_reason") or hold
        await session.execute(
            update(ReplyDraft)
            .where(ReplyDraft.id == UUID(draft_id), ReplyDraft.status != APPROVED)
            .values(**values)
        )
        return out

    return await record_effect(ctx, NAME, write, seq=seq)


__all__ = ["GUARD_FAILED", "MAX_PASSES", "NAME", "guard_output", "is_restricted"]
