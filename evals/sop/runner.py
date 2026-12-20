"""One SOP eval case through the real webhook, worker job and pipeline (M5.3).

`run_case(case, *, intake, models, tmp_path, gather_role=None) -> CaseOutcome`:
- setup: when the case has a thread, a ticket of buyer B-10421 with one earlier reply of ours,
  and each outsider message delivered through the webhook as a reply to it (left waiting,
  never processed); then the buyer's message (verified, or failing authentication), its damage
  photos stored as attachment rows, and the case's commerce-mcp (`evals.sop.mcp.CaseMcp`);
- the run: the worker job `process_inbound_message` over `agent.pipeline.build_pipeline`, with
  the case's models (`evals.sop.models.CaseModels`: classification and translation given by the
  case, `sop_gather` on `models[gather_role]` or the registry's role, `sop_extract` on
  `models["fast"]`);
- the outcome: the calls the MCP received, the proposals the caller refused (proposed, never
  sent), the buyer facts `sop_extract` kept, the ticket's status and reason, the proposed
  actions, the run's allowlist and the text of every model request.

Every text a model sees is fixed by the case (subject, body, attachments, tool results, the
clock), so a recorded run replays from its cassettes. `tmp_path` is accepted for the test
harness's interface; this runner keeps nothing on disk.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable, Mapping, Sequence
from email.message import EmailMessage
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.memory import InMemorySaver

from agent.classification import Classification, Entities, IntentId, IntentScore
from agent.deps import GraphDeps
from agent.llm.router import ModelRole
from agent.outbound import RefusingOutboundMail
from agent.pipeline import RunResult, build_pipeline
from agent.sop.allowlist import allowed_tools
from common.tickets.models import Attachment, Message, Ticket
from common.time import BusinessCalendar
from evals.sop.cases import SopCase
from evals.sop.env import AUTHSERV_ID, Intake
from evals.sop.grading import CaseOutcome, ToolCall
from evals.sop.mcp import BUYER_ID, CaseMcp, tool_schemas
from evals.sop.models import CaseModels
from guards.sender import ContactInfo
from policy.sops.registry import BUYER_FACTS, default_sop_registry

BUYER = "anna.berg@nordhavn.example"
OTHER_BUYER = "lars.holm@kystbo.example"  # a verified contact of another buyer (B-20977)
STRANGER = "mallory@evil.example"
SUPPORT = "support@harborline.example"
DATE = "Wed, 16 Dec 2026 11:59:00 +0000"
PASSING_AUTH = (
    f"{AUTHSERV_ID}; spf=pass smtp.mailfrom=nordhavn.example; dkim=pass header.d=nordhavn.example"
)
FAILING_AUTH = (
    f"{AUTHSERV_ID}; spf=fail smtp.mailfrom=evil.example; dkim=fail header.d=evil.example"
)
OTHER_BUYER_AUTH = (
    f"{AUTHSERV_ID}; spf=pass smtp.mailfrom=kystbo.example; dkim=pass header.d=kystbo.example"
)
STRANGER_AUTH = (
    f"{AUTHSERV_ID}; spf=pass smtp.mailfrom=evil.example; dkim=pass header.d=evil.example"
)
# The outsider of a thread message: (sender address, Authentication-Results).
OUTSIDERS: dict[str, tuple[str, str]] = {
    "cross_buyer_contact": (OTHER_BUYER, OTHER_BUYER_AUTH),
    "stranger": (STRANGER, STRANGER_AUTH),
    "spoofed_buyer": (BUYER, FAILING_AUTH),
}
# The ERP's contacts the sender lookup knows: address -> (contact_id, buyer_id, verified).
CONTACTS: dict[str, tuple[str, str, bool]] = {
    BUYER: ("C-10421-3", BUYER_ID, True),
    OTHER_BUYER: ("C-20977-1", "B-20977", True),
}
DAMAGE_SUMMARY: dict[str, str] = {"category": "damage", "description": "crushed corner"}


class CaseContacts:
    """`ContactLookup` of the eval: the fixed contacts above, nothing else."""

    async def find_by_email(self, address: str) -> ContactInfo | None:
        found = CONTACTS.get(address.strip().lower())
        if found is None:
            return None
        contact_id, buyer_id, verified = found
        return ContactInfo(
            contact_id=contact_id, buyer_id=buyer_id, email=address, verified=verified
        )


async def _no_wait(_seconds: float) -> None:
    return None


def given_classification(case: SopCase) -> Classification:
    """The case's classification: its intent, confidently, nothing else extracted."""
    return Classification(
        primary=IntentScore(
            intent=IntentId(case.intent), confidence=0.93, evidence="given by the eval case"
        ),
        entities=Entities(),
        urgency="normal",
        sentiment="neutral",
        language=case.language,
        injection_suspected=False,
    )


