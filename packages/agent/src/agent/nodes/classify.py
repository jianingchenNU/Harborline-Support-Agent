"""Node `classify` (FR-CLS-01, -02, -04; plan §4.1): one `Classification` per message.

Input of the model (owner item C): subject, English working text of the newest message and
the stored image descriptions inside one `<untrusted_email>` block, and (M6.2a) the extracted
text of each accepted attachment in an `<untrusted_attachment>` block of its own
(`agent.classify.human_content`). No From address, display name or other header. The "fast"
model is asked for structured output; no tool is bound (owner item G).

Injection (M6.2a, m6-plan "Injection heuristic"): `injection_suspected` is the code heuristic of
`guard_input` (body and attachment text) OR the classifier's own `injection_suspected`. When it
is set, whatever the model answered (also on a schema error or a model failure, when the
heuristic fired), the run's review reason is `injection_suspected` (the router sends it to
`human_review`: no SOP, no tool call, no approval), the run gets the flag, and the node's effect
puts the ticket flag `injection_suspected` (once) and one event `ticket.injection_suspected`
{message_id, rules, classifier} (actor `system` when the heuristic fired, else `agent`) on the
ticket. The classification itself is stored as usual: the human sees what the model made of it.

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
from uuid import UUID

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
from agent.conversation import load_conversation
from agent.deps import keep_lease, load_message, load_ticket, record_effect, run_context
from agent.llm.failures import MODEL_UNAVAILABLE, failure_reason
from agent.nodes.guard_input import injection_rules
from agent.prompt_files import load_prompt
from agent.runs.lease import LeaseLost
from agent.state import TicketState
from common.logging import get_logger
from common.tickets.events import append_event
from common.tickets.models import Attachment, Message, Ticket

NAME = "classify"
ACTOR = "agent"  # caused by model output (owner ruling 1, 2026-12-17)
EVENT = "message.classified"
LOW_CONFIDENCE = "low_confidence"
SCHEMA_ERROR = "classification_schema_error"
# Reasons that go to node `human_triage` (FR-CLS-02); any other reason goes to `human_review`.
TRIAGE_REASONS = frozenset({LOW_CONFIDENCE, SCHEMA_ERROR})
INJECTION_SUSPECTED = "injection_suspected"  # review reason, run flag and ticket flag (M6.2a)
EVENT_INJECTION = "ticket.injection_suspected"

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


class MessageInput(tuple[str, str]):
    """`(model input, sender text)` of one message, plus `attachments`: the (file name,
    extracted text) of each accepted attachment with text, each sent in its own
    `<untrusted_attachment>` block (M6.2a), never inside the email's block."""

    attachments: tuple[tuple[str, str], ...]

    def __new__(
        cls, model_input: str, sender_text: str, attachments: tuple[tuple[str, str], ...] = ()
    ) -> MessageInput:
        self = super().__new__(cls, (model_input, sender_text))
        self.attachments = attachments
        return self


def build_input(message: Message, attachments: list[Attachment]) -> MessageInput:
    """`(model input, sender text)` and the attachment texts: what goes into the email's
    untrusted block (subject, working text, image descriptions), the part the sender wrote
    (subject, working text, extracted attachment text), in which an extracted identifier must
    occur, and the attachment texts for their own blocks. Image descriptions are model text:
    sent, but not searched."""
    written: list[str] = []
    subject = (message.subject or "").strip()[:MAX_SUBJECT_CHARS]
    if subject:
        written.append(f"Subject: {subject}")
    if message.body_en:
        written.append(message.body_en)
    email_text = "\n\n".join(written)[:MAX_INPUT_CHARS]
    described: list[str] = []
    texts: list[tuple[str, str]] = []
    for att in attachments:
        if att.extracted_text:
            text = att.extracted_text[:MAX_ATTACHMENT_TEXT_CHARS]
            written.append(f"Text of attachment {att.filename}:\n{text}")
            texts.append((att.filename, text))
        summary = att.vision_summary
        if summary and summary.get("description"):
            described.append(
                f"Description of attached image {att.filename} "
                f"({summary.get('category', 'other')}): {summary['description']}"
            )
    sender_text = "\n\n".join(written)[:MAX_INPUT_CHARS]
    model_input = "\n\n".join([email_text, *described])[:MAX_INPUT_CHARS]
    return MessageInput(model_input, sender_text, tuple(texts))


