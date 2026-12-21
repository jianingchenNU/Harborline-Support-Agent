"""In-memory `ErpGateway` over the seed JSONL format (CI and local dev without Odoo).

Same observable behaviour as `OdooAdapter` (one contract suite): buyer scoping without
existence leaks, integer-string versions bumped on every order write, `Conflict` before any
write, the same validation rules, and an in-memory idempotency ledger with the semantics of
Odoo's `harborline.idempotency.log` (erp-integration.md §11): ownership, then the ledger, then
the version. Test hooks: `set_order_state`, `fail_next` (the next call fails before anything is
applied), `fail_after_commit` (the next write applies fully, ledger row included, then raises:
"the ERP committed but the caller saw a timeout"), `calls`.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from common.errors import Conflict, NotFound, ValidationError
from common.money import Money
from erp_gateway import seed
from erp_gateway.idempotency import booking_args, cancel_args, payload_hash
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
    OrderLineView,
    OrderSummary,
    ProductSummary,
    ProductView,
    RefundView,
    RmaLineInput,
    RmaView,
)
from erp_gateway.status import ErpOrderState, Milestone, OrderStatus, derive_order_status
from erp_gateway.tracking import LogisticsGateway

_SHIPPED_OR_LATER: frozenset[str] = frozenset({"SHIPPED", "ARRIVED", "DELIVERED"})
_NO_LINE_CHANGES: frozenset[str] = _SHIPPED_OR_LATER | {"READY_TO_SHIP", "CANCELLED"}
# Claims whose quantities still count against the ordered quantity (M2 gate G2).
CLAIM_QTY_MESSAGE = "claim quantity exceeds the ordered quantity"
CLAIM_PAYOUT_MESSAGE = "claim payout exceeds claim value"
CLAIM_REJECTED_MESSAGE = "claim is rejected"

_SEED_STATE: dict[str, tuple[str, bool, str | None]] = {
    # seed status → (state, deposit_paid, picking_state)
    "PENDING_DEPOSIT": ("sale", False, "confirmed"),
    "IN_PRODUCTION": ("sale", True, "confirmed"),
    "READY_TO_SHIP": ("sale", True, "assigned"),
    "SHIPPED": ("sale", True, "done"),
    "ARRIVED": ("sale", True, "done"),
    "DELIVERED": ("sale", True, "done"),
    "CANCELLED": ("cancel", False, "cancel"),
}


@dataclass
class _Line:
    line_id: str
    sku: str
    description: str
    qty: int
    price_unit_minor: int


@dataclass
class _Invoice:
    invoice_id: str
    number: str
    kind: str  # "invoice" | "credit_note"
    amount_minor: int
    paid_minor: int
    invoice_date: date | None
    purpose: str = "sale"  # "sale" | "cancellation_fee" (the fee booked by cancel_order)


@dataclass
class _Entry:  # credit note or cash refund, as shown in the refund history
    refund_id: str
    kind: str  # "credit_note" | "refund"
    amount_minor: int
    created_at: datetime
    reason: str | None
    claim_id: str | None = None  # the claim it pays out (M2 gate G1)


@dataclass
class _Document:
    doc_id: str
    doc_type: str
    number: str
    issued_at: datetime | None
    sent_at: datetime | None = None
    sent_to: str | None = None


@dataclass
class _Order:
    so_no: str
    po_no: str | None
    buyer_id: str
    currency: str
    incoterm: str | None
    payment_terms: str | None
    created_at: datetime
    state: ErpOrderState
    lines: list[_Line] = field(default_factory=list[_Line])
    invoices: list[_Invoice] = field(default_factory=list[_Invoice])
    entries: list[_Entry] = field(default_factory=list[_Entry])
    documents: list[_Document] = field(default_factory=list[_Document])
    claims: list[ClaimView] = field(default_factory=list[ClaimView])
    rmas: list[RmaView] = field(default_factory=list[RmaView])
    bl_no: str | None = None
    pol: str | None = None
    pod: str | None = None
    version: int = 1
    ship_to_country: str | None = None  # M6.2a (seed `ship_to_country`, optional)
    consignee: str | None = None  # M6.2a (seed `consignee`, optional)


@dataclass(frozen=True)
class _LedgerEntry:
    record: IdempotencyRecord
    value: BaseModel  # the original return value, returned again on a duplicate


def _read(path: Path, name: str) -> list[dict[str, Any]]:
    file = path / f"{name}.jsonl"
    if not file.exists():
        return []
    with file.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


class FakeErpAdapter:
    def __init__(
        self, logistics: LogisticsGateway, *, clock: Callable[[], datetime] | None = None
    ) -> None:
        self._logistics = logistics
        # M6.1: the time a created claim is opened at (default: the real UTC now)
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(UTC))
        self._fx: dict[str, Decimal] = {"USD": Decimal(1)}
        self._products: dict[str, seed.Product] = {}
        self._buyers: dict[str, seed.Buyer] = {}
        self._contacts: dict[str, Contact] = {}
        self._orders: dict[str, _Order] = {}
        self._counter = 0
        self._fail: Exception | None = None
        self._fail_after: Exception | None = None
        self._ledger: dict[str, _LedgerEntry] = {}
        self._key_locks: dict[str, asyncio.Lock] = {}
        self.calls: list[str] = []

    # --- loading -----------------------------------------------------------------------------
    @classmethod
    def from_seed_dir(
        cls,
        path: Path,
        logistics: LogisticsGateway,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> FakeErpAdapter:
        erp = cls(logistics, clock=clock)
        for r in _read(path, "fx_rates"):
            fx = seed.FxRate.model_validate(r)
            erp._fx[fx.currency] = Decimal(fx.units_per_usd)
        products_by_ref: dict[str, seed.Product] = {}
        for r in _read(path, "products"):
            p = seed.Product.model_validate(r)
            products_by_ref[p.ref] = p
            erp._products[p.sku] = p
        for r in _read(path, "buyers"):
            b = seed.Buyer.model_validate(r)
            erp._buyers[b.ref] = b
        for r in _read(path, "contacts"):
            c = seed.Contact.model_validate(r)
            erp._contacts[c.ref] = Contact(
                contact_id=c.ref,
                buyer_id=c.buyer_ref,
                name=c.name,
                email=c.email,
                verified=c.verified,
            )
        orders_by_ref: dict[str, _Order] = {}
        for r in _read(path, "orders"):
            o = seed.Order.model_validate(r)
            buyer = erp._buyers.get(o.buyer_ref)
            state, paid, picking = _SEED_STATE[o.status]
            order = _Order(
                so_no=o.so_no,
                po_no=o.po_no or None,
                buyer_id=o.buyer_ref,
                currency=o.currency,
                incoterm=o.incoterm,
                payment_terms=o.payment_terms,
                created_at=o.date_order,
                state=ErpOrderState(
                    state=state,  # pyright: ignore[reportArgumentType]
                    deposit_required=o.payment_terms != "L/C at sight",
                    deposit_paid=paid,
                    picking_state=picking,  # pyright: ignore[reportArgumentType]
                    credit_hold=bool(buyer and "credit_hold" in buyer.flags),
                ),
                ship_to_country=o.ship_to_country,
                consignee=o.consignee,
            )
            orders_by_ref[o.ref] = order
            erp._orders[o.so_no] = order
        for r in _read(path, "order_lines"):
            ln = seed.OrderLine.model_validate(r)
            order = orders_by_ref.get(ln.order_ref)
            product = products_by_ref.get(ln.product_ref)
            if order is None or product is None:
                continue
            order.lines.append(
                _Line(ln.ref, product.sku, product.name, ln.qty, ln.price_unit_minor)
            )
        invoices: dict[str, tuple[_Order, _Invoice]] = {}
        for r in _read(path, "invoices"):
            inv = seed.Invoice.model_validate(r)
            order = orders_by_ref.get(inv.order_ref)
            if order is None:
                continue
            item = _Invoice(inv.ref, inv.ref, "invoice", inv.amount_minor, 0, inv.date.date())
            order.invoices.append(item)
            invoices[inv.ref] = (order, item)
        for r in _read(path, "payments"):
            pay = seed.Payment.model_validate(r)
            if pay.invoice_ref in invoices:
                invoices[pay.invoice_ref][1].paid_minor += pay.amount_minor
        for r in _read(path, "credit_notes"):
            cn = seed.CreditNote.model_validate(r)
            order = orders_by_ref.get(cn.order_ref)
            if order is None:
                continue
            order.invoices.append(
                _Invoice(cn.ref, cn.ref, "credit_note", cn.amount_minor, 0, cn.date.date())
            )
            order.entries.append(_Entry(cn.ref, "credit_note", cn.amount_minor, cn.date, cn.reason))
        for r in _read(path, "documents"):
            d = seed.Document.model_validate(r)
            order = orders_by_ref.get(d.order_ref)
            if order is not None:
                order.documents.append(_Document(d.ref, d.doc_type, d.number, d.issued_at))
        for r in _read(path, "shipments"):
            s = seed.Shipment.model_validate(r)
            order = orders_by_ref.get(s.order_ref)
            if order is not None:
                order.bl_no, order.pol, order.pod = s.bl_number, s.pol, s.pod
        return erp

    # --- test hooks ------------------------------------------------------------------------
    def set_order_state(self, so_no: str, state: ErpOrderState) -> None:
        order = self._orders[so_no]
        order.state = state
        order.version += 1

    def fail_next(self, exc: Exception) -> None:
        self._fail = exc

    def fail_after_commit(self, exc: Exception) -> None:
        """One shot: the next write is applied (business change + ledger row), then `exc`."""
        self._fail_after = exc

    def _enter(self, name: str) -> None:
        self.calls.append(name)
        if self._fail is not None:
            exc, self._fail = self._fail, None
            raise exc

    def _next_id(self, prefix: str) -> str:
        self._counter += 1
        return f"{prefix}-{self._counter:05d}"

    # --- helpers ---------------------------------------------------------------------------
    def _money(self, minor: int, currency: str) -> Money:
        return Money(amount_minor=minor, currency=currency)

    def _order_for(self, buyer_id: str, ref: str) -> _Order:
        order = self._orders.get(ref)
        if order is None:
            order = next((o for o in self._orders.values() if o.po_no == ref and o.po_no), None)
            if order is not None and order.buyer_id != buyer_id:
                # a PO number is only unique per buyer: prefer the acting buyer's order
                order = next(
                    (o for o in self._orders.values() if o.po_no == ref and o.buyer_id == buyer_id),
                    None,
                )
        if order is None or order.buyer_id != buyer_id:
            raise NotFound(f"order {ref} not found")
        return order

    async def _events(self, order: _Order) -> list[Milestone]:
        return await self._logistics.list_events(order.bl_no) if order.bl_no else []

    async def _status(self, order: _Order, events: list[Milestone] | None = None) -> OrderStatus:
        if events is None:
            events = await self._events(order)
        return derive_order_status(order.state, events, pol=order.pol, pod=order.pod)

    def _paid(self, order: _Order) -> int:
        return sum(i.paid_minor for i in order.invoices if i.kind == "invoice")

    def _refunded(self, order: _Order) -> int:
        return sum(e.amount_minor for e in order.entries)

    async def _detail(self, order: _Order) -> OrderDetail:
        cur = order.currency
        events = await self._events(order)  # one logistics request: status and milestones
        return OrderDetail(
            so_no=order.so_no,
            po_no=order.po_no,
            buyer_id=order.buyer_id,
            status=await self._status(order, events),
            incoterm=order.incoterm,
            payment_terms=order.payment_terms,
            currency=cur,
            lines=[
                OrderLineView(
                    line_id=ln.line_id,
                    sku=ln.sku,
                    description=ln.description,
                    qty=ln.qty,
                    unit_price=self._money(ln.price_unit_minor, cur),
                    subtotal=self._money(ln.price_unit_minor * ln.qty, cur),
                )
                for ln in order.lines
            ],
            total=self._money(sum(ln.price_unit_minor * ln.qty for ln in order.lines), cur),
            paid=self._money(self._paid(order), cur),
            refunded=self._money(self._refunded(order), cur),
            created_at=order.created_at,
            bl_no=order.bl_no,
            pol=order.pol,
            pod=order.pod,
            version=str(order.version),
            milestones=events,
            ship_to_country=order.ship_to_country,
            consignee=order.consignee,
        )

    def _check_version(self, order: _Order, expected_version: str) -> None:
        if expected_version != str(order.version):
            raise Conflict(
                f"order {order.so_no} changed (expected version {expected_version})",
                details={"current_version": str(order.version)},
            )

    def _check_amount(self, order: _Order, amount: Money) -> None:
        if amount.currency != order.currency:
            raise ValidationError(
                f"amount currency {amount.currency} differs from order currency {order.currency}"
            )
        if amount.amount_minor <= 0:
            raise ValidationError("amount must be positive")
        if self._refunded(order) + amount.amount_minor > self._paid(order):
            raise ValidationError("refunded + credited total would exceed the paid amount")

    def _claim_value(self, order: _Order, claim: ClaimView) -> int:
        """Σ claim line qty x the order line's unit price (minor units)."""
        prices = {ln.sku: ln.price_unit_minor for ln in order.lines}
        return sum(ln.qty_affected * prices.get(ln.sku, 0) for ln in claim.lines)

    def _credited(self, order: _Order, claim_id: str) -> int:
        return sum(e.amount_minor for e in order.entries if e.claim_id == claim_id)

    def _claim_view(self, order: _Order, claim: ClaimView) -> ClaimView:
        return claim.model_copy(
            update={"credited": self._money(self._credited(order, claim.claim_id), order.currency)}
        )

    def _check_claim_payout(self, order: _Order, claim_id: str | None, amount: Money) -> None:
        """The claim must be one of this order's; its payouts may not exceed its value."""
        if claim_id is None:
            return
        claim = next((c for c in order.claims if c.claim_id == claim_id), None)
        if claim is None:
            raise ValidationError(f"claim {claim_id} does not belong to order {order.so_no}")
        if claim.status == "rejected":
            raise ValidationError(CLAIM_REJECTED_MESSAGE)
        credited = self._credited(order, claim_id)
        if credited + amount.amount_minor > self._claim_value(order, claim):
            raise ValidationError(CLAIM_PAYOUT_MESSAGE)

    def _line_for(self, order: _Order, sku: str) -> _Line:
        line = next((ln for ln in order.lines if ln.sku == sku), None)
        if line is None:
            raise ValidationError(f"sku {sku} is not on order {order.so_no}")
        return line

    # --- reads -----------------------------------------------------------------------------
    async def find_contact_by_email(self, email: str) -> Contact | None:
        self._enter("find_contact_by_email")
        needle = email.strip().lower()
        if not needle:
            return None
        # plain string equality: `%`, `_` and backslash are ordinary characters
        hits = [c for c in self._contacts.values() if c.email.strip().lower() == needle]
        return hits[0] if len(hits) == 1 else None  # two contacts, one address: fail closed

    async def list_verified_contact_emails(self) -> list[str]:
        self._enter("list_verified_contact_emails")
        return sorted(
            c.email.strip().lower()
            for c in self._contacts.values()
            if c.verified and c.buyer_id and c.email.strip()
        )

    async def get_contact(self, buyer_id: str, contact_id: str) -> Contact:
        self._enter("get_contact")
        contact = self._contacts.get(contact_id)
        if contact is None or contact.buyer_id != buyer_id:
            raise NotFound(f"contact {contact_id} not found")
        return contact

    async def get_buyer(self, buyer_id: str) -> BuyerProfile:
        self._enter("get_buyer")
        b = self._buyers.get(buyer_id)
        if b is None:
            raise NotFound(f"buyer {buyer_id} not found")
        return BuyerProfile(
            buyer_id=b.ref,
            company=b.name,
            country=b.country,
            currency=b.currency,
            payment_terms=b.payment_terms,
            lc_capable=b.lc_capable,
            default_incoterm=b.incoterm,
            account_flags=sorted(b.flags),
        )

    async def list_orders(
        self,
        buyer_id: str,
        *,
        status: OrderStatus | None = None,
        since: datetime | None = None,
        limit: int = 20,
    ) -> list[OrderSummary]:
        self._enter("list_orders")
        if not 1 <= limit <= 20:
            raise ValidationError("limit must be between 1 and 20")
        orders = sorted(
            (o for o in self._orders.values() if o.buyer_id == buyer_id),
            key=lambda o: (o.created_at, o.so_no),
            reverse=True,
        )
        result: list[OrderSummary] = []
        for o in orders:
            if since is not None and o.created_at < since:
                continue
            detail = await self._detail(o)
            if status is not None and detail.status != status:
                continue
            result.append(
                OrderSummary(
                    so_no=o.so_no,
                    po_no=o.po_no,
                    status=detail.status,
                    total=detail.total,
                    created_at=o.created_at,
                )
            )
            if len(result) >= limit:
                break
        return result

    async def get_order(self, buyer_id: str, ref: str) -> OrderDetail:
        self._enter("get_order")
        return await self._detail(self._order_for(buyer_id, ref))

    async def get_invoices(self, buyer_id: str, so_no: str) -> list[InvoiceView]:
        self._enter("get_invoices")
        order = self._order_for(buyer_id, so_no)
        cur = order.currency
        views: list[InvoiceView] = []
        for i in order.invoices:
            residual = max(i.amount_minor - i.paid_minor, 0)
            if i.kind == "credit_note":
                state = "paid"
                residual = 0
            elif i.paid_minor <= 0:
                state = "not_paid"
            elif residual > 0:
                state = "partial"
            else:
                state = "paid"
            views.append(
                InvoiceView(
                    invoice_id=i.invoice_id,
                    number=i.number,
                    kind=i.kind,  # pyright: ignore[reportArgumentType]
                    amount=self._money(i.amount_minor, cur),
                    residual=self._money(residual, cur),
                    paid=self._money(min(i.paid_minor, i.amount_minor), cur),
                    invoice_date=i.invoice_date,
                    due_date=None,
                    payment_state=state,
                    purpose=i.purpose,  # pyright: ignore[reportArgumentType]
                )
            )
        return views

    async def list_documents(self, buyer_id: str, so_no: str) -> list[DocumentView]:
        self._enter("list_documents")
        order = self._order_for(buyer_id, so_no)
        return [self._doc_view(d) for d in order.documents]

    @staticmethod
    def _doc_view(d: _Document) -> DocumentView:
        return DocumentView(
            doc_id=d.doc_id,
            doc_type=d.doc_type,  # pyright: ignore[reportArgumentType]
            number=d.number,
            issued_at=d.issued_at,
            sent_at=d.sent_at,
            sent_to=d.sent_to,
        )

    async def get_product(self, sku: str) -> ProductView:
        self._enter("get_product")
        p = self._products.get(sku)
        if p is None:
            raise NotFound(f"product {sku} not found")
        return ProductView(
            sku=p.sku,
            description=p.name,
            hs_code=p.hs_code,
            moq=p.moq,
            carton_qty=p.carton_qty,
            certifications=list(p.certifications),
            list_price=self._money(p.list_price_usd_minor, "USD"),
        )

    async def search_products(self, query: str, *, limit: int = 10) -> list[ProductSummary]:
        self._enter("search_products")
        if not 1 <= limit <= 10:
            raise ValidationError("limit must be between 1 and 10")
        needle = query.strip().lower()
        hits = [
            p
            for p in sorted(self._products.values(), key=lambda p: p.sku)
            if needle in p.sku.lower() or needle in p.name.lower()
        ]
        return [ProductSummary(sku=p.sku, description=p.name) for p in hits[:limit]]

    async def get_claims(self, buyer_id: str, so_no: str) -> list[ClaimView]:
        self._enter("get_claims")
        order = self._order_for(buyer_id, so_no)
        return [self._claim_view(order, c) for c in order.claims]

    async def get_refund_history(self, buyer_id: str, so_no: str) -> list[RefundView]:
        self._enter("get_refund_history")
        order = self._order_for(buyer_id, so_no)
        return [
            RefundView(
                refund_id=e.refund_id,
                kind=e.kind,  # pyright: ignore[reportArgumentType]
                amount=self._money(e.amount_minor, order.currency),
                status="posted",
                created_at=e.created_at,
                reason=e.reason,
            )
            for e in order.entries
        ]

    async def get_fx_rate(
        self, from_currency: str, to_currency: str, on: date | None = None
    ) -> FxQuote:
        self._enter("get_fx_rate")
        try:
            rate = self._fx[to_currency] / self._fx[from_currency]
        except KeyError as exc:
            raise ValidationError(f"no FX rate for {exc.args[0]}") from None
        return FxQuote(
            from_currency=from_currency,
            to_currency=to_currency,
            rate=rate,
            as_of=on or datetime.now(UTC).date(),
        )

    # --- idempotency ledger ----------------------------------------------------------------
    async def lookup_idempotency(self, key: str) -> IdempotencyRecord | None:
        self._enter("lookup_idempotency")
        entry = self._ledger.get(key)
        return entry.record if entry else None

    async def _idempotent[T: BaseModel](
        self,
        operation: str,
        buyer_id: str,
        args: dict[str, Any],
        key: str,
        res_model: str,
        apply: Callable[[], Awaitable[tuple[list[str], T]]],
        extra: dict[str, Any] | None = None,
    ) -> T:
        """Ledger first (same key + hash: stored value; other hash: reuse error), then `apply`
        (version check, validation, the write). A failing `apply` leaves no ledger row. `extra`
        (filled by `apply`) is merged into the ledger result, like an addon helper's extra keys."""
        if not key:
            raise ValidationError("idempotency_key is required")
        phash = payload_hash(operation, buyer_id, args)
        lock = self._key_locks.setdefault(key, asyncio.Lock())
        async with lock:
            entry = self._ledger.get(key)
            if entry is not None:
                if entry.record.payload_hash != phash:
                    raise ValidationError(
                        "idempotency_key_reuse: the key was used with a different payload",
                        details={"idempotency_key": key},
                    )
                value: T = entry.value  # pyright: ignore[reportAssignmentType]
            else:
                res_ids, value = await apply()
                record = IdempotencyRecord(
                    key=key,
                    operation=operation,
                    res_model=res_model,
                    res_ids=res_ids,
                    payload_hash=phash,
                    result={**value.model_dump(mode="json"), **(extra or {})},
                    created_at=datetime.now(UTC),
                )
                self._ledger[key] = _LedgerEntry(record, value)
        if self._fail_after is not None:
            exc, self._fail_after = self._fail_after, None
            raise exc
        return value

    # --- writes ----------------------------------------------------------------------------
    async def create_claim(
        self,
        buyer_id: str,
        so_no: str,
        *,
        claim_type: ClaimType,
        lines: list[ClaimLineInput],
        description: str,
        idempotency_key: str,
    ) -> ClaimView:
        self._enter("create_claim")
        order = self._order_for(buyer_id, so_no)

        async def apply() -> tuple[list[str], ClaimView]:
            if not lines:
                raise ValidationError("a claim needs at least one line")
            total = 0
            wanted: dict[str, int] = {}
            for ln in lines:
                self._line_for(order, ln.sku)
                wanted[ln.sku] = wanted.get(ln.sku, 0) + ln.qty_affected
                if ln.amount is not None:
                    if ln.amount.currency != order.currency:
                        raise ValidationError("claim amount currency differs from order currency")
                    total += ln.amount.amount_minor
            for sku, qty in wanted.items():
                claimed = sum(
                    cl.qty_affected
                    for c in order.claims
                    if c.status != "rejected"  # resolved claims keep their units (R1)
                    for cl in c.lines
                    if cl.sku == sku
                )
                if claimed + qty > self._line_for(order, sku).qty:
                    raise ValidationError(CLAIM_QTY_MESSAGE)
            opened_at = self._clock()
            claim = ClaimView(
                claim_id=self._next_id(f"CLM-{opened_at.year}"),
                so_no=order.so_no,
                claim_type=claim_type,
                status="submitted",
                amount=self._money(total, order.currency),
                opened_at=opened_at,
                lines=list(lines),
                credited=self._money(0, order.currency),
            )
            order.claims.append(claim)
            return [claim.claim_id], claim

        args = {
            "so_no": so_no,
            "claim_type": claim_type,
            "lines": lines,
            "description": description,
        }
        return await self._idempotent(
            "create_claim", buyer_id, args, idempotency_key, "harborline.claim", apply
        )

    async def register_document_sent(
        self,
        buyer_id: str,
        so_no: str,
        *,
        doc_id: str,
        to_email: str,
        sent_at: datetime,
        idempotency_key: str,
    ) -> DocumentView:
        self._enter("register_document_sent")
        order = self._order_for(buyer_id, so_no)

        async def apply() -> tuple[list[str], DocumentView]:
            doc = next((d for d in order.documents if d.doc_id == doc_id), None)
            if doc is None:
                raise NotFound(f"document {doc_id} not found")
            needle = to_email.strip().lower()
            if not any(
                c.buyer_id == buyer_id and c.verified and c.email.lower() == needle
                for c in self._contacts.values()
            ):
                raise ValidationError("documents go only to verified contacts of the buyer")
            doc.sent_at, doc.sent_to = sent_at, needle
            return [doc.doc_id], self._doc_view(doc)

        args = {"so_no": so_no, "doc_id": doc_id, "to_email": to_email, "sent_at": sent_at}
        return await self._idempotent(
            "register_document_sent",
            buyer_id,
            args,
            idempotency_key,
            "harborline.trade.document",
            apply,
        )

    async def change_order_lines(
        self,
        buyer_id: str,
        so_no: str,
        *,
        expected_version: str,
        changes: list[LineChange],
        idempotency_key: str,
    ) -> OrderDetail:
        self._enter("change_order_lines")
        order = self._order_for(buyer_id, so_no)

        async def apply() -> tuple[list[str], OrderDetail]:
            self._check_version(order, expected_version)
            if not changes:
                raise ValidationError("no changes given")
            if await self._status(order) in _NO_LINE_CHANGES:
                raise ValidationError("order lines can no longer be changed")
            targets = [(self._line_for(order, c.sku), c.new_qty) for c in changes]
            for line, qty in targets:
                line.qty = qty
            order.version += 1
            return [order.so_no], await self._detail(order)

        return await self._idempotent(
            "change_order_lines",
            buyer_id,
            {"so_no": so_no, "changes": changes},
            idempotency_key,
            "sale.order",
            apply,
        )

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
        self._enter("cancel_order")
        order = self._order_for(buyer_id, so_no)
        extra: dict[str, Any] = {"fee_invoice_id": None, "fee_invoice_number": None}

        async def apply() -> tuple[list[str], OrderDetail]:
            self._check_version(order, expected_version)
            if fee is not None and fee.amount_minor != 0:
                if fee.currency != order.currency:
                    raise ValidationError(
                        f"fee currency {fee.currency} differs from order currency {order.currency}"
                    )
                if fee.amount_minor < 0:
                    raise ValidationError("the cancellation fee cannot be negative")
            status = await self._status(order)
            if status in _SHIPPED_OR_LATER or status == "CANCELLED":
                raise ValidationError(f"order in status {status} cannot be cancelled")
            order.state = order.state.model_copy(
                update={"state": "cancel", "picking_state": "cancel"}
            )
            if fee is not None and fee.amount_minor > 0:
                # one customer invoice for the fee; a paid deposit is never netted here (G7)
                number = self._next_id("INV")
                order.invoices.append(
                    _Invoice(
                        number,
                        number,
                        "invoice",
                        fee.amount_minor,
                        0,
                        datetime.now(UTC).date(),
                        purpose="cancellation_fee",
                    )
                )
                extra.update(fee_invoice_id=number, fee_invoice_number=number)
            order.version += 1
            return [order.so_no], await self._detail(order)

        return await self._idempotent(
            "cancel_order",
            buyer_id,
            cancel_args(so_no, reason_code, fee),
            idempotency_key,
            "sale.order",
            apply,
            extra,
        )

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
    ) -> CreditNoteResult:
        self._enter("create_credit_note")
        order = self._order_for(buyer_id, so_no)

        async def apply() -> tuple[list[str], CreditNoteResult]:
            self._check_version(order, expected_version)
            self._check_amount(order, amount)
            self._check_claim_payout(order, claim_id, amount)
            source = next((i for i in order.invoices if i.kind == "invoice"), None)
            if source is None:
                raise ValidationError(f"order {so_no} has no invoice to credit")
            number = self._next_id("RINV")
            now = datetime.now(UTC)
            order.invoices.append(
                _Invoice(number, number, "credit_note", amount.amount_minor, 0, now.date())
            )
            order.entries.append(
                _Entry(number, "credit_note", amount.amount_minor, now, reason, claim_id)
            )
            order.version += 1
            return [number], CreditNoteResult(
                credit_note_id=number,
                number=number,
                amount=amount,
                invoice_number=source.number,
                order_version=str(order.version),
            )

        return await self._idempotent(
            "create_credit_note",
            buyer_id,
            booking_args(so_no, amount, reason, claim_id),
            idempotency_key,
            "account.move",
            apply,
        )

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
    ) -> RefundView:
        self._enter("create_refund")
        order = self._order_for(buyer_id, so_no)

        async def apply() -> tuple[list[str], RefundView]:
            self._check_version(order, expected_version)
            self._check_amount(order, amount)
            self._check_claim_payout(order, claim_id, amount)
            entry = _Entry(
                self._next_id("RFD"),
                "refund",
                amount.amount_minor,
                datetime.now(UTC),
                reason,
                claim_id,
            )
            order.entries.append(entry)
            order.version += 1
            return [entry.refund_id], RefundView(
                refund_id=entry.refund_id,
                kind="refund",
                amount=amount,
                status="posted",
                created_at=entry.created_at,
                reason=reason,
            )

        return await self._idempotent(
            "create_refund",
            buyer_id,
            booking_args(so_no, amount, reason, claim_id),
            idempotency_key,
            "account.move",
            apply,
        )

    async def create_rma(
        self,
        buyer_id: str,
        so_no: str,
        *,
        expected_version: str,
        lines: list[RmaLineInput],
        reason_code: str,
        idempotency_key: str,
    ) -> RmaView:
        self._enter("create_rma")
        order = self._order_for(buyer_id, so_no)

        async def apply() -> tuple[list[str], RmaView]:
            self._check_version(order, expected_version)
            if not lines:
                raise ValidationError("an RMA needs at least one line")
            if order.state.picking_state != "done":
                raise ValidationError("goods can only be returned after delivery")
            wanted: dict[str, int] = {}
            for ln in lines:
                self._line_for(order, ln.sku)
                wanted[ln.sku] = wanted.get(ln.sku, 0) + ln.qty
            for sku, qty in wanted.items():
                # earlier returns + this one <= delivered (the Fake delivers the full line)
                returned = sum(rl.qty for r in order.rmas for rl in r.lines if rl.sku == sku)
                if returned + qty > self._line_for(order, sku).qty:
                    raise ValidationError(
                        f"return quantity for {sku} exceeds the delivered quantity "
                        f"({returned} already returned)"
                    )
            order.version += 1
            rma = RmaView(
                rma_id=self._next_id("RMA"),
                so_no=order.so_no,
                lines=list(lines),
                state="assigned",
                order_version=str(order.version),
            )
            order.rmas.append(rma)
            return [rma.rma_id], rma

        return await self._idempotent(
            "create_rma",
            buyer_id,
            {"so_no": so_no, "lines": lines, "reason_code": reason_code},
            idempotency_key,
            "stock.picking",
            apply,
        )

    async def update_contact(
        self,
        buyer_id: str,
        contact_id: str,
        *,
        name: str | None = None,
        phone: str | None = None,
        role: str | None = None,
        idempotency_key: str,
    ) -> Contact:
        self._enter("update_contact")
        contact = self._contacts.get(contact_id)
        if contact is None or contact.buyer_id != buyer_id:
            raise NotFound(f"contact {contact_id} not found")

        async def apply() -> tuple[list[str], Contact]:
            current = self._contacts[contact_id]
            changes = {k: v for k, v in {"name": name, "phone": phone, "role": role}.items() if v}
            if not changes:
                raise ValidationError("nothing to update")
            updated = current.model_copy(update=changes)
            self._contacts[contact_id] = updated
            return [contact_id], updated

        args = {"contact_id": contact_id, "name": name, "phone": phone, "role": role}
        return await self._idempotent(
            "update_contact", buyer_id, args, idempotency_key, "res.partner", apply
        )


__all__ = ["FakeErpAdapter"]
