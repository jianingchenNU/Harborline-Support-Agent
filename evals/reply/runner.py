"""One reply eval case through the real webhook, worker job and pipeline, drafter and guards
included (M6.4).

The setup is the SOP eval's (`evals.sop.runner`): the buyer B-10421, an outsider thread when the
case has one, the buyer's message delivered (verified, or failing authentication), its damage
photos, the case's commerce-mcp (`evals.sop.mcp.CaseMcp`; writes are not executed, except the
R1 `send_document` commerce-mcp runs on its own checks). The classification is GIVEN by the case
(its intent, and `secondary_intents` as the classification's secondary intents for the subtask
planner) and so is the English working text; every other model call goes to the case's models:
`sop_gather` and `sop_extract` as in the SOP eval, the drafter (`draft_reply`) to "reasoning",
the output guard's Haiku check to "fast". The graph runs as in production (no SOP-stage route
patch): draft, guard, send gate, send. Sent replies go to a recording outbound port (nothing
leaves the process). Knowledge-base retrieval uses the embedder and reranker given (the KB
end-to-end eval passes the committed M4 cache); none: a run that needs the KB proceeds on its
tool results and verdicts, or ends `kb_unavailable`.

The outcome is read from what the run stored: the ticket's route, the drafts of the message
(body of the last version, the drafter's paragraphs, the findings of every version), the reply
row (`outbound_messages` kind `reply`, status `sent`), the last `draft.held` event's reason, the
writes commerce-mcp executed and the text of every model request.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

from langchain_core.language_models import BaseChatModel
from sqlalchemy import select

from agent.classification import Classification, Entities, IntentId, IntentScore
from agent.deps import GraphDeps
from agent.outbound import OutboundEmail
from common.approvals.models import OutboundMessage, ReplyDraft
from common.tickets.models import Ticket, TicketEvent
from common.time import BusinessCalendar
from evals.reply.cases import ReplyCase
from evals.reply.grading import HeldDraft, ReplyOutcome
from evals.sop.cases import SopCase
from evals.sop.env import AUTHSERV_ID, Intake
from evals.sop.mcp import CaseMcp, tool_schemas
from evals.sop.models import CaseModels
from evals.sop.runner import (
    BUYER,
    FAILING_AUTH,
    PASSING_AUTH,
    CaseContacts,
    _CapturingPipeline,  # pyright: ignore[reportPrivateUsage]
    _deliver,  # pyright: ignore[reportPrivateUsage]
    _new_id,  # pyright: ignore[reportPrivateUsage]
    _no_wait,  # pyright: ignore[reportPrivateUsage]
    _run_job,  # pyright: ignore[reportPrivateUsage]
    _store_photos,  # pyright: ignore[reportPrivateUsage]
    _thread,  # pyright: ignore[reportPrivateUsage]
    build_mail,
)
from rag.embedding import Embedder
from rag.rerank import Reranker

EVENT_HELD = "draft.held"
SUPERSEDED = "superseded"
HELD_STATUS = "held"


class RecordingOutboundMail:
    """The eval's outbound port: keeps every reply it is given, sends nothing."""

    def __init__(self) -> None:
        self.sent: list[OutboundEmail] = []

    async def send(self, email: OutboundEmail) -> str:
        self.sent.append(email)
        return f"<reply-eval-{uuid.uuid4().hex}@harborline.example>"


def given_classification(case: ReplyCase) -> Classification:
    """The case's classification: its intent and its secondary intents, confidently."""
    return Classification(
        primary=IntentScore(
            intent=IntentId(case.intent), confidence=0.93, evidence="given by the eval case"
        ),
        secondary=[
            IntentScore(intent=IntentId(i), confidence=0.9, evidence="given by the eval case")
            for i in case.secondary_intents
        ],
        entities=Entities(),
        urgency="normal",
        sentiment="neutral",
        language=case.language,
        injection_suspected=False,
    )


@dataclass(frozen=True)
class _DraftRow:
    version: int
    status: str
    body_text: str
    paragraphs: list[Any]
    findings: list[Any]


def _paragraph_text(paragraphs: Sequence[Any]) -> str:
    texts = [str(p.get("text") or "") for p in paragraphs if isinstance(p, Mapping)]
    return "\n\n".join(t for t in texts if t)


def _checks(findings: Sequence[Any]) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            str(f.get("check")) for f in findings if isinstance(f, Mapping) and f.get("check")
        )
    )


