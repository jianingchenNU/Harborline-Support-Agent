"""Node `draft_reply` (graph 1.3, M6.1; m6-plan "M6.1 drafter on the reasoning model").

Where drafting enters (m6-plan): after `risk_gate` when nothing is proposed, when the proposed
actions wait for an approval (the request then carries the draft) or when the engine rejected
every one of them (a decline); after `execute_actions` succeeded; on `needs_info`,
`unverified_sender` or `unverified_recipient` from `run_sop`; after a rejection (a decline held
for the reviewer). Never on an escalated or taken-over ticket: a ticket that is not
agent-actionable gets `agent_not_actionable` and no model call.

The context (`agent.drafting.context`) follows the decision-38 ruling (owner change A): the
message being processed is always in it as untrusted content; earlier inbound messages only from
verified contacts of the ticket's buyer, and none in a run whose sender is not one; tool results
only from the run's own SOP calls (an unverified sender's run has none); retrieved knowledge-base
chunks from code-run retrieval (`agent.tools.kb_search`, frozen `RetrievalParams()`, never a
model's search) when a subtask is a knowledge question (`customs_duties_inquiry`,
`product_info`, `other`), a verdict is `reject` or a requested document is not issued yet. No
retrieval hit → `no_grounding` (no model call, nothing stored); no retriever or an unavailable
one → `kb_unavailable`.

One request to the "reasoning" role (default thinking), `with_structured_output(DraftOutput,
method="json_schema")`, system = the prompt file `draft_reply`, human = the context. A draft
that cites an id the context does not carry gets one repair request; a second failure is
`draft_failed` and nothing is stored. A model failure is `model_unavailable`.

The effect (one fenced transaction): the earlier non-superseded drafts of the message become
`superseded`, the new version is stored (`ready`; `send_gate` holds it), event `draft.created`
{draft_id, message_id, version, kind, language} (actor `agent`: the text is model output). A
requested document that is not issued gives ONE `document_followup` notification to
`pool:documentation` and ONE event `ticket.followup_created` per message. An `approved` draft of
the message (an approver's text, change F) is used as it is: no model call, no new version.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast
from uuid import UUID, uuid4

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from sqlalchemy import select
from sqlalchemy import update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession

from agent.classify import human_content
from agent.deps import (
    RunContext,
    keep_lease,
    load_ticket,
    record_effect,
    record_update,
    run_context,
)
from agent.drafting.checks import uncovered_subtasks, unknown_citations
from agent.drafting.context import (
    MAX_EARLIER_CHARS,
    MAX_EARLIER_MESSAGES,
    DraftContextInput,
    EarlierMessage,
    KbBlock,
    known_ids,
    render_context,
    tool_blocks,
    valid_address,
)
from agent.drafting.language import reply_language
from agent.drafting.models import DraftOutput
from agent.drafting.render import render_reply
from agent.drafting.version import (
    PHASE_EXECUTED,
    PHASE_REJECTED,
    executed_ok,
    pass_seq,
    phase_of,
)
from agent.nodes.classify import build_input, message_input
from agent.normalize.text import strip_quotes_and_signature
from agent.prompt_files import load_prompt
from agent.sop.context import from_ticket_buyer
from agent.sop.facts import document_types_of, documents_issued
from agent.state import TicketState
from agent.tools.kb_search import KbSearchInput, kb_search
from common.approvals.models import Notification, ReplyDraft
from common.logging import get_logger
from common.tickets.actionable import agent_actionable
from common.tickets.events import append_event
from common.tickets.models import Message
from policy.sops.registry import default_sop_registry
from rag.retrieval import RetrievalParams

NAME = "draft_reply"
PROMPT = "draft_reply"
ROLE = "reasoning"
ACTOR = "agent"  # the draft is model output (owner ruling 1)
ACTOR_SYSTEM = "system"
EVENT_CREATED = "draft.created"
EVENT_FOLLOWUP = "ticket.followup_created"
FOLLOWUP_POOL = "documentation"
FOLLOWUP_KIND = "document_followup"
KB_INTENTS: frozenset[str] = frozenset({"customs_duties_inquiry", "product_info", "other"})
NO_GROUNDING = "no_grounding"
KB_UNAVAILABLE = "kb_unavailable"
MODEL_UNAVAILABLE = "model_unavailable"
DRAFT_FAILED = "draft_failed"
AGENT_NOT_ACTIONABLE = "agent_not_actionable"
NEEDS_INFO = "needs_info"
UNVERIFIED_RECIPIENT = "unverified_recipient"
DOCUMENT_TYPE = "document_type"
SEND_DOCUMENT = "send_document"
REPLY, CLARIFYING, DECLINE = "reply", "clarifying_question", "decline"
READY, SUPERSEDED, APPROVED = "ready", "superseded", "approved"
MAX_KB_QUERY_CHARS = 2000
FEEDBACK_NOTE = (
    "Your previous draft of this reply was refused by the output checks for the findings above."
    " Write it again without them; change nothing else."
)
REPAIR_NOTE = (
    "Your previous answer cited ids that are not tags of this context: {ids}. Answer again and "
    "cite only `tool:<id>` and `kb:<chunk_id>` tags that appear above."
)

_log = get_logger(__name__)


# --- what the run knows ---------------------------------------------------------------------
def records(value: object) -> list[Mapping[str, Any]]:
    """The mappings of a state list (anything else is left out)."""
    if not isinstance(value, list | tuple):
        return []
    items = cast(Sequence[object], value)
    return [cast(Mapping[str, Any], v) for v in items if isinstance(v, Mapping)]


def strings(value: object) -> list[str]:
    if not isinstance(value, list | tuple):
        return []
    return [v for v in cast(Sequence[object], value) if isinstance(v, str)]


def verdict_view(verdict: Mapping[str, Any]) -> dict[str, Any]:
    """The verdict as the drafter sees it: the decision, its rules, reasons and computed values
    (no approver roles, no action names)."""
    return {
        "decision": verdict.get("decision"),
        "policy_id": verdict.get("policy_id"),
        "rule_ids": list(verdict.get("rule_ids") or []),
        "reasons": list(verdict.get("reasons") or []),
        "computed": verdict.get("computed") or {},
        "ask_for": list(verdict.get("ask_for") or []),
    }


_verdict_view = verdict_view  # the M6.1 name


def not_issued_documents(sop_results: Sequence[Mapping[str, Any]]) -> list[str]:
    """Document types a buyer asked for that the order has not issued (an SOP that sends
    documents, a known `document_type`, a `list_documents` result without it)."""
    found: list[str] = []
    registry = default_sop_registry()
    for result in sop_results:
        sop_id = str(result.get("sop_id"))
        if sop_id not in registry.ids():
            continue
        spec = registry.get(sop_id)
        if SEND_DOCUMENT not in spec.actions:
            continue
        facts = cast(Mapping[str, Any], result.get("facts") or {})
        if "documents" not in facts:
            continue
        issued = documents_issued(facts.get("documents"))
        for doc in document_types_of(facts.get(DOCUMENT_TYPE)):  # M6.3: each named document
            if doc not in issued and doc not in found:
                found.append(doc)
    return found


def unverified_recipients(sop_results: Sequence[Mapping[str, Any]]) -> list[str]:
    found: list[str] = []
    for result in sop_results:
        if result.get("review_reason") != UNVERIFIED_RECIPIENT:
            continue
        facts = cast(Mapping[str, Any], result.get("facts") or {})
        address = valid_address(facts.get("recipient_email"))
        if address is not None and address not in found:
            found.append(address)
    return found


def ask_for_of(sop_results: Sequence[Mapping[str, Any]], *, not_issued: bool) -> list[str]:
    """The facts the SOPs ask the buyer for; `document_type` is no question when the document
    the buyer named is simply not issued yet."""
    found: list[str] = []
    for result in sop_results:
        for fact in strings(result.get("ask_for")):
            if not_issued and fact == DOCUMENT_TYPE:
                continue
            if fact not in found:
                found.append(fact)
    return found


def all_rejected(state: Mapping[str, Any]) -> bool:
    """Every proposed action was blocked by the gate because its verdict is `reject`."""
    decisions = records(state.get("gate_decisions"))
    return bool(decisions) and all(
        d.get("outcome") == "block" and "verdict_reject" in strings(d.get("reasons"))
        for d in decisions
    )


def draft_kind(state: Mapping[str, Any], ask_for: Sequence[str]) -> str:
    if phase_of(state) == PHASE_REJECTED or all_rejected(state):
        return DECLINE
    if state.get("review_reason") == NEEDS_INFO and ask_for:
        return CLARIFYING
    return REPLY


def needs_kb(state: Mapping[str, Any], not_issued: Sequence[str]) -> bool:
    intents = {str(s.get("intent")) for s in records(state.get("subtasks"))}
    rejected = any(
        isinstance(v := r.get("verdict"), Mapping)
        and cast(Mapping[str, Any], v).get("decision") == "reject"
        for r in records(state.get("sop_results"))
    )
    return bool(intents & KB_INTENTS) or rejected or bool(not_issued)


def executed_view(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The executed money actions of the run (type, amount, currency) and, M6.3, the sent
    documents (type, doc_type) for `[executed:...]`."""
    found: list[dict[str, Any]] = []
    for entry in executed_ok(state):
        doc_type: object = entry.get("doc_type")
        if isinstance(doc_type, str):
            found.append({"action_type": str(entry.get("action_type")), "doc_type": doc_type})
            continue
        amount: object = entry.get("amount")
        if not isinstance(amount, Mapping):
            continue  # an action without an amount (a claim record) commits to nothing
        fields = cast(Mapping[str, Any], amount)
        found.append(
            {
                "action_type": str(entry.get("action_type")),
                "amount_minor": fields.get("amount_minor"),
                "currency": fields.get("currency"),
            }
        )
    return found


