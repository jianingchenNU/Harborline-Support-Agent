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

M6.4 (KB end-to-end dev round 2): a KB-only run (`needs_kb`, no tool result, no verdict, no
executed action) asks `KbDraftOutput` instead, with the addendum `draft_reply_kb_only` appended to
the system message; the answer declares its `coverage`. `not_covered` stores no draft and sends
nothing: review reason `no_grounding` (→ `human_review`), event `draft.not_covered`
{message_id, coverage}. `answered` and `partly` take the normal path; `draft.created` then carries
`coverage`. Every other run keeps `DraftOutput` and the plain system message.

M6.5 (owner rulings of 2026-12-21):
- a) `DraftOutput.handoff`: a draft that names a reason (`conflicting_records`, `missing_data`,
  `needs_specialist`) is stored as usual and makes the reason the run's review reason (when the
  run has none that needs a human): the ticket ends `human_review` with it, never resolved. ONE
  notification `pool:specialist` / `handoff` and ONE event `ticket.handoff` {message_id, reason,
  pool} (actor `system`) per message. `not_covered` wins over a handoff.
- b) The context carries facts code built (`agent.drafting.derived`): the open balance of each
  typed customer invoice (`[derived:open_balance:<no>]`) and a fixed statement for each order
  reference the buyer wrote that `get_order` did not find (`[not_found:<reference>]`); both are
  citable.
- c) A paragraph with `decline: internal_data` gets the sentence code writes
  (`agent.drafting.decline.apply_declines`) before it is rendered or stored. `verdict:<intent>` is
  a citable id when that verdict is in the context; the drafter's own repair lets an unknown
  `verdict:` id through to the output guard, whose code checks report `unknown_citation` and
  trigger the one redraft (lead ruling): it is never accepted or sent.

