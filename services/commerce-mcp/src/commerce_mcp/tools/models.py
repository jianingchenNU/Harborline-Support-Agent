"""Output projections of the read tools (contracts/mcp-tools.md "Read tools").

Exact projections (constitution IX, least data): each model lists precisely the keys the
contract names and forbids extras. Lists are wrapped in an object (`{"orders": [...]}`)
because MCP structured output is an object schema. Money is `{amount_minor, currency}`;
datetimes are UTC ISO-8601; FX rates are exact decimal strings, never floats.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from common.money import Money
from erp_gateway.models import ClaimStatus, ClaimType, DocType, PaymentState
from erp_gateway.status import OrderStatus


class _Out(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", validate_by_name=True)


class ContactOut(_Out):
    contact_id: str
    buyer_id: str
    name: str
    email: str  # the address stored in the ERP, lower-cased; never the query
    role: str | None
    verified: bool


class BuyerProfileOut(_Out):
    buyer_id: str
    company: str
    country: str
    currency: str
    payment_terms: str
    lc_capable: bool
    default_incoterm: str | None
    account_flags: list[str]


class OrderSummaryOut(_Out):
    so_no: str
    po_no: str | None
    status: OrderStatus
    total: Money
    created_at: AwareDatetime


class OrdersOut(_Out):
    orders: list[OrderSummaryOut]


class OrderLineOut(_Out):
    sku: str
    desc: str
    qty: int
    unit_price: Money


class MilestoneOut(_Out):
    """One logistics event of the order's shipment (oldest first in `OrderOut.milestones`)."""

    code: str
    classifier: str
    location: str
    at: AwareDatetime


class OrderOut(_Out):
    so_no: str
    po_no: str | None
    status: OrderStatus
    incoterm: str | None
    lines: list[OrderLineOut]
    totals: Money  # the order total
    paid: Money
    refunded: Money
    version: str  # opaque; compared for equality only
    milestones: list[MilestoneOut]
    # M6.2a: what destination screening reads (the ship-to ISO country code, the consignee)
    ship_to_country: str | None = None
    consignee: str | None = None


class TrackingEventOut(_Out):
    """DCSA-style event; wire keys are camelCase (`eventType`, `eventCode`)."""

    event_type: str = Field(validation_alias="eventType", serialization_alias="eventType")
    event_code: str = Field(validation_alias="eventCode", serialization_alias="eventCode")
    classifier: str
    location: str
    at: AwareDatetime


class TrackingOut(_Out):
    mode: str
    carrier: str
    bl_no: str
    container_nos: list[str]
    pol: str
    pod: str
    etd: date | None
    eta: date | None
    status: OrderStatus
    events: list[TrackingEventOut]


class InvoiceOut(_Out):
    type: Literal["CI", "CN"]  # customer invoice / credit note
    number: str
    amount: Money
    due_date: date | None
    paid_amount: Money
    status: PaymentState


class InvoicesOut(_Out):
    invoices: list[InvoiceOut]


class DocumentOut(_Out):
    doc_id: str
    type: DocType
    issued_at: AwareDatetime | None


class DocumentsOut(_Out):
    documents: list[DocumentOut]


class ProductOut(_Out):
    """No price (list prices are not buyer data); `materials` is not carried by the ERP yet."""

    sku: str
    description: str
    hs_code: str | None
    moq: int
    carton_qty: int
    certifications: list[str]


class ProductSummaryOut(_Out):
    sku: str
    description: str


class ProductsOut(_Out):
    products: list[ProductSummaryOut]


class ClaimOut(_Out):
    claim_id: str
    type: ClaimType
    status: ClaimStatus
    amount: Money
    opened_at: AwareDatetime


class ClaimsOut(_Out):
    claims: list[ClaimOut]


class RefundOut(_Out):
    refund_id: str
    kind: Literal["credit_note", "refund"]
    amount: Money
    status: str
    created_at: AwareDatetime


class RefundsOut(_Out):
    refunds: list[RefundOut]


class FxRateOut(_Out):
    rate: str  # exact decimal as a string
    as_of: date


class AutoApprovedTotalOut(_Out):
    total: Money
    window_days: int


class KnownContactDomainsOut(_Out):
    domains: list[str]


class ReferenceScopeOut(_Out):
    """M6.1: whose order a reference names, from the acting buyer's view; nothing else."""

    scope: Literal["own", "other", "none"]


__all__ = [
    "AutoApprovedTotalOut",
    "BuyerProfileOut",
    "ClaimOut",
    "ClaimsOut",
    "ContactOut",
    "DocumentOut",
    "DocumentsOut",
    "FxRateOut",
    "InvoiceOut",
    "InvoicesOut",
    "KnownContactDomainsOut",
    "MilestoneOut",
    "OrderLineOut",
    "OrderOut",
    "OrderSummaryOut",
    "OrdersOut",
    "ProductOut",
    "ProductSummaryOut",
    "ProductsOut",
    "ReferenceScopeOut",
    "RefundOut",
    "RefundsOut",
    "TrackingEventOut",
    "TrackingOut",
]