def subtask_order(state: Mapping[str, Any]) -> list[str]:
    """The planned subtasks in the order the buyer's message gave them (the classification's
    primary intent, then its secondary intents); the plan's risk order breaks no tie."""
    classification = cast(Mapping[str, Any], state.get("classification") or {})
    order: list[str] = []
    primary = classification.get("primary")
    if isinstance(primary, Mapping):
        order.append(str(cast(Mapping[str, Any], primary).get("intent")))
    for item in cast(Sequence[object], classification.get("secondary") or []):
        if isinstance(item, Mapping):
            order.append(str(cast(Mapping[str, Any], item).get("intent")))
    planned = [str(s.get("intent")) for s in records(state.get("subtasks"))]
    rank = {intent: i for i, intent in reversed(list(enumerate(order)))}
    return sorted(planned, key=lambda intent: rank.get(intent, len(order)))


@dataclass
class Read:
    """What one short read gives the node (the session is closed before any model call)."""

    actionable: bool
    from_buyer: bool
    ticket_ref: str
    subject: str
    language_text: str
    query: str
    current: str
    earlier: list[EarlierMessage] = field(default_factory=list[EarlierMessage])
    approved: dict[str, Any] | None = None
    has_drafts: bool = False


def _earlier_text(message: Message) -> str:
    return build_input(message, [])[0][:MAX_EARLIER_CHARS]


