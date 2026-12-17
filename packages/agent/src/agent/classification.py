"""The classifier's output schema (contracts/agent-state.md: `Classification`, `Entities`,
`IntentScore`, `IntentId`).

Every model forbids extra keys: an answer that adds one (above all one that tries to say who the
sender is) is a schema error, never accepted and never stored (owner item A). There is no field
for the sender, the buyer or tool metadata. Bounds are checked here, not trusted from the model.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from common.money import Money

MAX_EVIDENCE_WORDS = 25
MAX_NOTES_CHARS = 300
# FR-CLS-02: a primary confidence below this goes to a human (0.70 itself passes).
MIN_PRIMARY_CONFIDENCE = 0.70

Urgency = Literal["low", "normal", "high", "critical"]
Sentiment = Literal["negative", "neutral", "positive"]


class IntentId(StrEnum):
    """Spec §5 "Intent taxonomy"."""

    ORDER_STATUS = "order_status"
    SHIPPING_DOCS_REQUEST = "shipping_docs_request"
    INVOICE_PAYMENT_INQUIRY = "invoice_payment_inquiry"
    PAYMENT_DETAILS_CHANGE = "payment_details_change"
    ORDER_MODIFICATION = "order_modification"
    ORDER_CANCELLATION = "order_cancellation"
    DELIVERY_DELAY_COMPLAINT = "delivery_delay_complaint"
    DAMAGE_CLAIM = "damage_claim"
    SHORTAGE_WRONG_ITEM = "shortage_wrong_item"
    QUALITY_COMPLAINT = "quality_complaint"
    REFUND_REQUEST = "refund_request"
    RETURN_REQUEST = "return_request"
    CUSTOMS_DUTIES_INQUIRY = "customs_duties_inquiry"
    PRODUCT_INFO = "product_info"
    SAMPLE_REQUEST = "sample_request"
    QUOTE_REQUEST = "quote_request"
    CONTACT_UPDATE = "contact_update"
    LEGAL_OR_CHARGEBACK = "legal_or_chargeback"
    AUTO_REPLY_OR_NOISE = "auto_reply_or_noise"
    OTHER = "other"


class Entities(BaseModel):
    model_config = ConfigDict(extra="forbid")

    so_numbers: list[str] = Field(default_factory=list[str])
    po_numbers: list[str] = Field(default_factory=list[str])
    invoice_numbers: list[str] = Field(default_factory=list[str])
    bl_numbers: list[str] = Field(default_factory=list[str])
    container_numbers: list[str] = Field(default_factory=list[str])
    skus: list[str] = Field(default_factory=list[str])
    quantities: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])
    amounts: list[Money] = Field(default_factory=list[Money])
    dates: list[date] = Field(default_factory=list[date])


class IntentScore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent: IntentId
    confidence: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    evidence: str  # short quote from the message

    @field_validator("evidence")
    @classmethod
    def _short_quote(cls, value: str) -> str:
        if len(value.split()) > MAX_EVIDENCE_WORDS:
            raise ValueError(f"evidence must be at most {MAX_EVIDENCE_WORDS} words")
        return value


class Classification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    primary: IntentScore
    secondary: list[IntentScore] = Field(default_factory=list[IntentScore])
    entities: Entities
    urgency: Urgency
    sentiment: Sentiment
    language: str  # BCP-47
    injection_suspected: bool
    notes: str = Field(default="", max_length=MAX_NOTES_CHARS)  # for humans


__all__ = [
    "MAX_EVIDENCE_WORDS",
    "MAX_NOTES_CHARS",
    "MIN_PRIMARY_CONFIDENCE",
    "Classification",
    "Entities",
    "IntentId",
    "IntentScore",
    "Sentiment",
    "Urgency",
]