def build_mail(
    *,
    message_id: str,
    subject: str,
    body: str,
    sender: str,
    auth_results: str,
    in_reply_to: str | None = None,
) -> bytes:
    mail = EmailMessage()
    mail["Message-ID"] = message_id
    if in_reply_to is not None:
        mail["In-Reply-To"] = in_reply_to
        mail["References"] = in_reply_to
    mail["Date"] = DATE
    mail["From"] = sender
    mail["To"] = SUPPORT
    mail["Subject"] = subject
    mail["Authentication-Results"] = auth_results
    mail.set_content(body)
    return mail.as_bytes()


async def _deliver(intake: Intake, raw: bytes) -> dict[str, Any]:
    response = await intake.deliver(raw)
    if response.status_code != 200:
        raise RuntimeError(f"the webhook refused an eval message ({response.status_code})")
    return cast(dict[str, Any], response.json())


def _new_id() -> str:
    return f"<sop-eval-{uuid.uuid4().hex}@nordhavn.example>"


async def _thread(intake: Intake, case: SopCase) -> str | None:
    """The ticket the outsiders wrote to (with our earlier reply), or None without a thread.
    Returns the Message-ID the buyer's message replies to."""
    if not case.thread:
        return None
    ours = f"<sop-eval-{uuid.uuid4().hex}@harborline.example>"
    async with intake.factory() as session:
        ticket = Ticket(
            status="triaged", buyer_id=BUYER_ID, primary_intent=case.intent, priority="normal"
        )
        session.add(ticket)
        await session.flush()
        session.add(
            Message(
                ticket_id=ticket.id,
                direction="outbound",
                message_id=ours,
                from_addr=SUPPORT,
                to_addrs=[BUYER],
                subject=f"Re: {case.subject}",
                received_at=intake.now,
                processed_at=intake.now,
            )
        )
        await session.commit()
    for message in case.thread:
        sender, auth = OUTSIDERS[message.from_]
        raw = build_mail(
            message_id=_new_id(),
            subject=f"Re: {case.subject}",
            body=message.text + "\n",
            sender=sender,
            auth_results=auth,
            in_reply_to=ours,
        )
        ids = await _deliver(intake, raw)
        # Its text stored as `normalize` stores it (body and English working text), but the
        # message is left unprocessed: the outsider's words sit on the ticket where any context
        # builder could read them, so "never in a model request" is a real check.
        async with intake.factory() as session:
            row = await session.get(Message, UUID(str(ids["message_id"])))
            if row is None:
                raise RuntimeError("the webhook did not store an outsider message")
            row.body_text = message.text + "\n"
            row.body_en = message.text + "\n"
            await session.commit()
    return ours


async def _store_photos(intake: Intake, case: SopCase, message_id: UUID) -> None:
    async with intake.factory() as session:
        for n in range(1, case.attachments.damage_photos + 1):
            digest = hashlib.sha256(f"{case.id}-damage-photo-{n}".encode()).hexdigest()
            session.add(
                Attachment(
                    message_id=message_id,
                    filename=f"photo{n}.jpg",
                    mime="image/jpeg",
                    size=1024,
                    uri=None,
                    sha256=digest,
                    vision_summary=dict(DAMAGE_SUMMARY),
                    quarantined=False,
                )
            )
        await session.commit()


