"""Classification of one message (FR-CLS-01, -02, -04): the model call and the deterministic
checks after it.

Constitution IV / owner item C: everything the sender wrote (subject, newest-message text) and
the image descriptions made from the sender's files travel only inside ONE `<untrusted_email>`
block of the human message; M6.2a: the extracted text of each attachment travels in a block of
its own after it (`agent.untrusted.wrap_attachment`), never inside the email's block. The
system message is the prompt file. No header other than the subject reaches the model: no
From address, no display name. The repair message adds field paths and fixed validator
messages outside the block, never a value the model sent (a value can be a quote of the
email). No tool is bound to the model.

Failures propagate (`ClassificationSchemaError` after one repair retry, anything else as it was
raised): the caller decides, nothing is made up here (constitution VIII).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from pydantic import ValidationError

from agent.classification import MAX_NOTES_CHARS, Classification, Entities
from agent.conversation import NO_CONVERSATION, Conversation, with_addendum, with_conversation
from agent.prompt_files import load_prompt
from agent.untrusted import wrap_attachment, wrap_untrusted
from common.identifiers import is_sales_order_ref, is_valid_iso6346

PROMPT_NAME = "classify"
MAX_ATTEMPTS = 2  # the first answer and one repair retry

NOTE_INVALID_ORDER = "invalid order number"
NOTE_INVALID_CONTAINER = "invalid container check digit"  # wording of features/02
NOTE_NOT_FOUND = "entity not found in message"
NOTE_SEPARATOR = "; "

# The identifier lists that must occur in the message text (order = order of the notes).
ID_FIELDS: tuple[str, ...] = (
    "so_numbers",
    "po_numbers",
    "invoice_numbers",
    "bl_numbers",
    "container_numbers",
    "skus",
)
_KNOWN_LOC_NAMES = frozenset(
    {
        *Classification.model_fields,
        *Entities.model_fields,
        "intent",
        "confidence",
        "evidence",
        "amount_minor",
        "currency",
    }
)
_NOT_PARSEABLE = "the answer could not be read as the structured output"


class ClassificationSchemaError(Exception):
    """The model answered outside the schema on every attempt."""


# --- entity validators ---------------------------------------------------------------------


def _squash(text: str) -> str:
    """Case and whitespace do not matter when looking for an identifier in the text."""
    return "".join(text.split()).casefold()


def _drop_reason(field: str, value: str, haystack: str) -> str | None:
    if field == "so_numbers" and not is_sales_order_ref(value):
        return NOTE_INVALID_ORDER
    if field == "container_numbers" and not is_valid_iso6346(value):
        return NOTE_INVALID_CONTAINER
    needle = _squash(value)
    if not needle or needle not in haystack:
        return NOTE_NOT_FOUND
    return None


def _with_notes(own: str, notes: Sequence[str]) -> str:
    """The model's note followed by whole validator notes while they fit into the limit."""
    out = own
    for note in notes:
        candidate = f"{out}{NOTE_SEPARATOR}{note}" if out else note
        if len(candidate) > MAX_NOTES_CHARS:
            break
        out = candidate
    return out


def validate_entities(
    classification: Classification, *, text: str
) -> tuple[Classification, list[str]]:
    """Drop identifiers that fail their format check or do not occur in `text` (substring, case
    and whitespace ignored). Returns a new `Classification` and the drop reasons (each once, in
    order). Never adds an entity; the input is not modified.

    The reasons are appended to `notes`; when they would pass 300 characters the notes are cut
    on a note boundary (the returned list stays complete, the model's own note is never cut).
    """
    haystack = _squash(text)
    kept: dict[str, list[str]] = {}
    notes: list[str] = []
    for field in ID_FIELDS:
        values: list[str] = getattr(classification.entities, field)
        kept[field] = []
        for value in values:
            reason = _drop_reason(field, value, haystack)
            if reason is None:
                kept[field].append(value)
            elif reason not in notes:
                notes.append(reason)
    if not notes:
        return classification, []
    entities = classification.entities.model_copy(update=kept, deep=True)
    cleaned = classification.model_copy(
        update={"entities": entities, "notes": _with_notes(classification.notes, notes)}
    )
    return cleaned, notes