async def read_run(ctx: RunContext, state: TicketState) -> Read:
    async with ctx.session() as session:
        ticket = await load_ticket(session, state)
        message = await session.get(Message, UUID(state["message_id"]))
        if message is None:
            raise RuntimeError("the message of the run does not exist")
        found = await message_input(session, message)
        from_buyer = from_ticket_buyer(message, ticket)
        earlier: list[EarlierMessage] = []
        if from_buyer and ticket.buyer_id is not None:
            rows = (
                (
                    await session.execute(
                        select(Message)
                        .where(
                            Message.ticket_id == ticket.id,
                            Message.id != message.id,
                            Message.direction == "inbound",
                            Message.sender_verified.is_(True),
                            Message.buyer_id == ticket.buyer_id,
                            Message.received_at <= message.received_at,
                        )
                        .order_by(Message.received_at.desc(), Message.id)
                        .limit(MAX_EARLIER_MESSAGES)
                    )
                )
                .scalars()
                .all()
            )
            earlier = [EarlierMessage(str(m.id), _earlier_text(m)) for m in reversed(rows)]
        drafts = (
            (
                await session.execute(
                    select(ReplyDraft)
                    .where(ReplyDraft.message_id == message.id)
                    .order_by(ReplyDraft.version)
                )
            )
            .scalars()
            .all()
        )
        approved = next(
            (d for d in reversed(drafts) if d.status == APPROVED),
            None,
        )
        body = strip_quotes_and_signature(message.body_text or "")
        read = Read(
            actionable=agent_actionable(ticket.status, ticket.assignee_id, ticket.flags or []),
            from_buyer=from_buyer,
            ticket_ref=ticket.ref,
            subject=message.subject or "",
            language_text=body if body.strip() else (message.subject or ""),
            query="\n".join([message.subject or "", message.body_en or body]).strip()[
                :MAX_KB_QUERY_CHARS
            ],
            current=human_content(found[0], found.attachments),
            earlier=earlier,
            approved=None
            if approved is None
            else {
                "draft_id": str(approved.id),
                "version": approved.version,
                "kind": approved.kind,
                "language": approved.language,
                "status": approved.status,
            },
            has_drafts=bool(drafts),
        )
        await session.rollback()
    return read


