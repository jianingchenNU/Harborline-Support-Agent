"""Gateway return/input models (contracts/mcp-tools.md projections). Ids are opaque strings;
money is `Money` (int minor units); datetimes are UTC-aware."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt

from common.money import Money
from erp_gateway.status import Milestone, OrderStatus

ClaimType = Literal["damage", "shortage", "wrong_item", "quality", "overpayment"]
ClaimStatus = Literal["draft", "submitted", "approved", "rejected", "resolved"]
DocType = Literal["PI", "CI", "PL", "BL_COPY", "COO", "TEST_REPORT"]
PaymentState = Literal["not_paid", "in_payment", "paid", "partial", "reversed"]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Contact(_Model):
    contact_id: str
    buyer_id: str
    name: str
    email: str
    phone: str | None = None
    role: str | None = None
    verified: bool


class BuyerProfile(_Model):
    buyer_id: str
    company: str
    country: str
    currency: str
    payment_terms: str  # the buyer's default terms (orders may differ)
    lc_capable: bool  # may pay by L/C at sight
    default_incoterm: str | None
    account_flags: list[str]


class OrderLineView(_Model):
    line_id: str
    sku: str
    description: str
    qty: StrictInt
    unit_price: Money
    subtotal: Money


class OrderSummary(_Model):
    so_no: str
    po_no: str | None
    status: OrderStatus
    total: Money
    created_at: AwareDatetime


class OrderDetail(_Model):
    so_no: str
    po_no: str | None
    buyer_id: str
    status: OrderStatus
    incoterm: str | None
    payment_terms: str | None
    currency: str
    lines: list[OrderLineView]
    total: Money
    paid: Money
    refunded: Money
    created_at: AwareDatetime
    bl_no: str | None
    pol: str | None
    pod: str | None
    version: str = Field(min_length=1)
    # The DCSA events of `bl_no` the status was derived from (empty without a B/L), so a caller
    # never asks logistics a second time for the milestones (M5.2a verification).
    milestones: list[Milestone]
    # M6.2a (destination screening in `sop_decide`): the ship-to address's ISO country code and
    # the consignee (the ship-to partner's company name); None when the ERP has none.
    ship_to_country: str | None = None
    consignee: str | None = None


InvoicePurpose = Literal["sale", "cancellation_fee"]


class InvoiceView(_Model):
    invoice_id: str
    number: str
    kind: Literal["invoice", "credit_note"]
    amount: Money
    residual: Money
    paid: Money
    invoice_date: date | None
    due_date: date | None
    payment_state: PaymentState
    # "cancellation_fee": the customer invoice cancel_order booked for the fee (Odoo:
    # x_hl_fee_for_order_id set); every other invoice or credit note is "sale" (M2 gate R2).
    purpose: InvoicePurpose = "sale"


class DocumentView(_Model):
    doc_id: str
    doc_type: DocType
    number: str
    issued_at: AwareDatetime | None
    sent_at: AwareDatetime | None = None
    sent_to: str | None = None


class ProductView(_Model):
    sku: str
    description: str
    hs_code: str | None
    moq: StrictInt
    carton_qty: StrictInt
    certifications: list[str]
    list_price: Money


class ProductSummary(_Model):
    sku: str
    description: str


class ClaimLineInput(_Model):
    sku: str
    qty_affected: StrictInt = Field(gt=0)
    amount: Money | None = None


class ClaimView(_Model):
    claim_id: str
    so_no: str
    claim_type: ClaimType
    status: ClaimStatus
    amount: Money
    opened_at: AwareDatetime
    lines: list[ClaimLineInput]
    # Σ credit notes and refunds booked against this claim (`claim_id`; M2 gate G1). The ERP
    # refuses a booking that would take it above the claim's value (Σ line qty x unit price).
    credited: Money


class RefundView(_Model):
    refund_id: str
    kind: Literal["credit_note", "refund"]
    amount: Money
    status: str
    created_at: AwareDatetime
    reason: str | None = None


class CreditNoteResult(_Model):
    credit_note_id: str
    number: str
    amount: Money
    invoice_number: str
    order_version: str


class LineChange(_Model):
    sku: str
    new_qty: StrictInt = Field(ge=0)


class RmaLineInput(_Model):
    sku: str
    qty: StrictInt = Field(gt=0)


class RmaView(_Model):
    rma_id: str
    so_no: str
    lines: list[RmaLineInput]
    state: str
    order_version: str


class IdempotencyRecord(_Model):
    """A row of the ERP idempotency ledger (Odoo `harborline.idempotency.log`). `operation` is
    the gateway method name; `result` is the JSON summary the write returned."""

    key: str
    operation: str
    res_model: str
    res_ids: list[str]
    payload_hash: str
    result: dict[str, Any]
    created_at: AwareDatetime


class FxQuote(_Model):
    from_currency: str
    to_currency: str
    rate: Decimal
    as_of: date


__all__ = [
    "BuyerProfile",
    "ClaimLineInput",
    "ClaimStatus",
    "ClaimType",
    "ClaimView",
    "Contact",
    "CreditNoteResult",
    "DocType",
    "DocumentView",
    "FxQuote",
    "IdempotencyRecord",
    "InvoiceView",
    "LineChange",
    "OrderDetail",
    "OrderLineView",
    "OrderSummary",
    "PaymentState",
    "ProductSummary",
    "ProductView",
    "RefundView",
    "RmaLineInput",
    "RmaView",
]