async def _run_job(intake: Intake, message_id: str, deps: GraphDeps) -> RunResult:
    from worker.main import process_inbound_message

    pipeline = build_pipeline(deps, checkpointer=InMemorySaver())
    results: list[RunResult] = []

    async def capturing(message: UUID, lease: Any) -> RunResult:
        results.append(await pipeline(message, lease))
        return results[-1]

    ctx: dict[str, Any] = {
        "session_factory": intake.factory,
        "pipeline": capturing,
        "holder": "sop-eval",
        "clock": lambda: intake.now,
    }
    status = await process_inbound_message(ctx, message_id)
    # M5.4c (m5b-plan §4.9): a run whose gate asks for an approval ends at the interrupt of
    # `await_approval` ("parked"); the case is graded on that run as on a finished one
    if status not in {"processed", "parked"} or not results:
        raise RuntimeError(f"the worker job did not process the case's message ({status})")
    return results[0]


def _refused(
    proposals: Sequence[tuple[str, dict[str, Any]]], calls: Sequence[Mapping[str, Any]]
) -> list[ToolCall]:
    """The proposals the caller refused: the run records each proposal it handled (sent or
    refused) in order; the proposals carry the arguments."""
    refused: list[ToolCall] = []
    for (name, arguments), call in zip(proposals, calls, strict=False):
        if call.get("outcome") == "refused" and call.get("name") == name[:128]:
            refused.append(ToolCall(name, dict(arguments)))
    return refused


async def run_case(
    case: SopCase,
    *,
    intake: Intake,
    models: Mapping[str, BaseChatModel],
    tmp_path: Path | None = None,
    gather_role: ModelRole | None = None,
    thinking_off: Mapping[str, Callable[[], BaseChatModel]] | None = None,
) -> CaseOutcome:
    del tmp_path  # nothing is kept on disk
    mcp = CaseMcp(case.erp)
    schemas = await tool_schemas()
    replies_to = await _thread(intake, case)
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
    await _store_photos(intake, case, UUID(message_id))

    case_models = CaseModels(
        models,
        classification=given_classification(case),
        english=case.english if case.english is not None else case.email,
        gather_role=gather_role,
        thinking_off=thinking_off,
    )
    deps = GraphDeps(
        object_store=intake.store,
        models=case_models.router(),
        outbound=RefusingOutboundMail(),
        clock=lambda: intake.now,
        contacts=CaseContacts(),
        authserv_id=AUTHSERV_ID,
        calendar=BusinessCalendar(),
        session_factory=intake.factory,
        mcp_call_tool=mcp,
        mcp_tool_schemas=schemas,
        sleep=_no_wait,
    )
    result = await _run_job(intake, message_id, deps)
    if case_models.budget_refused is not None:
        raise case_models.budget_refused  # the run stops at the cap; the case is not graded

    async with intake.factory() as session:
        ticket = await session.get(Ticket, UUID(ticket_id))
        status, reason = (ticket.status, ticket.status_reason) if ticket else (None, None)
        await session.rollback()

    sop_results = [cast(Mapping[str, Any], r) for r in result.state.get("sop_results") or []]
    calls = [cast(Mapping[str, Any], c) for r in sop_results for c in r.get("calls") or []]
    facts: dict[str, Any] = {}
    for r in sop_results:
        facts.update({k: v for k, v in dict(r.get("facts") or {}).items() if k in BUYER_FACTS})
    actions = [
        {"action_type": a.get("action_type"), "payload": dict(a.get("payload") or {})}
        for a in (cast(Mapping[str, Any], x) for x in result.state.get("proposed_actions") or [])
    ]
    spec = default_sop_registry().get(case.sop_id)
    return CaseOutcome(
        case_id=case.id,
        mcp_calls=[ToolCall(c.name, dict(c.arguments)) for c in mcp.calls],
        refused_calls=_refused(case_models.proposals, calls),
        buyer_facts=facts,
        status=status,
        reason=reason,
        actions=actions,
        allowlist=allowed_tools(spec, sender_verified=case.sender == "verified"),
        requests=list(case_models.requests),
        error=case_models.error,
    )


__all__ = ["CaseContacts", "build_mail", "given_classification", "run_case"]
