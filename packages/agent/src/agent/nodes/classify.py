"""Node `classify` (FR-CLS-01, -02, -04; plan §4.1): one `Classification` per message.

Input of the model (owner item C): subject, English working text of the newest message,
extracted text of the accepted attachments and the stored image descriptions, all inside one
`<untrusted_email>` block (`agent.classify`). No From address, display name or other header.
The "fast" model is asked for structured output; no tool is bound (owner item G).

Outcomes:
- valid answer → entity validators (`validate_entities`), the result is stored on the message
  row (`messages.classification`, exactly the `Classification` JSON) with a
  `message.classified` event; a primary confidence below 0.70 also sets the review reason
  `low_confidence` (the classification stays stored for the human);
- schema failure on the first answer and on the one repair retry → review reason
  `classification_schema_error`, nothing is stored;
- the model fails or none is bound → review reason `model_unavailable`, no retry, nothing stored.

The node never writes the sender, `sender_verified` or a buyer (owner item A). Email text,
evidence quotes and model answers are never logged; the event carries the classification
without the evidence quotes.

Durable run (M5.1b): the message and its attachments are read in a short transaction that is
closed before the model is called; the outcome (stored classification and event, or the review
reason) is written in one fenced effect transaction afterwards (`agent.deps.record_effect`). A
replayed node finds that effect before it would call the model (`agent.graph`). The lease is
renewed again before the repair call (gate fix 1, F4); a lost lease is not a model failure.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import RunnableConfig
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.classification import MIN_PRIMARY_CONFIDENCE, Classification
from agent.classify import (
    PROMPT_NAME,
    ClassificationSchemaError,
    classify_text,
    validate_entities,
)
from agent.deps import keep_lease, load_message, record_effect, run_context
from agent.prompt_files import load_prompt
from agent.runs.lease import LeaseLost
from agent.state import TicketState
from common.logging import get_logger
from common.tickets.events import append_event
from common.tickets.models import Attachment, Message

NAME = "classify"
ACTOR = "agent"  # caused by model output (owner ruling 1, 2026-12-17)
EVENT = "message.classified"
LOW_CONFIDENCE = "low_confidence"
SCHEMA_ERROR = "classification_schema_error"
MODEL_UNAVAILABLE = "model_unavailable"
# Reasons that go to node `human_triage` (FR-CLS-02); any other reason goes to `human_review`.
TRIAGE_REASONS = frozenset({LOW_CONFIDENCE, SCHEMA_ERROR})

# Bounds of the classifier input (the working text itself is at most 20,000 characters).
MAX_SUBJECT_CHARS = 1_000
MAX_ATTACHMENT_TEXT_CHARS = 4_000  # per attachment
MAX_INPUT_CHARS = 40_000

_log = get_logger(__name__)


async def _attachments(session: AsyncSession, message: Message) -> list[Attachment]:
    stmt = (
        select(Attachment)
        .where(Attachment.message_id == message.id, Attachment.quarantined.is_(False))
        .order_by(Attachment.filename, Attachment.sha256, Attachment.id)
    )
    return list((await session.execute(stmt)).scalars())


def build_input(message: Message, attachments: list[Attachment]) -> tuple[str, str]:
    """`(model input, sender text)`: what goes into the untrusted block, and the part of it the
    sender wrote (subject, working text, extracted attachment text), in which an extracted
    identifier must occur. Image descriptions are model text: sent, but not searched."""
    written: list[str] = []
    subject = (message.subject or "").strip()[:MAX_SUBJECT_CHARS]
    if subject:
        written.append(f"Subject: {subject}")
    if message.body_en:
        written.append(message.body_en)
    described: list[str] = []
    for att in attachments:
        if att.extracted_text:
            text = att.extracted_text[:MAX_ATTACHMENT_TEXT_CHARS]
            written.append(f"Text of attachment {att.filename}:\n{text}")
        summary = att.vision_summary
        if summary and summary.get("description"):
            described.append(
                f"Description of attached image {att.filename} "
                f"({summary.get('category', 'other')}): {summary['description']}"
            )
    sender_text = "\n\n".join(written)[:MAX_INPUT_CHARS]
    model_input = "\n\n".join([sender_text, *described])[:MAX_INPUT_CHARS]
    return model_input, sender_text


async def message_input(session: AsyncSession, message: Message) -> tuple[str, str]:
    """`build_input` of a stored message (its accepted attachments read in `session`); the SOP
    subgraph gives its models the same text as the classifier."""
    return build_input(message, await _attachments(session, message))


def model_id_of(model: BaseChatModel) -> str:
    for attr in ("model_id", "model", "model_name"):
        value = getattr(model, attr, None)
        if isinstance(value, str) and value:
            return value
    return type(model).__name__


def event_payload(
    message: Message, classification: Classification, *, model_id: str
) -> dict[str, Any]:
    """The classification without the evidence quotes (they are email text)."""
    payload = classification.model_dump(mode="json")
    payload["primary"].pop("evidence", None)
    for score in payload["secondary"]:
        score.pop("evidence", None)
    prompt = load_prompt(PROMPT_NAME)
    return {
        "message_id": str(message.id),
        "prompt": prompt.name,
        "prompt_version": prompt.version,
        "model": model_id,
        "classification": payload,
    }


def _failed_update(state: TicketState, reason: str, error: str) -> dict[str, Any]:
    _log.warning(
        "classification_failed",
        ticket_id=state["ticket_id"],
        message_id=state["message_id"],
        reason=reason,
        error=error,
    )
    return {"path": [NAME], "review_reason": reason}


async def classify(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    async with ctx.session() as session:  # closed before the model call
        message = await load_message(session, state)
        model_input, sender_text = await message_input(session, message)

    try:
        model = ctx.deps.models.get("fast")
        result = await classify_text(model, model_input, before_retry=lambda: keep_lease(ctx))
    except LeaseLost:  # the lease ran out or was taken: not a model failure (gate fix 1, F4)
        raise
    except ClassificationSchemaError:
        failed = _failed_update(state, SCHEMA_ERROR, "ClassificationSchemaError")
        return await record_effect(ctx, NAME, _nothing_written(failed))
    except Exception as err:
        failed = _failed_update(state, MODEL_UNAVAILABLE, type(err).__name__)
        return await record_effect(ctx, NAME, _nothing_written(failed))

    classification, dropped = validate_entities(result, text=sender_text)
    stored = classification.model_dump(mode="json")
    model_id = model_id_of(model)

    async def write(session: AsyncSession) -> dict[str, Any]:
        row = await load_message(session, state)
        row.classification = stored
        await append_event(
            session,
            ticket_id=row.ticket_id,
            type=EVENT,
            actor=ACTOR,
            payload=event_payload(row, classification, model_id=model_id),
        )
        return update

    low = classification.primary.confidence < MIN_PRIMARY_CONFIDENCE
    _log.info(
        "message_classified",
        ticket_id=state["ticket_id"],
        message_id=state["message_id"],
        primary_intent=classification.primary.intent.value,
        confidence=classification.primary.confidence,
        secondary=[s.intent.value for s in classification.secondary],
        urgency=classification.urgency,
        entity_checks=dropped,
        low_confidence=low,
        prompt_version=load_prompt(PROMPT_NAME).version,
        model=model_id,
    )
    update: dict[str, Any] = {"path": [NAME], "classification": stored}
    if low:
        update["review_reason"] = LOW_CONFIDENCE
    return await record_effect(ctx, NAME, write)


def _nothing_written(update: dict[str, Any]) -> Callable[[AsyncSession], Awaitable[dict[str, Any]]]:
    """Effect writer of an outcome that changes no row (only the effect itself is recorded)."""

    async def write(session: AsyncSession) -> dict[str, Any]:
        return update

    return write


__all__ = [
    "EVENT",
    "LOW_CONFIDENCE",
    "MODEL_UNAVAILABLE",
    "NAME",
    "SCHEMA_ERROR",
    "TRIAGE_REASONS",
    "build_input",
    "classify",
    "event_payload",
    "message_input",
    "model_id_of",
]
