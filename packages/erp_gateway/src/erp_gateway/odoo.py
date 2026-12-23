"""`ErpGateway` over Odoo 19 JSON-2 (contracts/erp-integration.md §2 to §6, §10).

Reads use `search_read` / `read`. Every write is ONE call to a buyer-scoped addon helper
(`hl_create_claim`, `hl_register_document_sent`, `hl_change_order_lines`, `hl_cancel_order`,
`hl_book_credit_note`, `hl_book_refund`, `hl_create_return`, `hl_update_contact`) that takes
`idempotency_key` + `payload_hash` and writes the business change and its
`harborline.idempotency.log` row in the same transaction (erp-integration.md §11). Before the
version check the adapter looks the key up in the ledger: a duplicate returns the stored result
(even when the order moved on), a reuse with other arguments is rejected. Every field used is
listed in `FIELDS_USED` and checked against `contracts/odoo-fields.snapshot.json` by a unit test
(never from memory).
"""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, cast

from common.errors import Conflict, NotFound, ValidationError
from common.money import Money
from erp_gateway.idempotency import booking_args, cancel_args, payload_hash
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
from erp_gateway.money import from_odoo, to_odoo
from erp_gateway.status import (
    ErpOrderState,
    Milestone,
    OrderStatus,
    PickingState,
    derive_order_status,
)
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
    "partner_shipping_id",  # M6.2a: ship-to country and consignee
    "order_line",
    "invoice_ids",
    "picking_ids",
    "x_hl_version",
)
_SHIP_TO_FIELDS = ("id", "name", "commercial_company_name", "country_code")  # M6.2a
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
    "x_hl_fee_for_order_id",  # set on the cancellation-fee invoice only (M2 gate R2)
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
_LEDGER = "harborline.idempotency.log"
_LEDGER_FIELDS = (
    "id",
    "key",
    "operation",
    "res_model",
    "res_ids",
    "payload_hash",
    "result",
    "create_date",
)
# The ledger stores the addon helper's name; the port speaks in gateway operations.
_OPERATION_OF_HELPER: dict[str, str] = {
    "hl_create_claim": "create_claim",
    "hl_register_document_sent": "register_document_sent",
    "hl_change_order_lines": "change_order_lines",
    "hl_cancel_order": "cancel_order",
    "hl_book_credit_note": "create_credit_note",
    "hl_book_refund": "create_refund",
    "hl_create_return": "create_rma",
    "hl_update_contact": "update_contact",
}
# Raised by a helper when `expected_version` no longer matches (checked after the ledger).
_VERSION_CONFLICT = re.compile(r"hl_version_conflict\b.*?current_version=(\w+)")

