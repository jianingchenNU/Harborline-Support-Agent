"""`ErpGateway` over Odoo 19 JSON-2 (contracts/erp-integration.md §2 to §6, §10).

Only public methods are called (`search_read`, `read`, `create`, `write`, `action_post`,
`action_cancel`, `action_create_payments` and the addon helpers `hl_update_contact`,
`hl_create_return`). Every field used is listed in `FIELDS_USED` and checked against
`contracts/odoo-fields.snapshot.json` by a unit test (never from memory).
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from common.errors import Conflict, NotFound, ValidationError
from common.money import Money
from erp_gateway.json2 import Json2Client
from erp_gateway.models import (
    BuyerProfile,
    ClaimLineInput,
    ClaimType,
    ClaimView,
    Contact,
    CreditNoteResult,
    DocumentView,
    FxQuote,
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
from erp_gateway.money import from_odoo, to_odoo
from erp_gateway.status import ErpOrderState, OrderStatus, PickingState, derive_order_status
from erp_gateway.tracking import LogisticsGateway

Record = dict[str, Any]

_SHIPPED_OR_LATER: frozenset[str] = frozenset({"SHIPPED", "ARRIVED", "DELIVERED"})
_NO_LINE_CHANGES: frozenset[str] = _SHIPPED_OR_LATER | {"READY_TO_SHIP", "CANCELLED"}
_PICKING_STATES: frozenset[str] = frozenset(
    {"draft", "waiting", "confirmed", "assigned", "done", "cancel"}
)

_PARTNER_FIELDS = (
    "id",
    "name",
    "ref",
    "email",
    "phone",
    "function",
    "is_company",
    "parent_id",
    "commercial_partner_id",
    "country_code",
    "property_payment_term_id",
    "x_support_verified",
    "x_account_flags",
    "x_lc_capable",
    "x_hl_currency_id",
    "x_hl_incoterm_id",
)
_ORDER_FIELDS = (
    "id",
    "name",
    "client_order_ref",
    "partner_id",
    "state",
    "date_order",
    "currency_id",
    "incoterm",
    "payment_term_id",
    "amount_total",
    "order_line",
    "invoice_ids",
    "picking_ids",
    "x_hl_version",
)
_LINE_FIELDS = ("id", "product_id", "name", "product_uom_qty", "price_unit", "price_subtotal")
_MOVE_FIELDS = (
    "id",
    "name",
    "move_type",
    "state",
    "amount_total",
    "amount_residual",
    "payment_state",
    "invoice_date",
    "invoice_date_due",
    "x_hl_source_invoice_id",
    "invoice_origin",
    "ref",
    "create_date",
    "x_hl_refund_kind",
)
_PICKING_FIELDS = ("id", "state", "picking_type_code", "x_bl_number")
_PRODUCT_FIELDS = (
    "id",
    "default_code",
    "name",
    "list_price",
    "x_hs_code",
    "x_moq",
    "x_carton_qty",
    "x_certifications",
)
_CLAIM_FIELDS = (
    "id",
    "name",
    "order_id",
    "claim_type",
    "state",
    "reported_at",
    "description",
    "amount_requested",
    "line_ids",
)
_CLAIM_LINE_FIELDS = ("id", "order_line_id", "product_id", "quantity", "amount")
_DOC_FIELDS = ("id", "name", "order_id", "doc_type", "issued_at", "sent_at", "sent_to")

FIELDS_USED: dict[str, tuple[str, ...]] = {
    "res.partner": _PARTNER_FIELDS,
    "sale.order": _ORDER_FIELDS,
    "sale.order.line": (*_LINE_FIELDS, "order_id", "technical_price_unit"),
    "account.move": (
        *_MOVE_FIELDS,
        "partner_id",
        "commercial_partner_id",
        "currency_id",
        "invoice_line_ids",
    ),
    "account.move.line": ("name", "quantity", "price_unit", "tax_ids"),
    "stock.picking": _PICKING_FIELDS,
    "product.product": _PRODUCT_FIELDS,
    "res.currency": ("id", "name"),
    "res.currency.rate": ("rate", "name", "currency_id"),
    "account.incoterms": ("id", "code"),
    "account.payment.term": ("id", "name"),
    "harborline.claim": _CLAIM_FIELDS,
    "harborline.claim.line": _CLAIM_LINE_FIELDS,
    "harborline.trade.document": _DOC_FIELDS,
}


def _m2o(value: Any) -> int | None:
    """Many2one as returned by `read`: `[id, display_name]` or `False`."""
    if isinstance(value, list) and value:
        items: list[Any] = value  # pyright: ignore[reportUnknownVariableType]
        return int(items[0])
    if isinstance(value, int) and not isinstance(value, bool) and value:
        return value
    return None


def _claim_opened_at(claim: Record) -> datetime:
    opened = _dt(claim.get("reported_at"))
    if opened is None:
        raise ValidationError(
            f"claim {claim.get('name') or claim.get('id')}: reported_at is missing"
        )
    return opened


def _whole_qty(value: Any, what: str, *, positive: bool = False) -> int:
    """A whole-number quantity from Odoo's float. Missing, fractional or (when `positive`)
    non-positive data raises: policy decisions must run on true facts, not on defaults."""
    if value is None or value is False or isinstance(value, str):
        raise ValidationError(f"{what} is missing in Odoo")
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")) or number != int(number):
        raise ValidationError(f"{what} {value!r} is not a whole number")
    if positive and number <= 0:
        raise ValidationError(f"{what} {value!r} must be positive")
    return int(number)


def _m2o_name(value: Any) -> str | None:
    if isinstance(value, list) and len(value) > 1:  # pyright: ignore[reportUnknownArgumentType]
        return str(value[1])  # pyright: ignore[reportUnknownArgumentType]
    return None


def _str(value: Any) -> str | None:
    """Odoo returns `False` for empty char fields."""
    return value if isinstance(value, str) and value else None


def _dt(value: Any) -> datetime | None:
    """Odoo datetimes are naive UTC strings `YYYY-MM-DD HH:MM:SS`."""
    if not isinstance(value, str) or not value:
        return None
    return datetime.fromisoformat(value).replace(tzinfo=UTC)


def _d(value: Any) -> date | None:
    if not isinstance(value, str) or not value:
        return None
    return date.fromisoformat(value[:10])


def _odoo_dt(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


def _ids(value: Any) -> list[int]:
    if isinstance(value, list):
        return [int(v) for v in value]  # pyright: ignore[reportUnknownArgumentType, reportUnknownVariableType]
    return []


class OdooAdapter:
    def __init__(self, client: Json2Client, logistics: LogisticsGateway) -> None:
        self._c = client
        self._logistics = logistics

    # --- low-level -------------------------------------------------------------------------
    async def _search_read(
        self,
        model: str,
        domain: list[Any],
        fields: tuple[str, ...],
        *,
        limit: int | None = None,
        order: str | None = None,
    ) -> list[Record]:
        params: dict[str, Any] = {"domain": domain, "fields": list(fields)}
        if limit is not None:
            params["limit"] = limit
        if order is not None:
            params["order"] = order
        result: Any = await self._c.call(model, "search_read", **params)
        return list(result or [])

    async def _read(self, model: str, ids: list[int], fields: tuple[str, ...]) -> list[Record]:
        if not ids:
            return []
        result: Any = await self._c.call(model, "read", ids=ids, fields=list(fields))
        return list(result or [])

    async def _create(self, model: str, vals: Record, *, context: Record | None = None) -> int:
        result: Any = await self._c.call(model, "create", vals_list=[vals], context=context)
        ids = _ids(result) if isinstance(result, list) else [int(result)]
        return ids[0]

    async def _write(self, model: str, ids: list[int], vals: Record) -> None:
        await self._c.call(model, "write", ids=ids, vals=vals)

    # --- lookups ---------------------------------------------------------------------------
    async def _buyer_record(self, buyer_id: str) -> Record:
        rows = await self._search_read(
            "res.partner",
            [("ref", "=", buyer_id), ("is_company", "=", True)],
            _PARTNER_FIELDS,
            limit=1,
        )
        if not rows:
            raise NotFound(f"buyer {buyer_id} not found")
        return rows[0]

    async def _order_record(self, buyer_id: str, ref: str) -> Record:
        rows = await self._search_read(
            "sale.order",
            [
                ("partner_id.commercial_partner_id.ref", "=", buyer_id),
                ("state", "in", ["sale", "cancel"]),
                "|",
                ("name", "=", ref),
                ("client_order_ref", "=", ref),
            ],
            _ORDER_FIELDS,
            limit=1,
        )
        if not rows:
            raise NotFound(f"order {ref} not found")
        return rows[0]

    async def _currency_name(self, value: Any) -> str:
        name = _m2o_name(value)
        if name:
            return name
        cid = _m2o(value)
        rows = await self._read("res.currency", [cid] if cid else [], ("id", "name"))
        if not rows:
            raise ValidationError("record has no currency")
        return str(rows[0]["name"])

    async def _incoterm_code(self, value: Any) -> str | None:
        iid = _m2o(value)
        if iid is None:
            return None
        rows = await self._read("account.incoterms", [iid], ("id", "code"))
        return _str(rows[0].get("code")) if rows else None

    async def _invoices(self, order: Record) -> tuple[list[Record], list[Record]]:
        """(posted customer invoices of the order, posted credit notes against them), oldest
        first. Invoices are linked by `invoice_origin` (the SO number, as Odoo sets it when
        invoicing from an order); credit notes by the addon's `x_hl_source_invoice_id`."""
        buyer = _m2o(order.get("partner_id"))
        invoices = await self._search_read(
            "account.move",
            [
                ("move_type", "=", "out_invoice"),
                ("state", "=", "posted"),
                ("invoice_origin", "=", str(order["name"])),
                ("commercial_partner_id", "=", buyer),
            ],
            _MOVE_FIELDS,
            order="invoice_date asc, id asc",
        )
        refunds: list[Record] = []
        if invoices:
            refunds = await self._search_read(
                "account.move",
                [
                    ("move_type", "=", "out_refund"),
                    ("state", "=", "posted"),
                    ("x_hl_source_invoice_id", "in", [int(m["id"]) for m in invoices]),
                ],
                _MOVE_FIELDS,
                order="id asc",
            )
        return invoices, refunds

    async def _context(self, buyer_id: str, order: Record) -> _OrderContext:
        currency = await self._currency_name(order.get("currency_id"))
        invoices, refunds = await self._invoices(order)
        pickings = await self._read(
            "stock.picking", _ids(order.get("picking_ids")), _PICKING_FIELDS
        )
        outgoing = sorted(
            (p for p in pickings if p.get("picking_type_code") == "outgoing"),
            key=lambda p: int(p["id"]),
        )
        live = [p for p in outgoing if p.get("state") != "cancel"]
        picking_state: PickingState | None = None
        bl_no: str | None = None
        if live:
            raw = str(live[-1].get("state"))
            picking_state = raw if raw in _PICKING_STATES else None  # pyright: ignore[reportAssignmentType]
            bl_no = next(
                (_str(p.get("x_bl_number")) for p in reversed(live) if p.get("x_bl_number")), None
            )
        elif outgoing:
            picking_state = "cancel"
        buyer = await self._buyer_record(buyer_id)
        flags = {f.strip().lower() for f in str(buyer.get("x_account_flags") or "").split(",")}
        term = _m2o_name(order.get("payment_term_id"))
        state = ErpOrderState(
            state="cancel" if order.get("state") == "cancel" else "sale",
            deposit_required=term != "L/C at sight",
            deposit_paid=bool(invoices)
            and invoices[0].get("payment_state") in ("paid", "in_payment"),
            picking_state=picking_state,
            credit_hold="credit_hold" in flags,
        )
        pol = pod = None
        events = []
        if bl_no:
            shipment = await self._logistics.get_shipment(bl_no)
            pol, pod = shipment.pol, shipment.pod
            events = await self._logistics.list_events(bl_no)
        status = derive_order_status(state, events, pol=pol, pod=pod)
        paid = sum(
            from_odoo(m["amount_total"], currency).amount_minor
            - from_odoo(m["amount_residual"], currency).amount_minor
            for m in invoices
        )
        refunded = sum(from_odoo(m["amount_total"], currency).amount_minor for m in refunds)
        return _OrderContext(
            record=order,
            currency=currency,
            status=status,
            invoices=invoices,
            refunds=refunds,
            paid_minor=paid,
            refunded_minor=refunded,
            bl_no=bl_no,
            pol=pol,
            pod=pod,
        )

    async def _lines(self, order: Record, currency: str) -> list[OrderLineView]:
        lines = await self._read("sale.order.line", _ids(order.get("order_line")), _LINE_FIELDS)
        skus = await self._skus([pid for ln in lines if (pid := _m2o(ln.get("product_id")))])
        views: list[OrderLineView] = []
        for ln in lines:
            pid = _m2o(ln.get("product_id"))
            if pid is None:
                continue  # section/note lines
            views.append(
                OrderLineView(
                    line_id=str(ln["id"]),
                    sku=skus.get(pid, str(pid)),
                    description=str(ln.get("name") or ""),
                    qty=_whole_qty(ln.get("product_uom_qty"), "product_uom_qty"),
                    unit_price=from_odoo(ln.get("price_unit") or 0.0, currency),
                    subtotal=from_odoo(ln.get("price_subtotal") or 0.0, currency),
                )
            )
        return views

    async def _skus(self, product_ids: list[int]) -> dict[int, str]:
        rows = await self._read("product.product", sorted(set(product_ids)), ("id", "default_code"))
        return {int(r["id"]): str(r.get("default_code") or r["id"]) for r in rows}

    async def _detail(self, buyer_id: str, ctx: _OrderContext) -> OrderDetail:
        o = ctx.record
        cur = ctx.currency
        return OrderDetail(
            so_no=str(o["name"]),
            po_no=_str(o.get("client_order_ref")),
            buyer_id=buyer_id,
            status=ctx.status,
            incoterm=await self._incoterm_code(o.get("incoterm")),
            payment_terms=_m2o_name(o.get("payment_term_id")),
            currency=cur,
            lines=await self._lines(o, cur),
            total=from_odoo(o.get("amount_total") or 0.0, cur),
            paid=Money(amount_minor=ctx.paid_minor, currency=cur),
            refunded=Money(amount_minor=ctx.refunded_minor, currency=cur),
            created_at=_dt(o.get("date_order")) or datetime.now(UTC),
            bl_no=ctx.bl_no,
            pol=ctx.pol,
            pod=ctx.pod,
            version=str(o.get("x_hl_version") or 1),
        )

    @staticmethod
    def _check_version(order: Record, expected_version: str) -> None:
        current = str(order.get("x_hl_version") or 1)
        if expected_version != current:
            raise Conflict(
                f"order {order.get('name')} changed (expected version {expected_version})",
                details={"current_version": current},
            )

    @staticmethod
    def _check_amount(ctx: _OrderContext, amount: Money) -> None:
        if amount.currency != ctx.currency:
            raise ValidationError(
                f"amount currency {amount.currency} differs from order currency {ctx.currency}"
            )
        if amount.amount_minor <= 0:
            raise ValidationError("amount must be positive")
        if ctx.refunded_minor + amount.amount_minor > ctx.paid_minor:
            raise ValidationError("refunded + credited total would exceed the paid amount")

    async def _reload(self, buyer_id: str, so_no: str) -> OrderDetail:
        order = await self._order_record(buyer_id, so_no)
        return await self._detail(buyer_id, await self._context(buyer_id, order))

    async def _bump(self, order: Record) -> str:
        await self._write("sale.order", [int(order["id"])], {})
        rows = await self._read("sale.order", [int(order["id"])], ("id", "x_hl_version"))
        return str(rows[0].get("x_hl_version") or 1)

    # --- reads -----------------------------------------------------------------------------
    async def find_contact_by_email(self, email: str) -> Contact | None:
        rows = await self._search_read(
            "res.partner",
            [
                ("email", "=ilike", email.strip()),
                ("is_company", "=", False),
                ("parent_id", "!=", False),
            ],
            _PARTNER_FIELDS,
            limit=1,
        )
        if not rows:
            return None
        return await self._contact(rows[0])

    async def _contact(self, row: Record) -> Contact:
        buyer_id = ""
        parent = _m2o(row.get("commercial_partner_id")) or _m2o(row.get("parent_id"))
        if parent is not None:
            buyers = await self._read("res.partner", [parent], ("id", "ref"))
            buyer_id = _str(buyers[0].get("ref")) or "" if buyers else ""
        return Contact(
            contact_id=_str(row.get("ref")) or str(row["id"]),
            buyer_id=buyer_id,
            name=str(row.get("name") or ""),
            email=str(row.get("email") or ""),
            phone=_str(row.get("phone")),
            role=_str(row.get("function")),
            verified=bool(row.get("x_support_verified")),
        )

    async def get_buyer(self, buyer_id: str) -> BuyerProfile:
        b = await self._buyer_record(buyer_id)
        flags = sorted(
            {f.strip().lower() for f in str(b.get("x_account_flags") or "").split(",") if f.strip()}
        )
        return BuyerProfile(
            buyer_id=buyer_id,
            company=str(b.get("name") or ""),
            country=str(b.get("country_code") or ""),
            currency=await self._currency_name(b.get("x_hl_currency_id")),
            payment_terms=_m2o_name(b.get("property_payment_term_id")) or "",
            lc_capable=b.get("x_lc_capable") is True,
            default_incoterm=await self._incoterm_code(b.get("x_hl_incoterm_id")),
            account_flags=flags,
        )

    async def list_orders(
        self,
        buyer_id: str,
        *,
        status: OrderStatus | None = None,
        since: datetime | None = None,
        limit: int = 20,
    ) -> list[OrderSummary]:
        if not 1 <= limit <= 20:
            raise ValidationError("limit must be between 1 and 20")
        domain: list[Any] = [
            ("partner_id.commercial_partner_id.ref", "=", buyer_id),
            ("state", "in", ["sale", "cancel"]),
        ]
        if since is not None:
            domain.append(("date_order", ">=", _odoo_dt(since)))
        rows = await self._search_read(
            "sale.order",
            domain,
            _ORDER_FIELDS,
            limit=None if status else limit,
            order="date_order desc, id desc",
        )
        result: list[OrderSummary] = []
        for o in rows:
            ctx = await self._context(buyer_id, o)
            if status is not None and ctx.status != status:
                continue
            result.append(
                OrderSummary(
                    so_no=str(o["name"]),
                    po_no=_str(o.get("client_order_ref")),
                    status=ctx.status,
                    total=from_odoo(o.get("amount_total") or 0.0, ctx.currency),
                    created_at=_dt(o.get("date_order")) or datetime.now(UTC),
                )
            )
            if len(result) >= limit:
                break
        return result

    async def get_order(self, buyer_id: str, ref: str) -> OrderDetail:
        order = await self._order_record(buyer_id, ref)
        return await self._detail(buyer_id, await self._context(buyer_id, order))

    async def get_invoices(self, buyer_id: str, so_no: str) -> list[InvoiceView]:
        order = await self._order_record(buyer_id, so_no)
        currency = await self._currency_name(order.get("currency_id"))
        invoices, refunds = await self._invoices(order)
        views: list[InvoiceView] = []
        for m in [*invoices, *refunds]:
            amount = from_odoo(m.get("amount_total") or 0.0, currency)
            residual = from_odoo(m.get("amount_residual") or 0.0, currency)
            state = str(m.get("payment_state") or "not_paid")
            if state not in ("not_paid", "in_payment", "paid", "partial", "reversed"):
                state = "not_paid"
            views.append(
                InvoiceView(
                    invoice_id=str(m["id"]),
                    number=str(m.get("name") or ""),
                    kind="credit_note" if m.get("move_type") == "out_refund" else "invoice",
                    amount=amount,
                    residual=residual,
                    paid=amount - residual,
                    invoice_date=_d(m.get("invoice_date")),
                    due_date=_d(m.get("invoice_date_due")),
                    payment_state=state,  # pyright: ignore[reportArgumentType]
                )
            )
        return views

    async def list_documents(self, buyer_id: str, so_no: str) -> list[DocumentView]:
        order = await self._order_record(buyer_id, so_no)
        rows = await self._search_read(
            "harborline.trade.document",
            [("order_id", "=", int(order["id"]))],
            _DOC_FIELDS,
            order="issued_at asc, id asc",
        )
        return [self._doc_view(r) for r in rows]

    @staticmethod
    def _doc_view(r: Record) -> DocumentView:
        return DocumentView(
            doc_id=str(r["id"]),
            doc_type=r["doc_type"],
            number=str(r.get("name") or ""),
            issued_at=_dt(r.get("issued_at")),
            sent_at=_dt(r.get("sent_at")),
            sent_to=_str(r.get("sent_to")),
        )

    async def get_product(self, sku: str) -> ProductView:
        rows = await self._search_read(
            "product.product", [("default_code", "=", sku)], _PRODUCT_FIELDS, limit=1
        )
        if not rows:
            raise NotFound(f"product {sku} not found")
        p = rows[0]
        certs = [c.strip() for c in str(p.get("x_certifications") or "").split(",") if c.strip()]
        return ProductView(
            sku=sku,
            description=str(p.get("name") or ""),
            hs_code=_str(p.get("x_hs_code")),
            moq=int(p.get("x_moq") or 0),
            carton_qty=int(p.get("x_carton_qty") or 0),
            certifications=certs,
            list_price=from_odoo(p.get("list_price") or 0.0, "USD"),
        )

    async def search_products(self, query: str, *, limit: int = 10) -> list[ProductSummary]:
        if not 1 <= limit <= 10:
            raise ValidationError("limit must be between 1 and 10")
        q = query.strip()
        rows = await self._search_read(
            "product.product",
            ["|", ("default_code", "ilike", q), ("name", "ilike", q)],
            ("id", "default_code", "name"),
            limit=limit,
            order="default_code asc",
        )
        return [
            ProductSummary(sku=str(r.get("default_code") or r["id"]), description=str(r["name"]))
            for r in rows
        ]

    async def get_claims(self, buyer_id: str, so_no: str) -> list[ClaimView]:
        order = await self._order_record(buyer_id, so_no)
        currency = await self._currency_name(order.get("currency_id"))
        rows = await self._search_read(
            "harborline.claim", [("order_id", "=", int(order["id"]))], _CLAIM_FIELDS, order="id asc"
        )
        return [await self._claim_view(r, str(order["name"]), currency) for r in rows]

    async def _claim_view(self, r: Record, so_no: str, currency: str) -> ClaimView:
        lines = await self._read(
            "harborline.claim.line", _ids(r.get("line_ids")), _CLAIM_LINE_FIELDS
        )
        skus = await self._skus([pid for ln in lines if (pid := _m2o(ln.get("product_id")))])
        return ClaimView(
            claim_id=str(r.get("name") or r["id"]),
            so_no=so_no,
            claim_type=r["claim_type"],
            status=r.get("state") or "draft",
            amount=from_odoo(r.get("amount_requested") or 0.0, currency),
            opened_at=_claim_opened_at(r),
            lines=[
                ClaimLineInput(
                    sku=skus.get(_m2o(ln.get("product_id")) or 0, ""),
                    qty_affected=_whole_qty(
                        ln.get("quantity"), "claim line quantity", positive=True
                    ),
                    amount=from_odoo(ln["amount"], currency) if ln.get("amount") else None,
                )
                for ln in lines
            ],
        )

    async def get_refund_history(self, buyer_id: str, so_no: str) -> list[RefundView]:
        order = await self._order_record(buyer_id, so_no)
        currency = await self._currency_name(order.get("currency_id"))
        _, refunds = await self._invoices(order)
        return [
            RefundView(
                refund_id=str(m["id"]),
                kind="refund" if m.get("x_hl_refund_kind") == "refund" else "credit_note",
                amount=from_odoo(m.get("amount_total") or 0.0, currency),
                status="posted",
                created_at=_dt(m.get("create_date")) or datetime.now(UTC),
                reason=_str(m.get("ref")),
            )
            for m in refunds
        ]

    async def get_fx_rate(
        self, from_currency: str, to_currency: str, on: date | None = None
    ) -> FxQuote:
        day = on or datetime.now(UTC).date()
        rate_from, as_of_from = await self._rate(from_currency, day)
        rate_to, as_of_to = await self._rate(to_currency, day)
        return FxQuote(
            from_currency=from_currency,
            to_currency=to_currency,
            rate=rate_to / rate_from,
            as_of=min(as_of_from, as_of_to),
        )

    async def _rate(self, currency: str, day: date) -> tuple[Decimal, date]:
        """Units of `currency` per 1 USD (the company currency) on `day`."""
        if currency == "USD":
            return Decimal(1), day
        rows = await self._search_read(
            "res.currency.rate",
            [("currency_id.name", "=", currency), ("name", "<=", day.isoformat())],
            ("rate", "name", "currency_id"),
            limit=1,
            order="name desc",
        )
        if not rows:
            raise ValidationError(f"no FX rate for {currency}")
        return Decimal(repr(float(rows[0]["rate"]))), _d(rows[0].get("name")) or day

    # --- writes ----------------------------------------------------------------------------
    async def create_claim(
        self,
        buyer_id: str,
        so_no: str,
        *,
        claim_type: ClaimType,
        lines: list[ClaimLineInput],
        description: str,
    ) -> ClaimView:
        order = await self._order_record(buyer_id, so_no)
        currency = await self._currency_name(order.get("currency_id"))
        if not lines:
            raise ValidationError("a claim needs at least one line")
        by_sku = {ln.sku: ln for ln in await self._lines(order, currency)}
        commands: list[Any] = []
        for ln in lines:
            line = by_sku.get(ln.sku)
            if line is None:
                raise ValidationError(f"sku {ln.sku} is not on order {so_no}")
            if ln.amount is not None and ln.amount.currency != currency:
                raise ValidationError("claim amount currency differs from order currency")
            commands.append(
                [
                    0,
                    0,
                    {
                        "order_line_id": int(line.line_id),
                        "quantity": ln.qty_affected,
                        "amount": to_odoo(ln.amount) if ln.amount else 0.0,
                    },
                ]
            )
        claim_id = await self._create(
            "harborline.claim",
            {
                "order_id": int(order["id"]),
                "claim_type": claim_type,
                "description": description,
                "state": "submitted",
                "line_ids": commands,
            },
        )
        rows = await self._read("harborline.claim", [claim_id], _CLAIM_FIELDS)
        return await self._claim_view(rows[0], so_no, currency)

    async def register_document_sent(
        self, buyer_id: str, so_no: str, *, doc_id: str, to_email: str, sent_at: datetime
    ) -> DocumentView:
        order = await self._order_record(buyer_id, so_no)
        docs = await self._search_read(
            "harborline.trade.document",
            [
                ("order_id", "=", int(order["id"])),
                ("id", "=", int(doc_id) if doc_id.isdigit() else 0),
            ],
            _DOC_FIELDS,
            limit=1,
        )
        if not docs:
            raise NotFound(f"document {doc_id} not found")
        contact = await self.find_contact_by_email(to_email)
        if contact is None or contact.buyer_id != buyer_id or not contact.verified:
            raise ValidationError("documents go only to verified contacts of the buyer")
        email = to_email.strip().lower()
        await self._write(
            "harborline.trade.document",
            [int(docs[0]["id"])],
            {"sent_at": _odoo_dt(sent_at), "sent_to": email},
        )
        rows = await self._read("harborline.trade.document", [int(docs[0]["id"])], _DOC_FIELDS)
        return self._doc_view(rows[0])

    async def change_order_lines(
        self, buyer_id: str, so_no: str, *, expected_version: str, changes: list[LineChange]
    ) -> OrderDetail:
        order = await self._order_record(buyer_id, so_no)
        self._check_version(order, expected_version)
        if not changes:
            raise ValidationError("no changes given")
        ctx = await self._context(buyer_id, order)
        if ctx.status in _NO_LINE_CHANGES:
            raise ValidationError("order lines can no longer be changed")
        by_sku = {ln.sku: ln for ln in await self._lines(order, ctx.currency)}
        commands: list[Any] = []
        for change in changes:
            line = by_sku.get(change.sku)
            if line is None:
                raise ValidationError(f"sku {change.sku} is not on order {so_no}")
            # Writing only the quantity makes Odoo re-price the line from the pricelist; pin the
            # agreed unit price (both fields: `technical_price_unit` feeds the recompute).
            price = to_odoo(line.unit_price)
            vals = {
                "product_uom_qty": change.new_qty,
                "price_unit": price,
                "technical_price_unit": price,
            }
            commands.append([1, int(line.line_id), vals])
        await self._write("sale.order", [int(order["id"])], {"order_line": commands})
        return await self._reload(buyer_id, so_no)

    async def cancel_order(
        self, buyer_id: str, so_no: str, *, expected_version: str, reason_code: str
    ) -> OrderDetail:
        order = await self._order_record(buyer_id, so_no)
        self._check_version(order, expected_version)
        ctx = await self._context(buyer_id, order)
        if ctx.status in _SHIPPED_OR_LATER or ctx.status == "CANCELLED":
            raise ValidationError(f"order in status {ctx.status} cannot be cancelled")
        await self._c.call("sale.order", "action_cancel", ids=[int(order["id"])])
        return await self._reload(buyer_id, so_no)

    async def _book_credit_note(
        self, ctx: _OrderContext, amount: Money, reason: str, kind: str
    ) -> Record:
        if not ctx.invoices:
            raise ValidationError(f"order {ctx.record['name']} has no invoice to credit")
        invoice = ctx.invoices[0]
        partner = _m2o(ctx.record.get("partner_id"))
        currency_id = _m2o(ctx.record.get("currency_id"))
        move_id = await self._create(
            "account.move",
            {
                "move_type": "out_refund",
                "partner_id": partner,
                "currency_id": currency_id,
                "x_hl_source_invoice_id": int(invoice["id"]),
                "invoice_origin": str(ctx.record["name"]),
                "ref": reason,
                "x_hl_refund_kind": kind,
                "invoice_line_ids": [
                    [
                        0,
                        0,
                        {
                            "name": reason,
                            "quantity": 1,
                            "price_unit": to_odoo(amount),
                            "tax_ids": [[6, 0, []]],
                        },
                    ]
                ],
            },
        )
        await self._c.call("account.move", "action_post", ids=[move_id])
        rows = await self._read("account.move", [move_id], _MOVE_FIELDS)
        return {**rows[0], "_invoice_number": str(invoice.get("name") or "")}

    async def create_credit_note(
        self, buyer_id: str, so_no: str, *, expected_version: str, amount: Money, reason: str
    ) -> CreditNoteResult:
        order = await self._order_record(buyer_id, so_no)
        self._check_version(order, expected_version)
        ctx = await self._context(buyer_id, order)
        self._check_amount(ctx, amount)
        move = await self._book_credit_note(ctx, amount, reason, "credit_note")
        version = await self._bump(order)
        return CreditNoteResult(
            credit_note_id=str(move["id"]),
            number=str(move.get("name") or ""),
            amount=amount,
            invoice_number=str(move["_invoice_number"]),
            order_version=version,
        )

    async def create_refund(
        self, buyer_id: str, so_no: str, *, expected_version: str, amount: Money, reason: str
    ) -> RefundView:
        order = await self._order_record(buyer_id, so_no)
        self._check_version(order, expected_version)
        ctx = await self._context(buyer_id, order)
        self._check_amount(ctx, amount)
        move = await self._book_credit_note(ctx, amount, reason, "refund")
        context = {
            "active_model": "account.move",
            "active_ids": [int(move["id"])],
            "dont_redirect_to_payments": True,
        }
        wizard = await self._create("account.payment.register", {}, context=context)
        await self._c.call(
            "account.payment.register", "action_create_payments", ids=[wizard], context=context
        )
        await self._bump(order)
        return RefundView(
            refund_id=str(move["id"]),
            kind="refund",
            amount=amount,
            status="posted",
            created_at=_dt(move.get("create_date")) or datetime.now(UTC),
            reason=reason,
        )

    async def create_rma(
        self,
        buyer_id: str,
        so_no: str,
        *,
        expected_version: str,
        lines: list[RmaLineInput],
        reason_code: str,
    ) -> RmaView:
        order = await self._order_record(buyer_id, so_no)
        self._check_version(order, expected_version)
        if not lines:
            raise ValidationError("an RMA needs at least one line")
        ctx = await self._context(buyer_id, order)
        known = {ln.sku: ln for ln in await self._lines(order, ctx.currency)}
        for ln in lines:
            line = known.get(ln.sku)
            if line is None:
                raise ValidationError(f"sku {ln.sku} is not on order {so_no}")
            if ln.qty > line.qty:
                raise ValidationError(f"return quantity for {ln.sku} exceeds the ordered quantity")
        buyer = await self._buyer_record(buyer_id)
        result: Any = await self._c.call(
            "sale.order",
            "hl_create_return",
            ids=[int(order["id"])],
            buyer_id=int(buyer["id"]),
            lines=[{"sku": ln.sku, "qty": ln.qty} for ln in lines],
            reason=reason_code,
        )
        rows = await self._read("sale.order", [int(order["id"])], ("id", "x_hl_version"))
        return RmaView(
            rma_id=str(result.get("name") or result.get("picking_id")),
            so_no=so_no,
            lines=list(lines),
            state=str(result.get("state") or ""),
            order_version=str(rows[0].get("x_hl_version") or 1),
        )

    async def update_contact(
        self,
        buyer_id: str,
        contact_id: str,
        *,
        name: str | None = None,
        phone: str | None = None,
        role: str | None = None,
    ) -> Contact:
        rows = await self._search_read(
            "res.partner",
            [
                ("ref", "=", contact_id),
                ("is_company", "=", False),
                ("commercial_partner_id.ref", "=", buyer_id),
            ],
            _PARTNER_FIELDS,
            limit=1,
        )
        if not rows:
            raise NotFound(f"contact {contact_id} not found")
        if not (name or phone or role):
            raise ValidationError("nothing to update")
        params: dict[str, Any] = {
            k: v for k, v in (("name", name), ("phone", phone), ("function", role)) if v
        }
        buyer = await self._buyer_record(buyer_id)
        await self._c.call(
            "res.partner",
            "hl_update_contact",
            ids=[int(rows[0]["id"])],
            buyer_id=int(buyer["id"]),
            **params,
        )
        updated = await self._read("res.partner", [int(rows[0]["id"])], _PARTNER_FIELDS)
        return await self._contact(updated[0])


class _OrderContext:
    __slots__ = (
        "bl_no",
        "currency",
        "invoices",
        "paid_minor",
        "pod",
        "pol",
        "record",
        "refunded_minor",
        "refunds",
        "status",
    )

    def __init__(
        self,
        *,
        record: Record,
        currency: str,
        status: OrderStatus,
        invoices: list[Record],
        refunds: list[Record],
        paid_minor: int,
        refunded_minor: int,
        bl_no: str | None,
        pol: str | None,
        pod: str | None,
    ) -> None:
        self.record = record
        self.currency = currency
        self.status: OrderStatus = status
        self.invoices = invoices
        self.refunds = refunds
        self.paid_minor = paid_minor
        self.refunded_minor = refunded_minor
        self.bl_no = bl_no
        self.pol = pol
        self.pod = pod


__all__ = ["FIELDS_USED", "OdooAdapter"]