The effect (one fenced transaction): the earlier drafts of the message become `superseded`, except
one that a person released or discarded (M7.B6), the new version is stored (`ready`; `send_gate`
holds it), event `draft.created`
{draft_id, message_id, version, kind, language} (actor `agent`: the text is model output). A
requested document that is not issued gives ONE `document_followup` notification to
`pool:documentation` and ONE event `ticket.followup_created` per message. An `approved` draft of
the message (an approver's text, change F) is used as it is: no model call, no new version.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast
from uuid import UUID, uuid4

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from sqlalchemy import select, text
from sqlalchemy import update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession

from agent.classify import human_content
from agent.deps import (
    GraphDeps,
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
from agent.drafting.decline import apply_declines
from agent.drafting.derived import derived_facts, not_found_facts
from agent.drafting.facts import Fact, to_json
from agent.drafting.language import reply_language
from agent.drafting.models import (
    HANDOFF_KIND,
    HANDOFF_POOL,
    HANDOFF_REASONS,
    MAX_PARAGRAPHS,
    DraftOutput,
    KbDraftOutput,
)
from agent.drafting.ports import name_ports
from agent.drafting.render import render_reply
from agent.drafting.version import (
    PHASE_EXECUTED,
    PHASE_REJECTED,
    executed_ok,
    pass_seq,
    phase_of,
)
from agent.held_reply import draft_time
from agent.llm.failures import failure_reason
from agent.nodes.classify import build_input, message_input
from agent.nodes.request_approval import actions_await_request
from agent.normalize.language import DEFAULT_LANGUAGE
from agent.normalize.text import strip_quotes_and_signature
from agent.prompt_files import load_prompt
from agent.sop.context import from_ticket_buyer
from agent.sop.facts import (
    CLAIM_LINES,
    claim_lines_of,
    claim_value,
    document_types_of,
    documents_issued,
    is_overpayment,
)
from agent.state import TicketState
from agent.tools.kb_search import KbSearchInput, kb_search
from common.approvals.models import DECIDED_DRAFT_STATUSES, Notification, ReplyDraft
from common.logging import get_logger
from common.reply_numbers import reply_evidence_from
from common.tickets.actionable import agent_actionable
from common.tickets.events import append_event
from common.tickets.models import Message, TicketEvent
from guards.output import evidence_from, undeclared_amounts
from policy.sops.registry import default_sop_registry
from rag.retrieval import RetrievalParams

NAME = "draft_reply"
PROMPT = "draft_reply"
KB_ONLY_PROMPT = "draft_reply_kb_only"  # M6.4: appended for a KB-only draft
ROLE = "reasoning"
ACTOR = "agent"  # the draft is model output (owner ruling 1)
ACTOR_SYSTEM = "system"
EVENT_CREATED = "draft.created"
EVENT_NOT_COVERED = "draft.not_covered"
EVENT_HANDOFF = "ticket.handoff"
# M6.5a: run reasons a handoff replaces (none of them ends with a person: a handoff ALWAYS ends in
# `human_review`, owner ruling 1); a stronger human-needed reason of the run stays
HANDOFF_REPLACES: frozenset[str | None] = frozenset({None, "reply_required", "needs_info"})
VERDICT_PREFIX = "verdict:"
NOT_COVERED = "not_covered"
EVENT_FOLLOWUP = "ticket.followup_created"
FOLLOWUP_POOL = "documentation"
FOLLOWUP_KIND = "document_followup"
KB_INTENTS: frozenset[str] = frozenset({"customs_duties_inquiry", "product_info", "other"})
NO_GROUNDING = "no_grounding"
KB_UNAVAILABLE = "kb_unavailable"
DRAFT_FAILED = "draft_failed"
AGENT_NOT_ACTIONABLE = "agent_not_actionable"
NEEDS_INFO = "needs_info"
UNVERIFIED_RECIPIENT = "unverified_recipient"
DOCUMENT_TYPE = "document_type"
SEND_DOCUMENT = "send_document"
STATED_AMOUNT = "stated_amount"  # a commitment that code declared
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
    asked = state.get("review_reason") == NEEDS_INFO or any(
        r.get("review_reason") == NEEDS_INFO for r in records(state.get("sop_results"))
    )
    if asked and ask_for:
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


def kb_only(state: Mapping[str, Any], not_issued: Sequence[str]) -> bool:
    """M6.4: the draft rests on retrieved documents alone: `needs_kb` holds and the run has no
    tool result, no verdict and no executed action."""
    sop_results = records(state.get("sop_results"))
    return (
        needs_kb(state, not_issued)
        and not tool_blocks(sop_results)
        and not any(isinstance(r.get("verdict"), Mapping) for r in sop_results)
        and not executed_ok(state)
    )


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
    translated_from: str | None = None  # the classifier read our English translation


def translated_from(message: Message) -> str | None:
    """The language intake found, when `body_en` is our translation (`normalize` copies an English
    mail)."""
    return message.language if message.body_en and message.language != DEFAULT_LANGUAGE else None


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
            translated_from=translated_from(message),
        )
        await session.rollback()
    return read


# --- retrieval ------------------------------------------------------------------------------
@dataclass(frozen=True)
class Retrieved:
    reason: str | None  # no_grounding | kb_unavailable | None
    blocks: tuple[KbBlock, ...] = ()


async def retrieve(ctx: RunContext, query: str) -> Retrieved:
    """`search_kb` inside a run: the lease is renewed first."""
    if ctx.deps.kb_embedder is not None and ctx.deps.kb_reranker is not None and query.strip():
        await keep_lease(ctx)  # LeaseLost propagates
    return await search_kb(ctx.deps, query)


async def search_kb(deps: GraphDeps, query: str) -> Retrieved:
    """Code-run retrieval with the frozen M4 parameters; the buyer's text as it is."""
    if deps.kb_embedder is None or deps.kb_reranker is None:
        return Retrieved(KB_UNAVAILABLE)
    if not query.strip():
        return Retrieved(NO_GROUNDING)
    try:
        async with deps.session_factory() as session:
            result = await kb_search(
                KbSearchInput(query=query[:MAX_KB_QUERY_CHARS]),
                session=session,
                embedder=deps.kb_embedder,
                reranker=deps.kb_reranker,
                now=deps.clock(),
                params=RetrievalParams(),
            )
            langs = await chunk_languages(session, [r.chunk_id for r in result.results])
            await session.rollback()
    except Exception as err:
        _log.warning("draft_retrieval_failed", error=type(err).__name__)
        return Retrieved(KB_UNAVAILABLE)
    if result.status == "unavailable":
        return Retrieved(KB_UNAVAILABLE)
    if result.status != "ok" or not result.results:
        return Retrieved(NO_GROUNDING)
    return Retrieved(
        None,
        tuple(KbBlock(r.chunk_id, r.text, langs.get(r.chunk_id) or "en") for r in result.results),
    )


_CHUNK_LANGS = text(
    "SELECT c.chunk_id, d.lang FROM app.kb_chunks c JOIN app.kb_documents d"
    " ON d.id = c.document_id WHERE c.chunk_id = ANY(CAST(:ids AS text[]))"
)


async def chunk_languages(session: AsyncSession, chunk_ids: Sequence[str]) -> dict[str, str]:
    """The language of each chunk's document (lead ruling L4: a chunk is read with its own
    language)."""
    if not chunk_ids:
        return {}
    rows = (await session.execute(_CHUNK_LANGS, {"ids": list(chunk_ids)})).all()
    return {str(r[0]): str(r[1]) for r in rows if r[1]}


# --- the model ------------------------------------------------------------------------------
class DraftFailed(Exception):
    """The answers cited ids outside the context twice, or did not fit the schema."""


async def ask_model(
    ctx: RunContext, context: str, known: frozenset[str], *, kb_only_draft: bool = False
) -> DraftOutput:
    """One request, and one repair when the answer cites an unknown id or does not parse.
    `DraftFailed` after the repair; any other failure propagates (`model_unavailable`).

    A KB-only draft (M6.4) asks `KbDraftOutput` with the addendum appended to the system
    message; a `not_covered` answer is returned as it is (no draft is stored, so no repair)."""
    system = load_prompt(PROMPT).text
    schema: type[DraftOutput] = DraftOutput
    if kb_only_draft:
        system = f"{system}\n\n{load_prompt(KB_ONLY_PROMPT).text}"
        schema = KbDraftOutput
    return await ask_drafter(
        ctx.deps.models.get(ROLE),
        system,
        context,
        known,
        schema=schema,
        before_repair=lambda: keep_lease(ctx),
    )


async def ask_drafter(
    model: BaseChatModel,
    system: str,
    context: str,
    known: frozenset[str],
    *,
    schema: type[DraftOutput] = DraftOutput,
    before_repair: Callable[[], Awaitable[None]] | None = None,
) -> DraftOutput:
    """The requests of `ask_model`, without a run: also for a draft on request (M8.0b)."""
    structured = model.with_structured_output(schema, method="json_schema")
    human = context
    for attempt in range(2):
        if attempt and before_repair is not None:
            await before_repair()
        try:
            answer: Any = await structured.ainvoke(
                [SystemMessage(content=system), HumanMessage(content=human)]
            )
            output = schema.model_validate(answer)
        except Exception as err:
            if _is_parse_error(err):
                human = context + "\n\n" + "Your previous answer did not fit the schema."
                continue
            raise
        if isinstance(output, KbDraftOutput) and output.coverage == NOT_COVERED:
            return output
        # an unknown `verdict:` id goes on to the output guard (unknown_citation, one redraft)
        unknown = [u for u in unknown_citations(output, known) if not u.startswith(VERDICT_PREFIX)]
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


def claimed_facts(sop_results: Sequence[Mapping[str, Any]]) -> list[Fact]:
    """The typed claim lines that a verdict was calculated with, marked as the buyer's statement.
    Only lines of the ERP order (`claim_value`): an item code that is not on it is text of the
    mail. An overpayment is calculated without claim lines."""
    found: list[Fact] = []
    for result in sop_results:
        facts = cast(Mapping[str, Any], result.get("facts") or {})
        lines = claim_lines_of(facts.get(CLAIM_LINES))
        if not isinstance(result.get("verdict"), Mapping) or claim_value(facts, facts) is None:
            continue
        if is_overpayment(str(result.get("sop_id")), facts):
            continue
        content = {"stated_by": "buyer", "confirmed_by_us": False, "claimed_lines": lines}
        found.append(Fact(f"derived:claimed_by_buyer:{result.get('intent')}", content))
    return found


def commitments_of(output: DraftOutput, body: str, data: DraftContextInput) -> list[dict[str, Any]]:
    """What the model declared and, added by code, every authorised amount that the text states
    without a declaration (owner 2026-12-24: no reason to write the draft again)."""
    declared = [c.model_dump(mode="json") for c in output.commitments]
    try:
        evidence = evidence_from(
            verdicts=[view for _, view in data.verdicts], executed=data.executed, tools=[], kb=[]
        )
        missing = undeclared_amounts(body, declared, evidence, lang=data.language)
    except Exception:  # the output guard reads the same text and holds the draft
        _log.warning("undeclared_amounts_failed")
        return declared
    added = [{"kind": STATED_AMOUNT, "amount_minor": m, "currency": c} for m, c in missing]
    return [*declared, *added][:MAX_PARAGRAPHS]  # the limit of `DraftOutput.commitments`


def facts_of(data: DraftContextInput, cited: Sequence[str]) -> list[Fact]:
    """M8.0: what the model check judges the draft against: every fact of the context, and of the
    retrieved documents those the draft cites."""
    return [
        *(Fact(f"verdict:{intent}", dict(verdict)) for intent, verdict in data.verdicts),
        *(Fact(f"tool:{t.tag}", t.content) for t in data.tools),
        *(Fact(f.tag, dict(f.content)) for f in [*data.derived, *data.not_found]),
        *(Fact(f"executed:{a['action_type']}", dict(a)) for a in data.executed),
        *(Fact(f"kb:{k.chunk_id}", k.block) for k in data.kb if f"kb:{k.chunk_id}" in cited),
    ]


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
    language = reply_language(
        read.language_text, state.get("classification"), translated_from=read.translated_from
    )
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
    kb_only_draft = kb_only(state, not_issued)
    if needs_kb(state, not_issued):
        retrieved = await retrieve(ctx, read.query)
        if retrieved.reason is not None and not (tools or verdicts):
            # the knowledge base was the only ground: no draft without it
            update = {"path": [NAME], "review_reason": retrieved.reason}
            return await record_update(ctx, NAME, update, seq=seq)
    claimed = claimed_facts(sop_results) if read.from_buyer else []
    derived = derived_facts(tools)
    not_found = (
        not_found_facts(sop_results, message_text=f"{read.subject}\n{read.language_text}")
        if read.from_buyer
        else []
    )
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
        derived=derived,
        not_found=not_found,
    )
    context = render_context(data)
    feedback = guard_feedback(records(state.get("guard_findings")))
    if feedback:  # M6.2b: the one redraft after a failing guard pass
        context = f"{context}\n{feedback}"
    await keep_lease(ctx)  # LeaseLost propagates
    try:
        output = await ask_model(ctx, context, known_ids(data), kb_only_draft=kb_only_draft)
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
            ctx, NAME, {"path": [NAME], "review_reason": failure_reason(err)}, seq=seq
        )
    coverage = output.coverage if isinstance(output, KbDraftOutput) else None
    if coverage == NOT_COVERED:
        return await record_not_covered(ctx, state, seq=seq)
    uncovered = uncovered_subtasks(output, data.subtasks)
    if uncovered:  # the output guard of M6.2b refuses it; logged here
        _log.info("draft_uncovered_subtasks", ticket_id=state["ticket_id"], count=len(uncovered))
    output = apply_declines(
        DraftOutput.model_validate(
            output.model_dump(exclude={"coverage"}) | {"language": language.code}
        )
    )
    output = name_ports(output)  # M10.2: a buyer reads no port code
    handoff = output.handoff
    reason_now = state.get("review_reason")
    # the run's reason before any handoff of an earlier pass of this message (the redraft)
    base_reason = (
        (state.get("draft") or {}).get("pre_handoff_reason")
        if reason_now in HANDOFF_REASONS
        else reason_now
    )
    # lead ruling 2026-12-21: while the proposed actions still wait for their approval request
    # the handoff does not touch the run (no reason, no notification, no event): the request is
    # created and carries the draft. The draft keeps the declared handoff (the follow-up check).
    waiting = actions_await_request(state, review_reason=base_reason)
    applied = None if waiting else handoff
    # no handoff (an earlier pass's is void), or a stronger human-needed reason: it stays
    replaces = applied is not None and base_reason in HANDOFF_REPLACES
    new_reason = applied if replaces else base_reason
    rendered = render_reply(
        output,
        ticket_ref=read.ticket_ref,
        original_subject=read.subject,
        offer_english=language.offer_english,
    )
    # M6 gate 3 (ruling R4): the evidence of this run, typed by code, stored with the draft for
    # guard_output and the decision API; never shown to a model, never logged. Owner ruling
    # 2026-12-22: only what the reply number check needs (snapshot version 4)
    snapshot: dict[str, Any] | None
    try:
        snapshot = reply_evidence_from(
            verdicts=[view for _, view in verdicts],
            facts=[
                *(block.content for block in tools),
                *data.executed,
                *(f.content for f in [*derived, *not_found]),
            ],
            kb=[k.block for k in retrieved.blocks if f"kb:{k.chunk_id}" in _citations(output)],
            buyer_texts=[read.current, *(m.text for m in read.earlier)],
            message_id=state["message_id"],  # S3: the snapshot is evidence of this message only
        ).to_json()
    except Exception:  # U9: no snapshot; guard_output rebuilds it, the API refuses numbers
        _log.warning("number_evidence_failed", ticket_id=state["ticket_id"])
        snapshot = None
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
            # a decision of a person stays (M7.B6): `released` and `discarded` are never overwritten
            .where(
                ReplyDraft.message_id == message_id,
                ReplyDraft.status.not_in((SUPERSEDED, *DECIDED_DRAFT_STATUSES)),
            )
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
                commitments=commitments_of(output, rendered.body_text, data),
                status=READY,
                author=ACTOR,
                created_at=await draft_time(session, ticket_id),
                evidence_snapshot=snapshot,
                facts=to_json([*facts_of(data, _citations(output)), *claimed]),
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
                **({} if coverage is None else {"coverage": coverage}),
            },
        )
        if applied is not None and not await handed_off(session, ticket_id, message_id):
            session.add(
                Notification(
                    recipient=f"pool:{HANDOFF_POOL}", kind=HANDOFF_KIND, ticket_id=ticket_id
                )
            )
            await append_event(
                session,
                ticket_id=ticket_id,
                type=EVENT_HANDOFF,
                actor=ACTOR_SYSTEM,
                payload={
                    "message_id": str(message_id),
                    "reason": applied,
                    "pool": HANDOFF_POOL,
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
        out: dict[str, Any] = {
            "path": [NAME],
            "draft": {
                "draft_id": str(draft_id),
                "version": version,
                "kind": kind,
                "language": language.code,
                "status": READY,
                # M6.2b: the knowledge-base chunks of the context (ids only), for guard_output
                "kb_ids": [k.chunk_id for k in retrieved.blocks],
                # M6.5: the draft's handoff and the facts code built, for guard_output
                "handoff": handoff,
                "pre_handoff_reason": base_reason,
                "facts": [
                    {"tag": f.tag, "content": dict(f.content)} for f in [*derived, *not_found]
                ],
            },
        }
        if new_reason != reason_now:
            out["review_reason"] = new_reason
        return out

    return await record_effect(ctx, NAME, write, seq=seq)


async def handed_off(session: AsyncSession, ticket_id: UUID, message_id: UUID) -> bool:
    """Whether this message already handed its ticket off (one notification per message)."""
    stmt = (
        select(TicketEvent.id)
        .where(
            TicketEvent.ticket_id == ticket_id,
            TicketEvent.type == EVENT_HANDOFF,
            TicketEvent.payload["message_id"].astext == str(message_id),
        )
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none() is not None


async def record_not_covered(ctx: RunContext, state: TicketState, *, seq: int) -> dict[str, Any]:
    """M6.4: the retrieved documents do not answer the question: no draft, no reply; the run goes
    to `human_review` / `no_grounding` and the ticket's history says why."""
    ticket_id, message_id = UUID(state["ticket_id"]), UUID(state["message_id"])

    async def write(session: AsyncSession) -> dict[str, Any]:
        await append_event(
            session,
            ticket_id=ticket_id,
            type=EVENT_NOT_COVERED,
            actor=ACTOR,
            payload={"message_id": str(message_id), "coverage": NOT_COVERED},
        )
        return {"path": [NAME], "review_reason": NO_GROUNDING}

    return await record_effect(ctx, NAME, write, seq=seq)


__all__ = [
    "AGENT_NOT_ACTIONABLE",
    "DRAFT_FAILED",
    "EVENT_CREATED",
    "EVENT_FOLLOWUP",
    "EVENT_HANDOFF",
    "EVENT_NOT_COVERED",
    "KB_UNAVAILABLE",
    "NAME",
    "NO_GROUNDING",
    "draft_reply",
    "executed_view",
    "guard_feedback",
    "kb_only",
    "not_issued_documents",
    "read_run",
    "subtask_order",
    "verdict_view",
]