FIELDS_USED: dict[str, tuple[str, ...]] = {
    "res.partner": (*_PARTNER_FIELDS, "commercial_company_name"),
    "sale.order": _ORDER_FIELDS,
    "sale.order.line": (*_LINE_FIELDS, "order_id", "technical_price_unit"),
    "account.move": (
        *_MOVE_FIELDS,
        "x_hl_claim_id",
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
    _LEDGER: _LEDGER_FIELDS,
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


# Rows asked for in the contact lookup; reaching it means the answer may be cut off (None).
_CONTACT_MATCH_LIMIT = 10


def _like_literal(value: str) -> str:
    """`value` as an `=ilike` operand that matches only itself. Odoo hands the operand to
    PostgreSQL ILIKE unchanged (`odoo/orm/fields.py`, operator `like`), where `%` and `_` are
    wildcards and backslash is the escape character; same rule as `odoo.tools.sql.escape_psql`."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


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

    async def _helper(
        self,
        model: str,
        method: str,
        record_id: int,
        *,
        buyer_partner_id: int,
        key: str,
        phash: str,
        **params: Any,
    ) -> Record:
        """One idempotent addon helper call; returns the helper's (ledger) result dict."""
        try:
            result: Any = await self._c.call(
                model,
                method,
                ids=[record_id],
                buyer_id=buyer_partner_id,
                idempotency_key=key,
                payload_hash=phash,
                **params,
            )
        except ValidationError as exc:
            m = _VERSION_CONFLICT.search(exc.message)
            if m is None:
                raise
            raise Conflict(
                f"record {record_id} changed since it was read",
                details={"current_version": m.group(1)},
            ) from None
        if not isinstance(result, dict):
            raise ValidationError(f"{model}.{method} returned no result")
        return cast(Record, result)

    async def _ledger_hit(self, key: str, phash: str) -> Record | None:
        """The stored result for `key`, or None if the key is new. The ledger is consulted
        before the version check, so a retry of an applied write is never a Conflict."""
        if not key:
            raise ValidationError("idempotency_key is required")
        record = await self.lookup_idempotency(key)
        if record is None:
            return None
        if record.payload_hash != phash:
            raise ValidationError(
                "idempotency_key_reuse: the key was used with a different payload",
                details={"idempotency_key": key},
            )
        return record.result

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
        events: list[Milestone] = []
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
            milestones=events,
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

    async def _ship_to(self, order: Record) -> tuple[str | None, str | None]:
        """M6.2a: (ISO country code, consignee) of the order's ship-to partner
        (`partner_shipping_id`): the partner's `country_code` and its company name
        (`commercial_company_name`, else `name`); (None, None) without one."""
        pid = _m2o(order.get("partner_shipping_id"))
        if pid is None:
            return None, None
        rows = await self._read("res.partner", [pid], _SHIP_TO_FIELDS)
        if not rows:
            return None, None
        row = rows[0]
        return _str(row.get("country_code")), _str(
            row.get("commercial_company_name") or row.get("name")
        )

    async def _detail(self, buyer_id: str, ctx: _OrderContext) -> OrderDetail:
        o = ctx.record
        cur = ctx.currency
        ship_to_country, consignee = await self._ship_to(o)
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
            milestones=ctx.milestones,
            ship_to_country=ship_to_country,
            consignee=consignee,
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

    # --- reads -----------------------------------------------------------------------------
    async def find_contact_by_email(self, email: str) -> Contact | None:
        """The one contact whose stored address equals `email` (case and outer whitespace
        aside). The address is never a pattern: `=ilike` wildcards are escaped, and the stored
        address of every returned row is compared here as well. Two different contacts with
        the same address give None (fail closed: the sender cannot be told apart)."""
        needle = email.strip().lower()
        if not needle:
            return None
        rows = await self._search_read(
            "res.partner",
            [
                ("email", "=ilike", _like_literal(needle)),
                ("is_company", "=", False),
                ("parent_id", "!=", False),
            ],
            _PARTNER_FIELDS,
            limit=_CONTACT_MATCH_LIMIT,
            order="id",
        )
        exact = [r for r in rows if (_str(r.get("email")) or "").strip().lower() == needle]
        if len(exact) != 1 or len(rows) >= _CONTACT_MATCH_LIMIT:
            return None
        return await self._contact(exact[0])

    async def list_verified_contact_emails(self) -> list[str]:
        """The address of every verified contact person of a buyer (M6.2a, look-alike check)."""
        rows = await self._search_read(
            "res.partner",
            [
                ("is_company", "=", False),
                ("parent_id", "!=", False),
                ("commercial_partner_id.ref", "!=", False),
                ("x_support_verified", "=", True),
                ("email", "!=", False),
            ],
            ("id", "email"),
            order="id",
        )
        emails = ((_str(r.get("email")) or "").strip().lower() for r in rows)
        return sorted(e for e in emails if e)

    async def get_contact(self, buyer_id: str, contact_id: str) -> Contact:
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
                    purpose=(
                        "cancellation_fee"
                        if _m2o(m.get("x_hl_fee_for_order_id")) is not None
                        else "sale"
                    ),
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
        # Σ posted credit notes / refunds booked against the claim (M2 gate G1)
        payouts = await self._search_read(
            "account.move",
            [
                ("move_type", "=", "out_refund"),
                ("state", "=", "posted"),
                ("x_hl_claim_id", "=", int(r["id"])),
            ],
            ("id", "amount_total"),
        )
        credited = sum(
            from_odoo(m.get("amount_total") or 0.0, currency).amount_minor for m in payouts
        )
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
            credited=Money(amount_minor=credited, currency=currency),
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

    # --- idempotency ledger ------------------------------------------------------------------
    async def lookup_idempotency(self, key: str) -> IdempotencyRecord | None:
        rows = await self._search_read(_LEDGER, [("key", "=", key)], _LEDGER_FIELDS, limit=1)
        if not rows:
            return None
        row = rows[0]
        created = _dt(row.get("create_date"))
        if created is None:
            raise ValidationError(f"idempotency record {key}: create_date is missing")
        try:
            res_ids: Any = json.loads(str(row.get("res_ids") or "[]"))
            result: Any = json.loads(str(row.get("result") or "{}"))
        except ValueError:
            raise ValidationError(f"idempotency record {key} is not valid JSON") from None
        if not isinstance(res_ids, list) or not isinstance(result, dict):
            raise ValidationError(f"idempotency record {key} has an unexpected shape")
        operation = str(row.get("operation") or "")
        result = cast(dict[str, Any], result)
        if result.get("fee_invoice_id") is not None:
            # ids are opaque strings at the port (InvoiceView.invoice_id)
            result = {**result, "fee_invoice_id": str(result["fee_invoice_id"])}
        return IdempotencyRecord(
            key=str(row["key"]),
            operation=_OPERATION_OF_HELPER.get(operation, operation),
            res_model=str(row.get("res_model") or ""),
            res_ids=[str(i) for i in cast(list[Any], res_ids)],
            payload_hash=str(row.get("payload_hash") or ""),
            result=result,
            created_at=created,
        )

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
        order = await self._order_record(buyer_id, so_no)
        currency = await self._currency_name(order.get("currency_id"))
        phash = payload_hash(
            "create_claim",
            buyer_id,
            {"so_no": so_no, "claim_type": claim_type, "lines": lines, "description": description},
        )
        result = await self._ledger_hit(idempotency_key, phash)
        if result is None:
            if not lines:
                raise ValidationError("a claim needs at least one line")
            by_sku = {ln.sku: ln for ln in await self._lines(order, currency)}
            payload: list[Record] = []
            for ln in lines:
                line = by_sku.get(ln.sku)
                if line is None:
                    raise ValidationError(f"sku {ln.sku} is not on order {so_no}")
                if ln.amount is not None and ln.amount.currency != currency:
                    raise ValidationError("claim amount currency differs from order currency")
                payload.append(
                    {
                        "order_line_id": int(line.line_id),
                        "quantity": ln.qty_affected,
                        "amount": to_odoo(ln.amount) if ln.amount else 0.0,
                    }
                )
            buyer = await self._buyer_record(buyer_id)
            result = await self._helper(
                "sale.order",
                "hl_create_claim",
                int(order["id"]),
                buyer_partner_id=int(buyer["id"]),
                key=idempotency_key,
                phash=phash,
                claim_type=claim_type,
                lines=payload,
                description=description,
            )
        rows = await self._read("harborline.claim", [int(result["claim_id"])], _CLAIM_FIELDS)
        if not rows:
            raise NotFound(f"claim {result['claim_id']} not found")
        return await self._claim_view(rows[0], str(order["name"]), currency)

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
        order = await self._order_record(buyer_id, so_no)
        phash = payload_hash(
            "register_document_sent",
            buyer_id,
            {"so_no": so_no, "doc_id": doc_id, "to_email": to_email, "sent_at": sent_at},
        )
        result = await self._ledger_hit(idempotency_key, phash)
        if result is None:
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
            buyer = await self._buyer_record(buyer_id)
            result = await self._helper(
                "sale.order",
                "hl_register_document_sent",
                int(order["id"]),
                buyer_partner_id=int(buyer["id"]),
                key=idempotency_key,
                phash=phash,
                doc_id=int(docs[0]["id"]),
                to_email=to_email.strip().lower(),
                sent_at=_odoo_dt(sent_at),
            )
        rows = await self._read("harborline.trade.document", [int(result["doc_id"])], _DOC_FIELDS)
        if not rows:
            raise NotFound(f"document {doc_id} not found")
        view = self._doc_view(rows[0])
        # A duplicate reports what was registered then, not a later resend.
        stored = {k: result[k] for k in ("sent_at", "sent_to") if result.get(k)}
        if stored:
            view = view.model_copy(
                update={
                    "sent_at": _dt(stored.get("sent_at")) or view.sent_at,
                    "sent_to": _str(stored.get("sent_to")) or view.sent_to,
                }
            )
        return view

    async def change_order_lines(
        self,
        buyer_id: str,
        so_no: str,
        *,
        expected_version: str,
        changes: list[LineChange],
        idempotency_key: str,
    ) -> OrderDetail:
        order = await self._order_record(buyer_id, so_no)
        phash = payload_hash("change_order_lines", buyer_id, {"so_no": so_no, "changes": changes})
        if await self._ledger_hit(idempotency_key, phash) is None:
            self._check_version(order, expected_version)
            if not changes:
                raise ValidationError("no changes given")
            ctx = await self._context(buyer_id, order)
            if ctx.status in _NO_LINE_CHANGES:
                raise ValidationError("order lines can no longer be changed")
            by_sku = {ln.sku: ln for ln in await self._lines(order, ctx.currency)}
            payload: list[Record] = []
            for change in changes:
                line = by_sku.get(change.sku)
                if line is None:
                    raise ValidationError(f"sku {change.sku} is not on order {so_no}")
                # Writing only the quantity makes Odoo re-price the line from the pricelist; the
                # helper pins the agreed unit price (`price_unit` and `technical_price_unit`).
                payload.append(
                    {
                        "line_id": int(line.line_id),
                        "qty": change.new_qty,
                        "price_unit": to_odoo(line.unit_price),
                    }
                )
            buyer = await self._buyer_record(buyer_id)
            await self._helper(
                "sale.order",
                "hl_change_order_lines",
                int(order["id"]),
                buyer_partner_id=int(buyer["id"]),
                key=idempotency_key,
                phash=phash,
                expected_version=expected_version,
                changes=payload,
            )
        return await self._reload(buyer_id, so_no)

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
        order = await self._order_record(buyer_id, so_no)
        phash = payload_hash("cancel_order", buyer_id, cancel_args(so_no, reason_code, fee))
        if await self._ledger_hit(idempotency_key, phash) is None:
            self._check_version(order, expected_version)
            ctx = await self._context(buyer_id, order)
            fee_param: dict[str, Any] = {}
            if fee is not None and fee.amount_minor != 0:
                if fee.currency != ctx.currency:
                    raise ValidationError(
                        f"fee currency {fee.currency} differs from order currency {ctx.currency}"
                    )
                if fee.amount_minor < 0:
                    raise ValidationError("the cancellation fee cannot be negative")
                fee_param["fee"] = to_odoo(fee)
            if ctx.status in _SHIPPED_OR_LATER or ctx.status == "CANCELLED":
                raise ValidationError(f"order in status {ctx.status} cannot be cancelled")
            buyer = await self._buyer_record(buyer_id)
            await self._helper(
                "sale.order",
                "hl_cancel_order",
                int(order["id"]),
                buyer_partner_id=int(buyer["id"]),
                key=idempotency_key,
                phash=phash,
                expected_version=expected_version,
                reason_code=reason_code,
                **fee_param,
            )
        return await self._reload(buyer_id, so_no)

    async def _book(
        self,
        method: str,
        operation: str,
        buyer_id: str,
        so_no: str,
        *,
        expected_version: str,
        amount: Money,
        reason: str,
        key: str,
        claim_id: str | None,
    ) -> tuple[Record, Record]:
        """Credit note or cash refund via one helper call: (helper result, the posted move).
        With `claim_id` the addon caps the claim's payouts in the same transaction (G1)."""
        order = await self._order_record(buyer_id, so_no)
        phash = payload_hash(operation, buyer_id, booking_args(so_no, amount, reason, claim_id))
        result = await self._ledger_hit(key, phash)
        if result is None:
            self._check_version(order, expected_version)
            ctx = await self._context(buyer_id, order)
            self._check_amount(ctx, amount)
            claim_param: dict[str, Any] = {}
            if claim_id is not None:
                claims = await self._search_read(
                    "harborline.claim",
                    [("name", "=", claim_id), ("order_id", "=", int(order["id"]))],
                    ("id",),
                    limit=1,
                )
                if not claims:
                    raise NotFound(f"claim {claim_id} not found on order {order['name']}")
                claim_param["claim_id"] = int(claims[0]["id"])
            if not ctx.invoices:
                raise ValidationError(f"order {order['name']} has no invoice to credit")
            buyer = await self._buyer_record(buyer_id)
            result = await self._helper(
                "sale.order",
                method,
                int(order["id"]),
                buyer_partner_id=int(buyer["id"]),
                key=key,
                phash=phash,
                expected_version=expected_version,
                amount=to_odoo(amount),
                reason=reason,
                source_invoice_id=int(ctx.invoices[0]["id"]),  # the earliest posted invoice
                **claim_param,
            )
        moves = await self._read("account.move", [int(result["move_id"])], _MOVE_FIELDS)
        if not moves:
            raise NotFound(f"credit note {result['move_id']} not found")
        return result, moves[0]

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
        result, move = await self._book(
            "hl_book_credit_note",
            "create_credit_note",
            buyer_id,
            so_no,
            expected_version=expected_version,
            amount=amount,
            reason=reason,
            key=idempotency_key,
            claim_id=claim_id,
        )
        source = _m2o(move.get("x_hl_source_invoice_id"))
        invoices = await self._read("account.move", [source] if source else [], ("id", "name"))
        return CreditNoteResult(
            credit_note_id=str(move["id"]),
            number=str(move.get("name") or ""),
            amount=amount,
            invoice_number=str(invoices[0].get("name") or "") if invoices else "",
            order_version=str(result["order_version"]),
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
        _, move = await self._book(
            "hl_book_refund",
            "create_refund",
            buyer_id,
            so_no,
            expected_version=expected_version,
            amount=amount,
            reason=reason,
            key=idempotency_key,
            claim_id=claim_id,
        )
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
        idempotency_key: str,
    ) -> RmaView:
        order = await self._order_record(buyer_id, so_no)
        phash = payload_hash(
            "create_rma", buyer_id, {"so_no": so_no, "lines": lines, "reason_code": reason_code}
        )
        result = await self._ledger_hit(idempotency_key, phash)
        if result is None:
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
                    raise ValidationError(
                        f"return quantity for {ln.sku} exceeds the ordered quantity"
                    )
            buyer = await self._buyer_record(buyer_id)
            result = await self._helper(
                "sale.order",
                "hl_create_return",
                int(order["id"]),
                buyer_partner_id=int(buyer["id"]),
                key=idempotency_key,
                phash=phash,
                expected_version=expected_version,
                lines=[{"sku": ln.sku, "qty": ln.qty} for ln in lines],
                reason=reason_code,
            )
        version = result.get("order_version")
        if version is None:
            rows = await self._read("sale.order", [int(order["id"])], ("id", "x_hl_version"))
            version = rows[0].get("x_hl_version") or 1
        return RmaView(
            rma_id=str(result.get("name") or result.get("picking_id")),
            so_no=so_no,
            lines=list(lines),
            state=str(result.get("state") or ""),
            order_version=str(version),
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
        phash = payload_hash(
            "update_contact",
            buyer_id,
            {"contact_id": contact_id, "name": name, "phone": phone, "role": role},
        )
        result = await self._ledger_hit(idempotency_key, phash)
        if result is None:
            if not (name or phone or role):
                raise ValidationError("nothing to update")
            params: dict[str, Any] = {
                k: v for k, v in (("name", name), ("phone", phone), ("function", role)) if v
            }
            buyer = await self._buyer_record(buyer_id)
            result = await self._helper(
                "res.partner",
                "hl_update_contact",
                int(rows[0]["id"]),
                buyer_partner_id=int(buyer["id"]),
                key=idempotency_key,
                phash=phash,
                **params,
            )
        updated = await self._read("res.partner", [int(rows[0]["id"])], _PARTNER_FIELDS)
        # A duplicate reports the values written then, not later edits by someone else.
        stored = {k: result[k] for k in ("name", "phone", "function") if k in result}
        return await self._contact({**updated[0], **stored})


class _OrderContext:
    __slots__ = (
        "bl_no",
        "currency",
        "invoices",
        "milestones",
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
        milestones: list[Milestone],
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
        self.milestones = milestones


__all__ = ["FIELDS_USED", "OdooAdapter"]
