"""The job of a draft that a person asked for (M8.0b; m8-plan §3): one `draft_suggestions` row goes
from `queued` to `ready` or `failed`.

It is no run of the agent: it takes no lease, runs no graph, sends nothing and writes nothing but
its own row. The facts are chosen by code: up to `MAX_ORDERS` orders that the stored
classification of the message names, read with the tools of `READS` and no other as the verified
sender, the knowledge base, and the actions carried out on the ticket. A read that fails is left
out. The logs name ids and exception classes, never a text.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC
from typing import Any, cast
from uuid import UUID

from sqlalchemy import func, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import GraphDeps
from agent.drafting.context import ToolBlock
from agent.drafting.derived import derived_facts, not_found_facts
from agent.drafting.facts import Fact, to_json
from agent.drafting.language import ReplyLanguage, reply_language
from agent.drafting.on_request import DRAFT_FAILED, DraftRequest, DraftResult, write_draft
from agent.held_reply import reply_recipient
from agent.nodes.classify import MAX_SUBJECT_CHARS, message_input
from agent.nodes.draft_reply import MAX_KB_QUERY_CHARS, search_kb, translated_from
from agent.normalize.text import strip_quotes_and_signature
from agent.pipeline import deps_of_run
from agent.sop.call_tool import OK, execute
from agent.sop.context import from_ticket_buyer
from agent.tools.mcp_caller import RunIdentity
from common.approvals.models import DraftSuggestion
from common.logging import get_logger
from common.tickets.models import Message, Ticket

ORDER, TRACKING, INVOICE = "get_order", "get_shipment_tracking", "get_invoice"
READS: frozenset[str] = frozenset({ORDER, TRACKING, INVOICE})  # the only tools it can call
MAX_ORDERS = 2
MAX_REFERENCES = 4  # an order may be named by both of its numbers
QUEUED, READY, FAILED = "queued", "ready", "failed"

_log = get_logger(__name__)

# As approved, in the order carried out
_EXECUTED = text(
    "SELECT e.payload ->> 'action_type' AS type, e.payload ->> 'entity_id' AS so_no,"
    " coalesce(r.approved_actions, r.actions) -> CAST(e.payload ->> 'action_index' AS int)"
    " -> 'payload' AS payload FROM app.ticket_events e"
    " LEFT JOIN app.approval_requests r ON r.id::text = e.payload ->> 'approval_id'"
    " WHERE e.ticket_id = :t AND e.type = 'action.executed' AND e.payload ->> 'outcome' = 'ok'"
    " ORDER BY e.id"
)


@dataclass(frozen=True)
class _Asked:
    """What the rows say, read before any call."""

    identity: RunIdentity
    instruction: str
    subject: str
    email: str
    attachments: tuple[tuple[str, str], ...]
    written: str  # subject and body as the buyer wrote them
    query: str
    language: ReplyLanguage
    intents: list[str]
    references: list[str]
    invoice: bool
    executed: list[Fact]
    recipient: str | None


async def write_suggestion(deps: GraphDeps, suggestion_id: UUID) -> str:
    """ "unknown", "finished" (nothing to do), "ready" or "failed"."""
    async with deps.session_factory() as session:
        row = await session.get(DraftSuggestion, suggestion_id)
        if row is None or row.status != QUEUED:
            return "unknown" if row is None else "finished"
        ticket = await session.get_one(Ticket, row.ticket_id)
        message = await session.get_one(Message, row.message_id)
        asked = await _read(session, row, ticket, message)
        await session.rollback()
    try:
        if asked is None:  # the API accepts a verified contact's message only
            result = DraftResult(DRAFT_FAILED)
        else:
            request = await _request(deps, asked)
            result = await write_draft(deps.models, request, guard_timeout_s=deps.guard_timeout_s)
    except Exception as err:  # the person waits for an answer
        _log.warning(
            "draft_request_failed", request_id=str(suggestion_id), error=type(err).__name__
        )
        result = DraftResult(DRAFT_FAILED)
    status = READY if result.reason is None else FAILED
    async with deps.session_factory() as session, session.begin():
        await session.execute(
            update(DraftSuggestion)
            # the API may have ended it meanwhile
            .where(DraftSuggestion.id == suggestion_id, DraftSuggestion.status == QUEUED)
            .values(
                status=status,
                reason=result.reason,
                language=None if asked is None else asked.language.code,
                body_text=result.body_text,
                findings=result.findings,
                facts=to_json(result.facts),
                finished_at=func.now(),
            )
        )
    _log.info("draft_request_done", request_id=str(suggestion_id), status=status)
    return status


def _strings(value: object) -> list[str]:
    items = cast(list[object], value) if isinstance(value, list) else []
    return [v for v in items if isinstance(v, str) and v]


def _intents(classification: Mapping[str, Any]) -> list[str]:
    scores = [classification.get("primary"), *(classification.get("secondary") or [])]
    found = [cast(Mapping[str, Any], s).get("intent") for s in scores if isinstance(s, Mapping)]
    return [i for i in found if isinstance(i, str)]


async def _read(
    session: AsyncSession, row: DraftSuggestion, ticket: Ticket, message: Message
) -> _Asked | None:
    if not from_ticket_buyer(message, ticket) or message.buyer_id is None:
        return None
    found = await message_input(session, message)
    subject = message.subject or ""
    body = strip_quotes_and_signature(message.body_text or "")
    # the drafter's own input, without the subject that the request adds again
    email = found[0].removeprefix(f"Subject: {subject.strip()[:MAX_SUBJECT_CHARS]}").strip()
    classification = message.classification or {}
    entities = cast(Mapping[str, Any], classification.get("entities") or {})
    references = [*_strings(entities.get("so_numbers")), *_strings(entities.get("po_numbers"))]
    return _Asked(
        identity=RunIdentity(
            ticket_id=str(ticket.id),
            message_id=str(message.id),
            sender_verified=True,
            acting_buyer_id=message.buyer_id,
        ),
        instruction=row.instruction,
        subject=subject[:MAX_SUBJECT_CHARS],
        email=email if message.body_en else "\n\n".join(p for p in (body, email) if p),
        attachments=found.attachments,
        written=f"{subject}\n{body}",
        query=f"{subject}\n{message.body_en or body}".strip()[:MAX_KB_QUERY_CHARS],
        language=reply_language(
            body if body.strip() else subject,
            classification,
            translated_from=translated_from(message),
        ),
        intents=_intents(classification),
        references=list(dict.fromkeys(references))[:MAX_REFERENCES],
        invoice=bool(_strings(entities.get("invoice_numbers"))),
        executed=await _executed(session, ticket.id),
        recipient=reply_recipient(ticket, message),
    )


async def _executed(session: AsyncSession, ticket_id: UUID) -> list[Fact]:
    facts: list[Fact] = []
    seen: dict[str, int] = {}
    for type_, so_no, payload in (await session.execute(_EXECUTED, {"t": ticket_id})).all():
        content: dict[str, Any] = {"action_type": type_, "so_no": so_no}
        if isinstance(payload, Mapping):
            fields = cast(Mapping[str, Any], payload)
            amount = fields.get("amount")
            if isinstance(amount, Mapping):
                content |= cast(Mapping[str, Any], amount)
            if isinstance(fields.get("doc_type"), str):
                content["doc_type"] = fields["doc_type"]
        seen[type_] = seen.get(type_, 0) + 1
        suffix = "" if seen[type_] == 1 else f":{seen[type_]}"
        facts.append(Fact(f"executed:{type_}{suffix}", content))
    return facts


async def _orders(deps: GraphDeps, asked: _Asked) -> list[Fact]:
    """The facts of the named orders; each result says which order it belongs to."""
    blocks: list[ToolBlock] = []
    failed: list[dict[str, Any]] = []
    orders: list[str] = []

    async def read(name: str, arguments: dict[str, Any]) -> Any:
        call = {"name": name, "arguments": arguments}
        outcome = await execute(deps, asked.identity, READS, call)
        if outcome.outcome == OK:
            return outcome.content
        failed.append(
            {
                "name": name,
                "outcome": outcome.outcome,
                "error_type": outcome.error_type,
                "reference": arguments.get("ref"),
            }
        )
        return None

    for reference in asked.references:
        if len(orders) == MAX_ORDERS:
            break
        order = await read(ORDER, {"ref": reference})
        so_no = cast(Mapping[str, Any], order).get("so_no") if isinstance(order, Mapping) else None
        if not isinstance(so_no, str) or so_no in orders:
            continue
        orders.append(so_no)
        n = len(orders)
        blocks.append(ToolBlock(f"order-{n}", order))
        more = [(TRACKING, "tracking")] + ([(INVOICE, "invoices")] if asked.invoice else [])
        for name, tag in more:
            result = await read(name, {"so_no": so_no})
            if isinstance(result, Mapping):
                content = {"so_no": so_no, **cast(Mapping[str, Any], result)}
                blocks.append(ToolBlock(f"{tag}-{n}", content))
    found = [Fact(f"tool:{b.tag}", b.content) for b in blocks]
    built = [
        *derived_facts(blocks),
        *not_found_facts([{"calls": failed}], message_text=asked.written),
    ]
    return [*found, *(Fact(f.tag, dict(f.content)) for f in built)]


async def _request(deps: GraphDeps, asked: _Asked) -> DraftRequest:
    deps = await deps_of_run(deps)
    orders = await _orders(deps, asked)
    return DraftRequest(
        subject=asked.subject,
        email=asked.email,
        attachments=asked.attachments,
        language=asked.language.code,
        offer_english=asked.language.offer_english,
        intents=asked.intents,
        instruction=asked.instruction,
        facts=[*orders, *asked.executed],
        kb=(await search_kb(deps, asked.query)).blocks,
        run_date=deps.clock().astimezone(UTC).date(),
        own_domains=deps.own_domains,
        recipient=asked.recipient,
    )


__all__ = ["READS", "write_suggestion"]