# --- retrieval ------------------------------------------------------------------------------
@dataclass(frozen=True)
class Retrieved:
    reason: str | None  # no_grounding | kb_unavailable | None
    blocks: tuple[KbBlock, ...] = ()


async def retrieve(ctx: RunContext, query: str) -> Retrieved:
    """Code-run retrieval with the frozen M4 parameters; the buyer's text as it is."""
    deps = ctx.deps
    if deps.kb_embedder is None or deps.kb_reranker is None:
        return Retrieved(KB_UNAVAILABLE)
    if not query.strip():
        return Retrieved(NO_GROUNDING)
    await keep_lease(ctx)  # LeaseLost propagates
    try:
        async with ctx.session() as session:
            result = await kb_search(
                KbSearchInput(query=query[:MAX_KB_QUERY_CHARS]),
                session=session,
                embedder=deps.kb_embedder,
                reranker=deps.kb_reranker,
                now=deps.clock(),
                params=RetrievalParams(),
            )
            await session.rollback()
    except Exception as err:
        _log.warning("draft_retrieval_failed", error=type(err).__name__)
        return Retrieved(KB_UNAVAILABLE)
    if result.status == "unavailable":
        return Retrieved(KB_UNAVAILABLE)
    if result.status != "ok" or not result.results:
        return Retrieved(NO_GROUNDING)
    return Retrieved(None, tuple(KbBlock(r.chunk_id, r.text) for r in result.results))


# --- the model ------------------------------------------------------------------------------
class DraftFailed(Exception):
    """The answers cited ids outside the context twice, or did not fit the schema."""