# --- the model call ------------------------------------------------------------------------


def _find_validation_error(exc: BaseException) -> ValidationError | None:
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        if isinstance(cur, ValidationError):
            return cur
        seen.add(id(cur))
        cur = cur.__cause__ or cur.__context__
    return None


def describe_schema_error(exc: BaseException) -> str:
    """What was wrong with an answer, for the repair message: field paths (schema names and list
    indexes only) and the validators' fixed messages. Never a value the model sent."""
    error = _find_validation_error(exc)
    if error is None:
        return _NOT_PARSEABLE
    lines: list[str] = []
    for item in error.errors(include_url=False, include_context=False, include_input=False):
        parts = [
            str(p) if isinstance(p, int) or p in _KNOWN_LOC_NAMES else "<unknown key>"
            for p in item["loc"]
        ]
        lines.append(f"- {'.'.join(parts) or '<answer>'}: {item['msg']}")
    return "\n".join(lines) or _NOT_PARSEABLE


def human_content(email_text: str, attachments: Sequence[tuple[str, str]] = ()) -> str:
    """The email text in one `<untrusted_email>` block, then one `<untrusted_attachment>` block
    per (file name, extracted text); exactly the email block when there is no attachment text."""
    blocks = [wrap_untrusted(email_text), *(wrap_attachment(n, t) for n, t in attachments)]
    return "\n\n".join(blocks)


def build_messages(
    email_text: str,
    *,
    previous_error: str | None = None,
    attachments: Sequence[tuple[str, str]] = (),
    conversation: Conversation = NO_CONVERSATION,
) -> list[BaseMessage]:
    """System = the prompt file; human = the email text in one untrusted block (and each
    attachment text in its own), followed on a repair retry by what the schema refused. With a
    `conversation` (M10) its messages come first and the system message gets the addendum."""
    human = with_conversation(human_content(email_text, attachments), conversation)
    if previous_error is not None:
        human += (
            "\n\nYour previous answer was rejected by the schema. Answer again with the "
            f"structured output only, correcting this:\n{previous_error}"
        )
    system = with_addendum(load_prompt(PROMPT_NAME).text, conversation)
    return [SystemMessage(content=system), HumanMessage(content=human)]


async def classify_text(
    model: BaseChatModel,
    email_text: str,
    *,
    before_retry: Callable[[], Awaitable[None]] | None = None,
    attachments: Sequence[tuple[str, str]] = (),
    conversation: Conversation = NO_CONVERSATION,
) -> Classification:
    """At most two model calls. A schema failure is repaired once and then raised as
    `ClassificationSchemaError`; a model that fails is not retried and its error propagates.
    `before_retry` is awaited before the repair call (the graph node renews its lease there,
    gate fix 1 F4); its errors propagate."""
    structured = model.with_structured_output(Classification)
    previous_error: str | None = None
    for attempt in range(MAX_ATTEMPTS):
        if attempt and before_retry is not None:
            await before_retry()
        messages = build_messages(
            email_text,
            previous_error=previous_error,
            attachments=attachments,
            conversation=conversation,
        )
        try:
            result: Any = await structured.ainvoke(messages)
            return Classification.model_validate(result)
        except (OutputParserException, ValidationError) as exc:
            previous_error = describe_schema_error(exc)
    raise ClassificationSchemaError(previous_error or _NOT_PARSEABLE)


__all__ = [
    "ID_FIELDS",
    "MAX_ATTEMPTS",
    "NOTE_INVALID_CONTAINER",
    "NOTE_INVALID_ORDER",
    "NOTE_NOT_FOUND",
    "PROMPT_NAME",
    "ClassificationSchemaError",
    "build_messages",
    "classify_text",
    "describe_schema_error",
    "human_content",
    "validate_entities",
]