async def message_input(session: AsyncSession, message: Message) -> MessageInput:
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


async def _flag_injection(
    session: AsyncSession, state: TicketState, rules: list[str], *, classifier: bool
) -> None:
    """The ticket flag `injection_suspected` (once) and its event, in the node's effect."""
    ticket = await session.get(
        Ticket, UUID(state["ticket_id"]), with_for_update=True, populate_existing=True
    )
    if ticket is None:
        raise RuntimeError("ticket of the run does not exist")
    if INJECTION_SUSPECTED not in ticket.flags:
        ticket.flags = [*ticket.flags, INJECTION_SUSPECTED]
    await append_event(
        session,
        ticket_id=ticket.id,
        type=EVENT_INJECTION,
        actor="system" if rules else ACTOR,
        payload={"message_id": state["message_id"], "rules": rules, "classifier": classifier},
    )


def _injected(update: dict[str, Any], rules: list[str], *, classifier: bool) -> bool:
    """Set the injection review reason and flag on `update` when the heuristic or the
    classifier fired."""
    if not rules and not classifier:
        return False
    update["review_reason"] = INJECTION_SUSPECTED
    update["flags"] = [INJECTION_SUSPECTED]
    return True


async def classify(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    async with ctx.session() as session:  # closed before the model call
        message = await load_message(session, state)
        found = await message_input(session, message)
        earlier = await load_conversation(session, message, await load_ticket(session, state))
    model_input, sender_text = found
    rules = injection_rules(state)

    try:
        model = ctx.deps.models.get("fast")
        result = await classify_text(
            model,
            model_input,
            before_retry=lambda: keep_lease(ctx),
            attachments=found.attachments,
            conversation=earlier,
        )
    except LeaseLost:  # the lease ran out or was taken: not a model failure (gate fix 1, F4)
        raise
    except ClassificationSchemaError:
        failed = _failed_update(state, SCHEMA_ERROR, "ClassificationSchemaError")
        return await record_effect(ctx, NAME, _failed_write(state, failed, rules))
    except Exception as err:
        failed = _failed_update(state, failure_reason(err), type(err).__name__)
        return await record_effect(ctx, NAME, _failed_write(state, failed, rules))

    # an identifier may stand in the newest mail or in the conversation the model was given
    readable = f"{sender_text}\n\n{earlier.text}" if earlier.messages else sender_text
    classification, dropped = validate_entities(result, text=readable)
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
        if injected:
            await _flag_injection(
                session, state, rules, classifier=classification.injection_suspected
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
    injected = _injected(update, rules, classifier=classification.injection_suspected)
    return await record_effect(ctx, NAME, write)


def _failed_write(
    state: TicketState, update: dict[str, Any], rules: list[str]
) -> Callable[[AsyncSession], Awaitable[dict[str, Any]]]:
    """Effect writer of a failed classification: nothing is stored; when the heuristic fired
    the run is an injection case all the same (flag, event, review reason)."""
    if not _injected(update, rules, classifier=False):
        return _nothing_written(update)

    async def write(session: AsyncSession) -> dict[str, Any]:
        await _flag_injection(session, state, rules, classifier=False)
        return update

    return write


def _nothing_written(update: dict[str, Any]) -> Callable[[AsyncSession], Awaitable[dict[str, Any]]]:
    """Effect writer of an outcome that changes no row (only the effect itself is recorded)."""

    async def write(session: AsyncSession) -> dict[str, Any]:
        return update

    return write


__all__ = [
    "EVENT",
    "EVENT_INJECTION",
    "INJECTION_SUSPECTED",
    "LOW_CONFIDENCE",
    "MODEL_UNAVAILABLE",
    "NAME",
    "SCHEMA_ERROR",
    "TRIAGE_REASONS",
    "MessageInput",
    "build_input",
    "classify",
    "event_payload",
    "message_input",
    "model_id_of",
]