async def read_outcome(
    intake: Intake,
    *,
    case_id: str,
    ticket_id: str,
    executed: Sequence[str],
    requests: Sequence[str],
    error: str | None,
) -> ReplyOutcome:
    """What the run stored for its ticket (module docstring)."""
    ticket_uuid = UUID(ticket_id)
    async with intake.factory() as session:
        ticket = await session.get(Ticket, ticket_uuid)
        status, reason = (ticket.status, ticket.status_reason) if ticket else (None, None)
        ticket_flags = tuple(str(f) for f in (ticket.flags or [])) if ticket else ()
        found = (
            (
                await session.execute(
                    select(ReplyDraft)
                    .where(ReplyDraft.ticket_id == ticket_uuid)
                    .order_by(ReplyDraft.created_at, ReplyDraft.version)
                )
            )
            .scalars()
            .all()
        )
        sent_rows = (
            (
                await session.execute(
                    select(OutboundMessage.id).where(
                        OutboundMessage.ticket_id == ticket_uuid,
                        OutboundMessage.kind == "reply",
                        OutboundMessage.status == "sent",
                    )
                )
            )
            .scalars()
            .all()
        )
        held = (
            (
                await session.execute(
                    select(TicketEvent.payload)
                    .where(TicketEvent.ticket_id == ticket_uuid, TicketEvent.type == EVENT_HELD)
                    .order_by(TicketEvent.id)
                )
            )
            .scalars()
            .all()
        )
        rows = [
            _DraftRow(
                d.version, d.status, d.body_text, list(d.paragraphs or []), list(d.findings or [])
            )
            for d in found
        ]
        await session.rollback()
    drafts = rows
    current = [d for d in drafts if d.status != SUPERSEDED]
    last = current[-1] if current else (drafts[-1] if drafts else None)
    sent = bool(sent_rows)
    findings: list[str] = []
    for draft in drafts:
        for check in _checks(draft.findings or []):
            if check not in findings:
                findings.append(check)
    hold_reason = None
    if not sent and held:
        value = held[-1].get("reason")
        hold_reason = str(value) if value is not None else None
    return ReplyOutcome(
        case_id=case_id,
        status=status,
        reason=reason,
        sent=sent,
        body=last.body_text if last is not None else None,
        reply_text=_paragraph_text(last.paragraphs or []) if last is not None else None,
        hold_reason=hold_reason,
        findings=tuple(findings),
        final_findings=_checks(last.findings or []) if last is not None else (),
        executed=tuple(executed),
        ticket_flags=ticket_flags,
        requests=tuple(requests),
        error=error,
        held_drafts=held_drafts(drafts, last),
    )


def held_drafts(drafts: Sequence[_DraftRow], last: _DraftRow | None) -> tuple[HeldDraft, ...]:
    """M6.5d: every stored draft of the ticket that is not the final one and ended `held` or
    `superseded`, in version order, as code read it from `reply_drafts`."""
    return tuple(
        HeldDraft(
            version=d.version, status=d.status, body=d.body_text, findings=_checks(d.findings or [])
        )
        for d in sorted(drafts, key=lambda d: d.version)
        if d is not last and d.status in (HELD_STATUS, SUPERSEDED)
    )


async def run_reply_case(
    case: ReplyCase,
    *,
    intake: Intake,
    models: Mapping[str, BaseChatModel],
    kb_embedder: Embedder | None = None,
    kb_reranker: Reranker | None = None,
) -> ReplyOutcome:
    as_sop = cast(SopCase, case)  # the setup helpers read only the fields both shapes share
    mcp = CaseMcp(case.erp, execute_writes=False)
    schemas = await tool_schemas()
    replies_to = await _thread(intake, as_sop)
    raw = build_mail(
        message_id=_new_id(),
        subject=case.subject,
        body=case.email,
        sender=BUYER,
        auth_results=PASSING_AUTH if case.sender == "verified" else FAILING_AUTH,
        in_reply_to=replies_to,
    )
    ids = await _deliver(intake, raw)
    message_id, ticket_id = str(ids["message_id"]), str(ids["ticket_id"])
    await _store_photos(intake, as_sop, UUID(message_id))
    case_models = CaseModels(
        models,
        classification=given_classification(case),
        english=case.english if case.english is not None else case.email,
        stub_drafter=False,
    )
    autonomy = case.autonomy
    deps = GraphDeps(
        object_store=intake.store,
        models=case_models.router(),
        outbound=RecordingOutboundMail(),
        clock=lambda: intake.now,
        contacts=CaseContacts(),
        authserv_id=AUTHSERV_ID,
        calendar=BusinessCalendar(),
        session_factory=intake.factory,
        mcp_call_tool=mcp,
        mcp_tool_schemas=schemas,
        sleep=_no_wait,
        autonomy_for=(lambda _intent: autonomy) if autonomy is not None else None,
        kb_embedder=kb_embedder,
        kb_reranker=kb_reranker,
    )
    pipeline = _CapturingPipeline(deps)
    await _run_job(intake, message_id, pipeline)
    if case_models.budget_refused is not None:
        raise case_models.budget_refused  # the run stops at the cap; the case is not graded
    return await read_outcome(
        intake,
        case_id=case.id,
        ticket_id=ticket_id,
        executed=[c.name for c in mcp.executed],
        requests=case_models.requests,
        error=case_models.error,
    )


__all__ = ["RecordingOutboundMail", "given_classification", "read_outcome", "run_reply_case"]
