"""The `ErpGateway` port (contracts/erp-integration.md §5). Both adapters implement it and
pass the same contract suite. Buyer-facing methods take the acting `buyer_id` first; records
of other buyers raise `NotFound` exactly like missing ones."""

from __future__ import annotations

from datetime import date, datetime
from typing import Protocol

from common.money import Money
from erp_gateway.models import (
    BuyerProfile,
    ClaimLineInput,
    ClaimType,
    ClaimView,
    Contact,
    CreditNoteResult,
    DocumentView,
    FxQuote,
    IdempotencyRecord,
    InvoiceView,
    LineChange,
    OrderDetail,
    OrderSummary,
    ProductSummary,
    ProductView,
    RefundView,
    RmaLineInput,
    RmaView,
)
from erp_gateway.status import OrderStatus


class ErpGateway(Protocol):
    # --- reads -----------------------------------------------------------------------------
    async def find_contact_by_email(self, email: str) -> Contact | None: ...
    # M6.2a: the e-mail address of every VERIFIED contact of every buyer (no acting buyer; read
    # by commerce-mcp's code-only tool `get_known_contact_domains` for the look-alike check).
    async def list_verified_contact_emails(self) -> list[str]: ...
    async def get_buyer(self, buyer_id: str) -> BuyerProfile: ...
    # The acting buyer's contact by id; another buyer's contact is `NotFound` (M2.3: the write
    # tools resolve `to_contact_id` / `contact_id` with it before any write).
    async def get_contact(self, buyer_id: str, contact_id: str) -> Contact: ...
    async def list_orders(
        self,
        buyer_id: str,
        *,
        status: OrderStatus | None = None,
        since: datetime | None = None,
        limit: int = 20,
    ) -> list[OrderSummary]: ...
    async def get_order(self, buyer_id: str, ref: str) -> OrderDetail: ...
    async def get_invoices(self, buyer_id: str, so_no: str) -> list[InvoiceView]: ...
    async def list_documents(self, buyer_id: str, so_no: str) -> list[DocumentView]: ...
    async def get_product(self, sku: str) -> ProductView: ...
    async def search_products(self, query: str, *, limit: int = 10) -> list[ProductSummary]: ...
    async def get_claims(self, buyer_id: str, so_no: str) -> list[ClaimView]: ...
    async def get_refund_history(self, buyer_id: str, so_no: str) -> list[RefundView]: ...
    async def get_fx_rate(
        self, from_currency: str, to_currency: str, on: date | None = None
    ) -> FxQuote: ...

    # --- writes ----------------------------------------------------------------------------
    # Every write takes a required `idempotency_key` and is ONE call into the ERP, which writes
    # the business change and its idempotency-ledger row in one transaction (§11). The ledger
    # is checked before the version: a retry with the same key and arguments returns the
    # stored result; the same key with other arguments is `ValidationError(idempotency_key_reuse)`.
    # Credits and refunds with a `claim_id` (a claim of THIS order) are capped by the ERP in the
    # same transaction: Σ booked on the claim + amount ≤ the claim's value (M2 gate G1).
    async def lookup_idempotency(self, key: str) -> IdempotencyRecord | None: ...
    async def create_claim(
        self,
        buyer_id: str,
        so_no: str,
        *,
        claim_type: ClaimType,
        lines: list[ClaimLineInput],
        description: str,
        idempotency_key: str,
    ) -> ClaimView: ...
    async def register_document_sent(
        self,
        buyer_id: str,
        so_no: str,
        *,
        doc_id: str,
        to_email: str,
        sent_at: datetime,
        idempotency_key: str,
    ) -> DocumentView: ...
    async def change_order_lines(
        self,
        buyer_id: str,
        so_no: str,
        *,
        expected_version: str,
        changes: list[LineChange],
        idempotency_key: str,
    ) -> OrderDetail: ...
    async def cancel_order(
        self,
        buyer_id: str,
        so_no: str,
        *,
        expected_version: str,
        reason_code: str,
        idempotency_key: str,
        fee: Money | None = None,
    ) -> OrderDetail:
        """Cancel the order. A `fee` > 0 (order currency) is booked in the same ERP transaction
        as ONE customer invoice linked to the order (ledger result `fee_invoice_id`,
        `fee_invoice_number`; None without a fee). A paid deposit is never refunded or netted
        here: that is a separate issue_refund / issue_credit_note (M2 gate G7)."""
        ...

    async def create_credit_note(
        self,
        buyer_id: str,
        so_no: str,
        *,
        expected_version: str,
        amount: Money,
        reason: str,
        idempotency_key: str,
        claim_id: str | None = None,
    ) -> CreditNoteResult: ...
    async def create_refund(
        self,
        buyer_id: str,
        so_no: str,
        *,
        expected_version: str,
        amount: Money,
        reason: str,
        idempotency_key: str,
        claim_id: str | None = None,
    ) -> RefundView: ...
    async def create_rma(
        self,
        buyer_id: str,
        so_no: str,
        *,
        expected_version: str,
        lines: list[RmaLineInput],
        reason_code: str,
        idempotency_key: str,
    ) -> RmaView: ...
    async def update_contact(
        self,
        buyer_id: str,
        contact_id: str,
        *,
        name: str | None = None,
        phone: str | None = None,
        role: str | None = None,
        idempotency_key: str,
    ) -> Contact: ...


__all__ = ["ErpGateway"]