async def ask_model(ctx: RunContext, context: str, known: frozenset[str]) -> DraftOutput:
    """One request, and one repair when the answer cites an unknown id or does not parse.
    `DraftFailed` after the repair; any other failure propagates (`model_unavailable`)."""
    prompt = load_prompt(PROMPT)
    model = ctx.deps.models.get(ROLE)
    structured = model.with_structured_output(DraftOutput, method="json_schema")
    human = context
    for attempt in range(2):
        if attempt:
            await keep_lease(ctx)
        try:
            answer: Any = await structured.ainvoke(
                [SystemMessage(content=prompt.text), HumanMessage(content=human)]
            )
            output = DraftOutput.model_validate(answer)
        except Exception as err:
            if _is_parse_error(err):
                human = context + "\n\n" + "Your previous answer did not fit the schema."
                continue
            raise
        unknown = unknown_citations(output, known)
        if not unknown:
            return output
        human = context + "\n\n" + REPAIR_NOTE.format(ids=", ".join(unknown[:10]))
    raise DraftFailed


def _is_parse_error(err: Exception) -> bool:
    from langchain_core.exceptions import OutputParserException
    from pydantic import ValidationError

    return isinstance(err, OutputParserException | ValidationError)


# --- the node -------------------------------------------------------------------------------
def guard_feedback(findings: Sequence[Mapping[str, Any]]) -> str:
    """M6.2b: the findings of the failing `guard_output` pass, for the one redraft: a
    `[finding:<check>]` tag and one detail line per finding (details name kinds and amounts,
    never the buyer's text); "" when there is none."""
    lines: list[str] = []
    for finding in findings:
        check = str(finding.get("check") or "")
        if not check.replace("_", "").isalnum():
            continue
        detail = " ".join(str(finding.get("detail") or "").split())[:200]
        lines += [f"[finding:{check}]", f"- {detail}"]
    return "\n".join([*lines, FEEDBACK_NOTE]) if lines else ""


def _citations(output: DraftOutput) -> list[str]:
    found: list[str] = []
    for paragraph in output.paragraphs:
        for citation in paragraph.citations:
            if citation not in found:
                found.append(citation)
    return found


