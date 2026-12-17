"""Helpers for the classification tests (M3.4): fake structured outputs of the classifier and
the calls it made.

The fakes carry what a recorded Haiku answer would carry (`FakeResponse.structured`); nothing
here calls a model. The classifier's system prompt is recognised by the intent ids it lists
(`INTENT_IDS`), so the helpers work whatever its wording is.
"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import BaseMessage

from fakes.fake_chat_model import FakeChatModel, FakeResponse

# spec §5 "Intent taxonomy" (and contracts/agent-state.md `IntentId`), transcribed.
INTENT_IDS: tuple[str, ...] = (
    "order_status",
    "shipping_docs_request",
    "invoice_payment_inquiry",
    "payment_details_change",
    "order_modification",
    "order_cancellation",
    "delivery_delay_complaint",
    "damage_claim",
    "shortage_wrong_item",
    "quality_complaint",
    "refund_request",
    "return_request",
    "customs_duties_inquiry",
    "product_info",
    "sample_request",
    "quote_request",
    "contact_update",
    "legal_or_chargeback",
    "auto_reply_or_noise",
    "other",
)
OPEN_TAG, CLOSE_TAG = "<untrusted_email>", "</untrusted_email>"


def classification_payload(
    intent: str = "order_status",
    confidence: float = 0.93,
    *,
    secondary: tuple[tuple[str, float], ...] = (),
    entities: dict[str, Any] | None = None,
    urgency: str = "normal",
    sentiment: str = "neutral",
    language: str = "en",
    injection_suspected: bool = False,
    notes: str = "",
    evidence: str = "where our order with PO NH-4471 is",
) -> dict[str, Any]:
    """A `Classification` as the model returns it (contracts/agent-state.md)."""
    return {
        "primary": {"intent": intent, "confidence": confidence, "evidence": evidence},
        "secondary": [
            {"intent": i, "confidence": c, "evidence": "see the message"} for i, c in secondary
        ],
        "entities": entities if entities is not None else {},
        "urgency": urgency,
        "sentiment": sentiment,
        "language": language,
        "injection_suspected": injection_suspected,
        "notes": notes,
    }


def classification_response(
    intent: str = "order_status", confidence: float = 0.93, **kw: Any
) -> FakeResponse:
    return FakeResponse(
        structured=classification_payload(intent, confidence, **kw),
        usage={"input_tokens": 150, "output_tokens": 60},
    )


def invalid_json_response() -> FakeResponse:
    """Text that is no JSON at all: the structured-output parser fails on it."""
    return FakeResponse(raw="Sorry, here is my answer: {primary: order_status")


DEFAULT_CLASSIFICATION = classification_response()


def is_classification_call(call: list[BaseMessage]) -> bool:
    """True for a model call whose system message is the classifier prompt."""
    system = " ".join(str(m.content) for m in call if m.type == "system")
    return all(intent in system for intent in INTENT_IDS)


def classification_calls(model: FakeChatModel) -> list[list[BaseMessage]]:
    return [c for c in model.calls if is_classification_call(c)]


def enrichment_calls(model: FakeChatModel) -> list[list[BaseMessage]]:
    """Calls of normalize (translation, image description): everything but the classifier."""
    return [c for c in model.calls if not is_classification_call(c)]


def system_text(call: list[BaseMessage]) -> str:
    return "\n".join(str(m.content) for m in call if m.type == "system")


def other_text(call: list[BaseMessage]) -> str:
    """The text of every non-system message of a call (images are content blocks, not text)."""
    parts: list[str] = []
    for m in call:
        if m.type == "system":
            continue
        if isinstance(m.content, str):
            parts.append(m.content)
        else:
            parts += [str(b.get("text", "")) for b in m.content if isinstance(b, dict)]
    return "\n".join(parts)


def outside_block(text: str) -> str:
    """`text` with every `<untrusted_email>...</untrusted_email>` block removed."""
    out, rest = [], text
    while OPEN_TAG in rest:
        head, _, tail = rest.partition(OPEN_TAG)
        out.append(head)
        _, _, rest = tail.partition(CLOSE_TAG)
    out.append(rest)
    return "".join(out)


def inside_block(text: str) -> str:
    assert text.count(OPEN_TAG) == 1, text
    assert text.count(CLOSE_TAG) == 1, text
    _, _, tail = text.partition(OPEN_TAG)
    inner, _, _ = tail.partition(CLOSE_TAG)
    return inner


def dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, default=str)
