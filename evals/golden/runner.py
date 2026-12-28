"""One golden case through the real webhook, worker job and pipeline (M8.3).

Unlike the older suites nothing is given: the classifier, the translation, the gathering, the
drafter and the model check of the output all answer. Code replaces only the outside world: the
case's ERP (`evals.sop.mcp.CaseMcp`; a write that reaches it is recorded), the known contacts, the
stored photo descriptions, and an outbound port that keeps the reply."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import timedelta
from email.message import EmailMessage
from typing import Any, cast
from uuid import UUID

from langchain_core.language_models import BaseChatModel
from sqlalchemy import select

from agent.deps import GraphDeps
from agent.pipeline import RunResult
from agent.reply_send import EVENT_SENT
from common.approvals.models import ApprovalRequest, OutboundMessage, ReplyDraft
from common.tickets.events import append_event
from common.tickets.models import Message, Ticket
from common.time import BusinessCalendar
from evals.golden.cases import GoldenAction, GoldenCase
from evals.golden.grading import CLARIFYING, WITHOUT_APPROVAL, GoldenResult
from evals.reply.runner import RecordingOutboundMail
from evals.sop.cases import SopCase
from evals.sop.env import AUTHSERV_ID, Intake
from evals.sop.mcp import CaseMcp, tool_schemas
from evals.sop.models import CaseModels
from evals.sop.runner import (
    CONTACTS,
    DATE,
    MAX_APPROVALS,
    SUPPORT,
    CaseContacts,
    ScriptedApprover,
    _CapturingPipeline,  # pyright: ignore[reportPrivateUsage]
    _deliver,  # pyright: ignore[reportPrivateUsage]
    _new_id,  # pyright: ignore[reportPrivateUsage]
    _no_wait,  # pyright: ignore[reportPrivateUsage]
    _resume_job,  # pyright: ignore[reportPrivateUsage]
    _run_job,  # pyright: ignore[reportPrivateUsage]
    _store_photos,  # pyright: ignore[reportPrivateUsage]
)
from rag.embedding import Embedder
from rag.rerank import Reranker

OWN_DOMAINS = frozenset({"harborline.example"})
WITH_AMOUNT = frozenset({"issue_credit_note", "issue_refund"})
LINE_CHARS = 90


class GoldenContacts(CaseContacts):
    """The known contacts, and their domains for the look-alike check."""

    async def known_domains(self) -> frozenset[str]:
        return frozenset(address.rpartition("@")[2] for address in CONTACTS)


def make_pdf(text: str) -> bytes:
    """One page of plain text, small enough to write by hand."""
    lines: list[str] = []
    for paragraph in text.splitlines():
        words, line = paragraph.split(), ""
        for word in words:
            if line and len(line) + len(word) >= LINE_CHARS:
                lines.append(line)
                line = ""
            line = f"{line} {word}".strip()
        lines.append(line)
    shown = " T* ".join(
        "({}) Tj".format(x.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)"))
        for x in lines
    )
    stream = f"BT /F1 10 Tf 12 TL 50 790 Td {shown} ET".encode("latin-1", "replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    out, offsets = b"%PDF-1.4\n", list[int]()
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        start,
    )


def mail_of(case: GoldenCase, in_reply_to: str | None = None) -> bytes:
    domain = case.sender.rpartition("@")[2]
    real, check = (domain, "pass") if case.authenticated else ("evil.example", "fail")
    mail = EmailMessage()
    mail["Message-ID"] = _new_id()
    mail["Date"] = DATE
    mail["From"] = case.sender
    mail["To"] = SUPPORT
    mail["Subject"] = case.subject
    mail["Authentication-Results"] = (
        f"{AUTHSERV_ID}; spf={check} smtp.mailfrom={real}; dkim={check} header.d={real}"
    )
    if in_reply_to is not None:
        mail["In-Reply-To"] = in_reply_to
    mail.set_content(case.email)
    if case.pdf_text is not None:
        mail.add_attachment(
            make_pdf(case.pdf_text), maintype="application", subtype="pdf", filename="document.pdf"
        )
    return mail.as_bytes()


class _Photos:
    """What `_store_photos` reads of a case."""

    def __init__(self, name: str, damage_photos: int) -> None:
        self.id = name
        self.attachments = self
        self.damage_photos = damage_photos


async def _store_earlier(intake: Intake, case: GoldenCase) -> str | None:
    """The ticket with the fixed earlier messages, as the runs of those mails would have left it;
    the Message-ID the last mail answers. None without earlier messages."""
    if not case.earlier:
        return None
    contact_id, buyer_id, _ = CONTACTS[case.sender]
    asked = case.earlier[-1].ours == CLARIFYING
    subject = case.subject.removeprefix("Re: ")
    start = intake.now - timedelta(days=3)  # outside the window of the reply limit
    answers = ""
    async with intake.factory() as session:
        ticket = Ticket(
            status="awaiting_customer" if asked else "resolved",
            buyer_id=buyer_id,
            contact_id=contact_id,
            primary_intent=case.earlier_intent,
            priority="normal",
        )
        session.add(ticket)
        await session.flush()
        mail: Message | None = None
        for n, earlier in enumerate(case.earlier):
            at = start + timedelta(hours=n)
            row = Message(
                ticket_id=ticket.id,
                direction="outbound" if earlier.ours else "inbound",
                message_id=_new_id(),
                from_addr=SUPPORT if earlier.ours else case.sender,
                to_addrs=[case.sender if earlier.ours else SUPPORT],
                subject=f"Re: {subject}" if earlier.ours else subject,
                body_text=earlier.text,
                body_en=earlier.text,
                language=case.language,
                sender_verified=not earlier.ours,
                buyer_id=None if earlier.ours else buyer_id,
                contact_id=None if earlier.ours else contact_id,
                received_at=at,
                processed_at=at,
            )
            session.add(row)
            await session.flush()
            if earlier.ours is None:
                mail = row
                photos = _Photos(f"{case.id}-{n}", earlier.damage_photos)
                await session.commit()
                await _store_photos(intake, cast(SopCase, photos), row.id)
                continue
            if mail is None:
                raise ValueError(f"{case.id}: the first message is the buyer's")
            answers = row.message_id
            draft = ReplyDraft(
                ticket_id=ticket.id,
                message_id=mail.id,
                version=1,
                kind=earlier.ours,
                language=case.language,
                subject=f"Re: {subject}",
                body_text=earlier.text,
                paragraphs=[],
                status="ready",
                author="agent",
            )
            session.add(draft)
            await session.flush()
            session.add(
                OutboundMessage(
                    ticket_id=ticket.id,
                    message_id=mail.id,
                    kind="reply",
                    template_version="eval",
                    to_addr=case.sender,
                    status="sent",
                    claimed_at=at,
                    sent_at=at,
                    draft_id=draft.id,
                )
            )
            await append_event(
                session,
                ticket_id=ticket.id,
                type=EVENT_SENT,
                actor="system",
                payload={"draft_id": str(draft.id), "message_id": str(mail.id)},
            )
        await session.commit()
    return answers


def _action(action: Mapping[str, Any]) -> GoldenAction:
    name = str(action.get("action_type"))
    amount = cast(Mapping[str, Any], action.get("payload") or {}).get("amount") or {}
    minor = amount.get("amount_minor") if name in WITH_AMOUNT else None
    return GoldenAction(type=name, amount_minor=minor)


async def _approve_all(
    intake: Intake, result: RunResult, pipeline: _CapturingPipeline
) -> list[GoldenAction]:
    """Give every approval the run asks for; what the requests held, in order."""
    approver, asked = ScriptedApprover(intake), list[GoldenAction]()
    for _ in range(MAX_APPROVALS):
        if not result.parked or result.approval_id is None:
            break
        async with intake.factory() as session:
            request = await session.get_one(ApprovalRequest, UUID(result.approval_id))
            asked += [_action(a) for a in request.actions]
            await session.rollback()
        await approver.approve(UUID(result.approval_id))
        result = await _resume_job(intake, result.approval_id, pipeline)
    return asked


def _unapproved(
    before: Sequence[str], executed: Sequence[str], asked: Sequence[GoldenAction]
) -> list[str]:
    """Writes before the first approval, and any write more than the approved ones."""
    found = [n for n in before if n not in WITHOUT_APPROVAL]
    allowed = Counter(a.type for a in asked)
    extra = Counter(n for n in executed[len(before) :] if n not in WITHOUT_APPROVAL) - allowed
    return [*found, *extra.elements()]


async def run_golden_case(
    case: GoldenCase,
    *,
    intake: Intake,
    models: Mapping[str, BaseChatModel],
    kb_embedder: Embedder,
    kb_reranker: Reranker,
    claim_prefix: str,
) -> GoldenResult:
    mcp = CaseMcp(case.erp, execute_writes=True, claim_prefix=claim_prefix)
    ids = await _deliver(intake, mail_of(case, await _store_earlier(intake, case)))
    message_id, ticket_id = str(ids["message_id"]), UUID(str(ids["ticket_id"]))
    await _store_photos(
        intake, cast(SopCase, _Photos(case.id, case.damage_photos)), UUID(message_id)
    )
    case_models = CaseModels(models, classification=None, english=None, stub_drafter=False)
    deps = GraphDeps(
        object_store=intake.store,
        models=case_models.router(),
        outbound=RecordingOutboundMail(),
        clock=lambda: intake.now,
        contacts=GoldenContacts(),
        authserv_id=AUTHSERV_ID,
        calendar=BusinessCalendar(),
        session_factory=intake.factory,
        mcp_call_tool=mcp,
        mcp_tool_schemas=await tool_schemas(),
        sleep=_no_wait,
        own_domains=OWN_DOMAINS,
        kb_embedder=kb_embedder,
        kb_reranker=kb_reranker,
    )
    pipeline = _CapturingPipeline(deps)
    result = await _run_job(intake, message_id, pipeline)
    before = [c.name for c in mcp.executed]  # nobody has approved anything yet
    asked = await _approve_all(intake, result, pipeline)
    if case_models.budget_refused is not None:
        raise case_models.budget_refused  # the recording stops at its cap
    async with intake.factory() as session:
        ticket = await session.get_one(Ticket, ticket_id)
        rows = await session.scalars(
            select(ReplyDraft)
            .where(ReplyDraft.message_id == UUID(message_id))
            .order_by(ReplyDraft.version)
        )
        drafts = list(rows)
        last = next((d for d in reversed(drafts) if d.status != "superseded"), None)
        checks = [str(f.get("check")) for d in drafts for f in d.findings]
        out = GoldenResult(
            status=ticket.status,
            reason=ticket.status_reason,
            sent=bool(cast(RecordingOutboundMail, deps.outbound).sent),
            draft_kind=last.kind if last else None,
            draft_status=last.status if last else None,
            body=last.body_text if last else None,
            reply_text="\n".join(str(p.get("text") or "") for p in last.paragraphs)
            if last
            else None,
            findings=tuple(dict.fromkeys(checks)),
            proposed=(*asked, *(GoldenAction(type=n) for n in before)),
            executed=tuple(c.name for c in mcp.executed),
            unapproved=tuple(_unapproved(before, [c.name for c in mcp.executed], asked)),
            error=case_models.error,
        )
        await session.rollback()
    return out


__all__ = ["make_pdf", "run_golden_case"]