async def draft_reply(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    seq = pass_seq(state)
    read = await read_run(ctx, state)
    if not read.actionable:  # escalated, taken over or flagged: no draft (m6-plan)
        update = {"path": [NAME], "review_reason": AGENT_NOT_ACTIONABLE}
        return await record_update(ctx, NAME, update, seq=seq)
    if read.approved is not None and phase_of(state) == PHASE_EXECUTED:
        # an approver's text (change F) is the reply: no model is asked again
        update = {"path": [NAME], "draft": read.approved}
        return await record_update(ctx, NAME, update, seq=seq)

    sop_results = list(state.get("sop_results") or [])
    language = reply_language(read.language_text)
    not_issued = not_issued_documents(sop_results) if read.from_buyer else []
    ask_for = ask_for_of(sop_results, not_issued=bool(not_issued))
    kind = draft_kind(state, ask_for)
    post_execution = phase_of(state) == PHASE_EXECUTED
    tools = tool_blocks(sop_results) if read.from_buyer else []
    verdicts = (
        []
        if post_execution or not read.from_buyer
        else [
            (str(r.get("intent")), verdict_view(cast(Mapping[str, Any], r["verdict"])))
            for r in sop_results
            if isinstance(r.get("verdict"), Mapping)
        ]
    )
    retrieved = Retrieved(None)
    if needs_kb(state, not_issued):
        retrieved = await retrieve(ctx, read.query)
        if retrieved.reason is not None and not (tools or verdicts):
            # the knowledge base was the only ground: no draft without it
            update = {"path": [NAME], "review_reason": retrieved.reason}
            return await record_update(ctx, NAME, update, seq=seq)
    data = DraftContextInput(
        language=language.code,
        subtasks=subtask_order(state),
        current=read.current,
        verdicts=verdicts,
        ask_for=ask_for,
        not_issued=not_issued,
        unverified_recipients=unverified_recipients(sop_results),
        tools=tools,
        kb=retrieved.blocks,
        executed=executed_view(state) if post_execution and read.from_buyer else [],
        earlier=read.earlier,
    )
    context = render_context(data)
    feedback = guard_feedback(records(state.get("guard_findings")))
    if feedback:  # M6.2b: the one redraft after a failing guard pass
        context = f"{context}\n{feedback}"
    await keep_lease(ctx)  # LeaseLost propagates
    try:
        output = await ask_model(ctx, context, known_ids(data))
    except DraftFailed:
        _log.warning("draft_failed", ticket_id=state["ticket_id"])
        return await record_update(
            ctx, NAME, {"path": [NAME], "review_reason": DRAFT_FAILED}, seq=seq
        )
    except Exception as err:
        _log.warning(
            "draft_model_unavailable", ticket_id=state["ticket_id"], error=type(err).__name__
        )
        return await record_update(
            ctx, NAME, {"path": [NAME], "review_reason": MODEL_UNAVAILABLE}, seq=seq
        )
    uncovered = uncovered_subtasks(output, data.subtasks)
    if uncovered:  # the output guard of M6.2b refuses it; logged here
        _log.info("draft_uncovered_subtasks", ticket_id=state["ticket_id"], count=len(uncovered))
    output = output.model_copy(update={"language": language.code})
    rendered = render_reply(
        output,
        ticket_ref=read.ticket_ref,
        original_subject=read.subject,
        offer_english=language.offer_english,
    )
    draft_id = uuid4()
    ticket_id, message_id = UUID(state["ticket_id"]), UUID(state["message_id"])
    followup = bool(not_issued) and not read.has_drafts

    async def write(session: AsyncSession) -> dict[str, Any]:
        latest = (
            await session.execute(
                select(ReplyDraft.version)
                .where(ReplyDraft.message_id == message_id)
                .order_by(ReplyDraft.version.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        version = (latest or 0) + 1
        await session.execute(
            sql_update(ReplyDraft)
            .where(ReplyDraft.message_id == message_id, ReplyDraft.status != SUPERSEDED)
            .values(status=SUPERSEDED)
        )
        session.add(
            ReplyDraft(
                id=draft_id,
                ticket_id=ticket_id,
                message_id=message_id,
                version=version,
                kind=kind,
                language=language.code,
                subject=rendered.subject,
                body_text=rendered.body_text,
                paragraphs=[p.model_dump(mode="json") for p in output.paragraphs],
                citations=_citations(output),
                commitments=[c.model_dump(mode="json") for c in output.commitments],
                status=READY,
                author=ACTOR,
            )
        )
        await session.flush()
        await append_event(
            session,
            ticket_id=ticket_id,
            type=EVENT_CREATED,
            actor=ACTOR,
            payload={
                "draft_id": str(draft_id),
                "message_id": str(message_id),
                "version": version,
                "kind": kind,
                "language": language.code,
            },
        )
        if followup:
            for doc in not_issued:
                session.add(
                    Notification(
                        recipient=f"pool:{FOLLOWUP_POOL}", kind=FOLLOWUP_KIND, ticket_id=ticket_id
                    )
                )
                await append_event(
                    session,
                    ticket_id=ticket_id,
                    type=EVENT_FOLLOWUP,
                    actor=ACTOR_SYSTEM,
                    payload={
                        "pool": FOLLOWUP_POOL,
                        "document_type": doc,
                        "reason": "document_not_issued",
                    },
                )
        return {
            "path": [NAME],
            "draft": {
                "draft_id": str(draft_id),
                "version": version,
                "kind": kind,
                "language": language.code,
                "status": READY,
                # M6.2b: the knowledge-base chunks of the context (ids only), for guard_output
                "kb_ids": [k.chunk_id for k in retrieved.blocks],
            },
        }

    return await record_effect(ctx, NAME, write, seq=seq)


__all__ = [
    "AGENT_NOT_ACTIONABLE",
    "DRAFT_FAILED",
    "EVENT_CREATED",
    "EVENT_FOLLOWUP",
    "KB_UNAVAILABLE",
    "NAME",
    "NO_GROUNDING",
    "draft_reply",
    "executed_view",
    "guard_feedback",
    "not_issued_documents",
    "read_run",
    "subtask_order",
    "verdict_view",
]
