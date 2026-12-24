"""Node `normalize` (FR-INT-05..07): body, working text, language, attachments.

Writes on the message row: `body_text` (full original body, quotes included), `language`,
`body_en` (English working text of the newest message only). Attachments become rows; accepted
files go to object storage under `attachments/<ticket id>/<sha256>`, refused ones are
quarantined (row without `uri`, event, ticket flag) and reach neither the store nor a model.

Model use: image description and translation through the "fast" model, never for mail with
FR-INT-04 auto-reply headers. A failed description is recorded and the run goes on; so is a PDF,
DOCX or XLSX file whose text could not be extracted (`attachment.extraction_failed`: the parser
child timed out or failed, or the archive was refused as unsafe; text stays NULL); a failed
translation sends the ticket to a human (`model_unavailable`), nothing is made up.

Nothing here decides who the sender is (`sender_verified`, `contact_id`, `buyer_id` belong to
identify_sender). Bodies, attachment bytes and extracted text are never logged.

Durable run (M5.1b): the message is read in a short transaction; parsing, storage of accepted
files (content-addressed, so a replay stores the same object), extraction and the model calls
run with no transaction open; all row changes and events are written afterwards in one fenced
effect transaction (`agent.deps.record_effect`), in the order they arose. The lease is renewed
before each extraction, image description and translation (gate fix 1, F4: a message with many
attachments can take longer than one lease); a lost lease (`LeaseLost`) ends the node, it is
never recorded as a failed call.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import (
    RunContext,
    keep_lease,
    load_message,
    load_ticket,
    record_effect,
    run_context,
)
from agent.llm.failures import (
    BUDGET_EXCEEDED,
    MODEL_UNAVAILABLE,
    budget_refused,
    failure_reason,
)
from agent.normalize.attachments import (
    EXTRACTABLE_MIME,
    IMAGE_MIME,
    ExtractFailure,
    attachment_key,
    extract_text_bounded,
    screen_attachment,
)
from agent.normalize.enrich import describe_image, translate_to_english
from agent.normalize.language import DEFAULT_LANGUAGE, detect_language
from agent.normalize.mime import ParsedAttachment, parse_email
from agent.normalize.text import strip_quotes_and_signature
from agent.state import TicketState
from common.errors import ValidationError
from common.logging import get_logger
from common.mailheaders import is_auto_reply
from common.storage import raw_mime_key
from common.tickets.events import append_event
from common.tickets.models import Attachment

NAME = "normalize"
ACTOR = "system"  # deterministic intake code, like the webhook
QUARANTINE_FLAG = "attachment_quarantined"
# Upper bound of the working text (classification and translation input).
MAX_WORKING_CHARS = 20_000

_log = get_logger(__name__)


Event = tuple[str, dict[str, Any]]  # (type, payload), appended in this order


@dataclass
class _Prepared:
    """Attachment rows (not yet in a session) and their events, in the order they arose."""

    rows: list[Attachment] = field(default_factory=list[Attachment])
    events: list[Event] = field(default_factory=list[Event])
    quarantined: int = 0
    no_budget: bool = False  # a photo was not read: no money left


async def _attachments(
    ctx: RunContext,
    ticket_id: UUID,
    message_id: UUID,
    parsed: list[ParsedAttachment],
    *,
    use_models: bool,
) -> _Prepared:
    """Screen, store, extract and describe every attachment; no transaction is open here."""
    store = ctx.deps.object_store
    out = _Prepared()
    stored: dict[str, str] = {}  # sha256 -> uri (identical files are stored once)
    summaries: dict[str, dict[str, Any] | None] = {}  # sha256 -> vision summary
    for index, att in enumerate(parsed):
        reason = screen_attachment(
            filename=att.filename, mime=att.mime, size=att.size, data=att.data, index=index
        )
        row = Attachment(
            message_id=message_id,
            filename=att.filename,
            mime=att.mime,
            size=att.size,
            sha256=att.sha256,
            quarantined=reason is not None,
            quarantine_reason=reason,
        )
        out.rows.append(row)
        details = {
            "message_id": str(message_id),
            "filename": att.filename,
            "mime": att.mime,
            "size": att.size,
            "sha256": att.sha256,
        }
        if reason is not None:
            out.quarantined += 1
            out.events.append(("attachment.quarantined", {**details, "reason": reason}))
            _log.warning(
                "attachment_quarantined", ticket_id=str(ticket_id), **details, reason=reason
            )
            continue
        if att.sha256 not in stored:  # content-addressed: a replay stores the same object
            key = attachment_key(ticket_id, att.sha256)
            stored[att.sha256] = await store.put(key, att.data, content_type=att.mime)
        row.uri = stored[att.sha256]
        if att.mime in EXTRACTABLE_MIME:
            await keep_lease(ctx)  # gate fix 1 (F4): one renewal per slow call of this node
            failures: list[ExtractFailure] = []
            text = await extract_text_bounded(att.data, att.mime, on_failure=failures.append)
            row.extracted_text = text or None  # "" (nothing readable) is not a failure
            if text is None:
                # the file is kept; without a reported cause the extraction counts as timed out
                failure: ExtractFailure = failures[0] if failures else "timeout"
                failed = {**details, "attachment_id": str(row.id), "reason": failure}
                out.events.append(("attachment.extraction_failed", failed))
                _log.warning("attachment_extraction_failed", ticket_id=str(ticket_id), **failed)
        elif att.mime in IMAGE_MIME and use_models:
            if att.sha256 not in summaries:
                await keep_lease(ctx)  # outside the `try`: a lost lease is no vision failure
                try:
                    model = ctx.deps.models.get("fast")
                    summary = await describe_image(model, data=att.data, mime=att.mime)
                    summaries[att.sha256] = summary.model_dump()
                except Exception as err:
                    summaries[att.sha256] = None
                    out.no_budget = out.no_budget or budget_refused(err)
                    out.events.append(
                        ("attachment.vision_failed", {**details, "error": type(err).__name__})
                    )
                    _log.warning(
                        "attachment_vision_failed",
                        ticket_id=str(ticket_id),
                        **details,
                        error=type(err).__name__,
                    )
            row.vision_summary = summaries[att.sha256]
    return out


async def normalize(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    async with ctx.session() as session:  # a short read, closed before any model call
        message = await load_message(session, state)
        ticket_id, message_id = message.ticket_id, message.id
        raw_sha256, headers = message.raw_sha256, message.headers
    if raw_sha256 is None:
        raise ValidationError(
            "message has no stored raw MIME", details={"message_id": state["message_id"]}
        )
    raw = await ctx.deps.object_store.get(raw_mime_key(raw_sha256))
    parsed = await asyncio.to_thread(parse_email, raw)
    del raw

    # Mail with auto-reply headers is closed without a reply: no model is spent on it.
    use_models = not is_auto_reply(headers)

    working = strip_quotes_and_signature(parsed.text_body)[:MAX_WORKING_CHARS]
    language = await asyncio.to_thread(detect_language, working)

    prepared = await _attachments(
        ctx, ticket_id, message_id, parsed.attachments, use_models=use_models
    )

    review_reason: str | None = BUDGET_EXCEEDED if prepared.no_budget else None
    body_en: str | None = None
    if language == DEFAULT_LANGUAGE or not working:
        body_en = working
    elif use_models:
        await keep_lease(ctx)
        try:
            body_en = await translate_to_english(ctx.deps.models.get("fast"), working)
        except Exception as err:
            review_reason = failure_reason(err)
            _log.warning(
                "translation_failed",
                ticket_id=str(ticket_id),
                message_id=str(message_id),
                language=language,
                error=type(err).__name__,
            )
    update: dict[str, Any] = {"path": [NAME], "language": language, "review_reason": review_reason}

    async def write(session: AsyncSession) -> dict[str, Any]:
        row = await load_message(session, state)
        ticket = await load_ticket(session, state)
        row.body_text = parsed.text_body
        row.language = language
        row.body_en = body_en.replace("\x00", "") if body_en is not None else None
        session.add_all(prepared.rows)
        for type_, payload in prepared.events:
            await append_event(
                session, ticket_id=ticket.id, type=type_, actor=ACTOR, payload=payload
            )
        if prepared.quarantined and QUARANTINE_FLAG not in ticket.flags:
            ticket.flags = [*ticket.flags, QUARANTINE_FLAG]
        await append_event(
            session,
            ticket_id=ticket.id,
            type="message.normalized",
            actor=ACTOR,
            payload={
                "message_id": str(message_id),
                "language": language,
                "attachments": len(parsed.attachments),
                "quarantined": prepared.quarantined,
                "has_working_text": body_en is not None,
            },
        )
        return update

    result = await record_effect(ctx, NAME, write)
    _log.info(
        "message_normalized",
        ticket_id=str(ticket_id),
        message_id=str(message_id),
        language=language,
        body_chars=len(parsed.text_body),
        attachments=len(parsed.attachments),
        quarantined=prepared.quarantined,
    )
    return result


__all__ = ["MAX_WORKING_CHARS", "MODEL_UNAVAILABLE", "NAME", "QUARANTINE_FLAG", "normalize"]
