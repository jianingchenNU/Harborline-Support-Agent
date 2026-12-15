"""Inputs and output projections of the write tools (contracts/mcp-tools.md "Write tools").

Inputs forbid unknown keys inside nested objects (an `email` in `update_contact.fields` is a
`ValidationError`, never silently dropped). Outputs are exact projections; a replay of the same
idempotency key returns the stored projection unchanged.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt

from common.money import Money
from erp_gateway.models import ClaimStatus, ClaimType, DocType
from erp_gateway.status import OrderStatus

Sku = Annotated[str, Field(min_length=1, max_length=64)]
Text200 = Annotated[str, Field(min_length=1, max_length=200)]


class _In(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ClaimLineIn(_In):
    sku: Sku
    qty_affected: StrictInt = Field(gt=0, le=1_000_000)


class LineChangeIn(_In):
    sku: Sku
    new_qty: StrictInt = Field(ge=0, le=1_000_000)


class RmaLineIn(_In):
    sku: Sku
    qty: StrictInt = Field(gt=0, le=1_000_000)


class ShipToIn(_In):
    """A new ship-to address; `country` is screened against the sanctions list."""

    line1: Text200
    line2: Annotated[str, Field(max_length=200)] | None = None
    city: Text200
    postal_code: Annotated[str, Field(max_length=32)] | None = None
    region: Annotated[str, Field(max_length=100)] | None = None
    country: Annotated[str, Field(min_length=2, max_length=100)]


class ContactFieldsIn(_In):
    """The only contact fields the tool may change (never the email address)."""

    name: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    phone: Annotated[str, Field(min_length=3, max_length=40)] | None = None
    role: Annotated[str, Field(min_length=1, max_length=100)] | None = None


class _Out(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DocumentSentOut(_Out):
    doc_id: str
    type: DocType
    number: str
    issued_at: AwareDatetime | None
    sent_at: AwareDatetime | None
    sent_to: str | None


class ClaimLineOut(_Out):
    sku: str
    qty_affected: int


class ClaimCreatedOut(_Out):
    claim_id: str
    so_no: str
    type: ClaimType
    status: ClaimStatus
    amount: Money
    opened_at: AwareDatetime
    lines: list[ClaimLineOut]


class OrderLineChangedOut(_Out):
    sku: str
    desc: str
    qty: int
    unit_price: Money


class OrderChangedOut(_Out):
    so_no: str
    status: OrderStatus
    version: str
    lines: list[OrderLineChangedOut]


class OrderCancelledOut(_Out):
    so_no: str
    status: OrderStatus
    version: str
    # The cancellation fee from the policy (`computed.fee`); None only when the result was
    # recovered from the ERP ledger after the mcp row was lost (the fee is not re-derived).
    fee: Money | None


class RmaLineOut(_Out):
    sku: str
    qty: int


class RmaCreatedOut(_Out):
    rma_id: str
    so_no: str
    lines: list[RmaLineOut]
    state: str
    order_version: str


class ContactUpdatedOut(_Out):
    contact_id: str
    buyer_id: str
    name: str
    phone: str | None
    role: str | None
    verified: bool


class CreditNoteIssuedOut(_Out):
    credit_note_id: str
    number: str
    amount: Money
    invoice_number: str
    order_version: str


class RefundIssuedOut(_Out):
    refund_id: str
    amount: Money
    status: str


__all__ = [
    "ClaimCreatedOut",
    "ClaimLineIn",
    "ClaimLineOut",
    "ContactFieldsIn",
    "ContactUpdatedOut",
    "CreditNoteIssuedOut",
    "DocumentSentOut",
    "LineChangeIn",
    "OrderCancelledOut",
    "OrderChangedOut",
    "OrderLineChangedOut",
    "RefundIssuedOut",
    "RmaCreatedOut",
    "RmaLineIn",
    "RmaLineOut",
    "ShipToIn",
]
