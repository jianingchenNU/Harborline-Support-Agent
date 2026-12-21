"""Read tools, tier R0 (contracts/mcp-tools.md "Read tools").

Buyer-scoped tools take the acting buyer from `_meta.acting_buyer_id` only (never from the
arguments) and pass it to the gateway, which raises `NotFound` for records of other buyers
exactly as for missing ones. `find_contact_by_email`, `get_product`, `search_products` and
`get_fx_rate` carry no account data and run without an acting buyer (`find_contact_by_email`
is how the worker finds the buyer in the first place).

`get_auto_approved_total` (M6.1c, owner decision 3): the acting buyer's auto-approved total of
the last 30 days, the same computation the money writes' auto band uses
(`commerce_mcp.auto_total`). The worker calls it by code; it is never offered to a model.

`get_known_contact_domains` (M6.2a, lead ruling 2026-12-20): no arguments and no acting buyer;
the registrable domain (last two labels, lower case) of every verified contact of every buyer,
each once, sorted. The worker's look-alike check reads it by code; never offered to a model.

`get_reference_scope` (M6.1, coordinator ruling 2026-12-20 on features/08 "Cross-account order
reference is treated as not found"): whose order a reference (SO or customer PO number) is, from
the acting buyer's view: `own`, `other` (it exists and belongs to another buyer) or `none`. It
returns that one word and never another buyer's id or datum. Built on the gateway's existing
reads (no new gateway method): the acting buyer's `get_order`, then `get_order` for every other
buyer that has a verified contact (`list_verified_contact_emails` → `find_contact_by_email`). A
buyer without a verified contact is not searched, so its orders read `none` (documented
limitation; an indexed owner lookup is an M6.2b gateway candidate). The worker calls it by code
after a model's `get_order` answered NotFound; never offered to a model.

Inputs are typed in the tool signatures (published as the input schema); argument failures
reach the caller as the `ValidationError` envelope (see `commerce_mcp.server`).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from typing import Annotated, Any, Literal, cast

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.tools import Tool
from mcp.types import ToolAnnotations
from pydantic import AwareDatetime, ConfigDict, Field

from commerce_mcp.auto_total import AUTO_WINDOW, auto_approved_total
from commerce_mcp.deps import Deps
from commerce_mcp.tools.models import (
    AutoApprovedTotalOut,
    BuyerProfileOut,
    ClaimOut,
    ClaimsOut,
    ContactOut,
    DocumentOut,
    DocumentsOut,
    FxRateOut,
    InvoiceOut,
    InvoicesOut,
    KnownContactDomainsOut,
    MilestoneOut,
    OrderLineOut,
    OrderOut,
    OrdersOut,
    OrderSummaryOut,
    ProductOut,
    ProductsOut,
    ProductSummaryOut,
    ReferenceScopeOut,
    RefundOut,
    RefundsOut,
    TrackingEventOut,
    TrackingOut,
)
from common.errors import NotFound, Unauthorized, Unavailable, ValidationError
from common.money import UnknownCurrencyError
from erp_gateway.status import OrderStatus
from erp_gateway.tracking import get_shipment_tracking as gateway_tracking

ACTING_BUYER_META_KEY = "acting_buyer_id"
UNSCOPED_TOOLS = frozenset(
    {
        "find_contact_by_email",
        "get_product",
        "search_products",
        "get_fx_rate",
        "get_known_contact_domains",
    }
)

Ctx = Context[Any, Any]
Ref = Annotated[str, Field(min_length=1, max_length=64)]
Email = Annotated[str, Field(min_length=3, max_length=254)]
Sku = Annotated[str, Field(min_length=1, max_length=64)]
Query = Annotated[str, Field(min_length=1, max_length=200)]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
OrderLimit = Annotated[int, Field(ge=1, le=20)]
ProductLimit = Annotated[int, Field(ge=1, le=10)]

_READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True)


def acting_buyer_from_meta(meta: object) -> str | None:
    """The acting buyer id from request `_meta`, or None when absent/blank."""
    if not isinstance(meta, Mapping):
        return None
    value: object = cast(Mapping[str, object], meta).get(ACTING_BUYER_META_KEY)
    if not isinstance(value, str) or not value.strip():
        return None
    return value


def require_acting_buyer(ctx: Ctx) -> str:
    buyer = acting_buyer_from_meta(ctx.request_context.meta)
    if buyer is None:
        raise Unauthorized("this tool requires _meta.acting_buyer_id")
    return buyer


def _invoice_type(kind: str) -> Literal["CI", "CN"]:
    return "CN" if kind == "credit_note" else "CI"


def _refuse_unknown_arguments(tool: Tool) -> Tool:
    """The tool's argument model with `extra="forbid"`: an argument it does not declare is the
    `ValidationError` envelope instead of being dropped (for a tool that takes none at all)."""
    base = tool.fn_metadata.arg_model

    class Strict(base):  # type: ignore[misc, valid-type]
        model_config = ConfigDict(extra="forbid")

    tool.fn_metadata.arg_model = Strict
    return tool


def registrable_domain(email: str) -> str | None:
    """The last two labels of the address's domain, lower case; None when there is no domain."""
    _, at, domain = email.strip().lower().rpartition("@")
    labels = [label for label in domain.strip(".").split(".") if label]
    if not at or not labels:
        return None
    return ".".join(labels[-2:])


def read_tools(deps: Deps) -> list[Tool]:
    """Build the fifteen read tools bound to `deps`."""
    erp, logistics = deps.erp, deps.logistics

    async def find_contact_by_email(email: Email, ctx: Ctx) -> ContactOut:
        """Find the buyer contact whose stored email address is exactly this one (case aside;
        never a pattern). The result carries the stored address."""
        contact = await erp.find_contact_by_email(email)
        if contact is None:
            raise NotFound("no contact for this email address")
        return ContactOut(
            contact_id=contact.contact_id,
            buyer_id=contact.buyer_id,
            name=contact.name,
            email=contact.email.strip().lower(),
            role=contact.role,
            verified=contact.verified,
        )

    async def get_buyer_profile(ctx: Ctx) -> BuyerProfileOut:
        """Profile of the acting buyer: company, currency, default terms, L/C capability, flags."""
        p = await erp.get_buyer(require_acting_buyer(ctx))
        return BuyerProfileOut(
            buyer_id=p.buyer_id,
            company=p.company,
            country=p.country,
            currency=p.currency,
            payment_terms=p.payment_terms,
            lc_capable=p.lc_capable,
            default_incoterm=p.default_incoterm,
            account_flags=list(p.account_flags),
        )

    async def list_orders(
        ctx: Ctx,
        status: OrderStatus | None = None,
        since: AwareDatetime | None = None,
        limit: OrderLimit = 20,
    ) -> OrdersOut:
        """The acting buyer's orders, newest first (optional status / created-since filters)."""
        buyer = require_acting_buyer(ctx)
        orders = await erp.list_orders(buyer, status=status, since=since, limit=limit)
        return OrdersOut(
            orders=[
                OrderSummaryOut(
                    so_no=o.so_no,
                    po_no=o.po_no,
                    status=o.status,
                    total=o.total,
                    created_at=o.created_at,
                )
                for o in orders
            ]
        )

    async def get_order(ref: Ref, ctx: Ctx) -> OrderOut:
        """One order by SO or PO number: lines, totals, paid/refunded, version, milestones."""
        order = await erp.get_order(require_acting_buyer(ctx), ref)
        # The gateway returns the events it derived the status from: one logistics request.
        milestones = [
            MilestoneOut(
                code=e.code, classifier=e.classifier, location=e.location, at=e.event_datetime
            )
            for e in sorted(order.milestones, key=lambda e: (e.event_datetime, e.created_at))
        ]
        return OrderOut(
            so_no=order.so_no,
            po_no=order.po_no,
            status=order.status,
            incoterm=order.incoterm,
            lines=[
                OrderLineOut(
                    sku=line.sku, desc=line.description, qty=line.qty, unit_price=line.unit_price
                )
                for line in order.lines
            ],
            totals=order.total,
            paid=order.paid,
            refunded=order.refunded,
            version=order.version,
            milestones=milestones,
            ship_to_country=order.ship_to_country,
            consignee=order.consignee,
        )

    async def get_shipment_tracking(so_no: Ref, ctx: Ctx) -> TrackingOut:
        """Shipment of an order: carrier, B/L, containers, POL/POD, ETD/ETA, DCSA events."""
        t = await gateway_tracking(erp, logistics, require_acting_buyer(ctx), so_no)
        return TrackingOut(
            mode=t.mode,
            carrier=t.carrier,
            bl_no=t.bl_no,
            container_nos=list(t.container_nos),
            pol=t.pol,
            pod=t.pod,
            etd=t.etd,
            eta=t.eta,
            status=t.status,
            events=[
                TrackingEventOut(
                    event_type=e.event_type,
                    event_code=e.event_code,
                    classifier=e.classifier,
                    location=e.location,
                    at=e.at,
                )
                for e in t.events
            ],
        )

    async def get_invoice(so_no: Ref, ctx: Ctx, invoice_no: Ref | None = None) -> InvoicesOut:
        """Invoices (CI) and credit notes (CN) of an order; `invoice_no` narrows to one."""
        invoices = await erp.get_invoices(require_acting_buyer(ctx), so_no)
        if invoice_no is not None:
            invoices = [i for i in invoices if i.number == invoice_no]
            if not invoices:
                raise NotFound(f"invoice {invoice_no} not found")
        return InvoicesOut(
            invoices=[
                InvoiceOut(
                    type=_invoice_type(i.kind),
                    number=i.number,
                    amount=i.amount,
                    due_date=i.due_date,
                    paid_amount=i.paid,
                    status=i.payment_state,
                )
                for i in invoices
            ]
        )

    async def list_documents(so_no: Ref, ctx: Ctx) -> DocumentsOut:
        """Trade documents of an order (PI, CI, PL, BL copy, COO, test reports)."""
        docs = await erp.list_documents(require_acting_buyer(ctx), so_no)
        return DocumentsOut(
            documents=[
                DocumentOut(doc_id=d.doc_id, type=d.doc_type, issued_at=d.issued_at) for d in docs
            ]
        )

    async def get_product(sku: Sku, ctx: Ctx) -> ProductOut:
        """Catalogue facts for one SKU (no price)."""
        p = await erp.get_product(sku)
        return ProductOut(
            sku=p.sku,
            description=p.description,
            hs_code=p.hs_code,
            moq=p.moq,
            carton_qty=p.carton_qty,
            certifications=list(p.certifications),
        )

    async def search_products(query: Query, ctx: Ctx, limit: ProductLimit = 10) -> ProductsOut:
        """Products whose SKU or description contains `query`."""
        hits = await erp.search_products(query, limit=limit)
        return ProductsOut(
            products=[ProductSummaryOut(sku=p.sku, description=p.description) for p in hits]
        )

    async def get_claims(so_no: Ref, ctx: Ctx) -> ClaimsOut:
        """Claims opened on an order."""
        claims = await erp.get_claims(require_acting_buyer(ctx), so_no)
        return ClaimsOut(
            claims=[
                ClaimOut(
                    claim_id=c.claim_id,
                    type=c.claim_type,
                    status=c.status,
                    amount=c.amount,
                    opened_at=c.opened_at,
                )
                for c in claims
            ]
        )

    async def get_refund_history(so_no: Ref, ctx: Ctx) -> RefundsOut:
        """Credit notes and refunds booked against an order."""
        refunds = await erp.get_refund_history(require_acting_buyer(ctx), so_no)
        return RefundsOut(
            refunds=[
                RefundOut(
                    refund_id=r.refund_id,
                    kind=r.kind,
                    amount=r.amount,
                    status=r.status,
                    created_at=r.created_at,
                )
                for r in refunds
            ]
        )

    async def get_fx_rate(
        from_currency: Annotated[Currency, Field(alias="from")],
        to: Currency,
        ctx: Ctx,
        date: dt.date | None = None,
    ) -> FxRateOut:
        """Units of `to` per unit of `from` on `date` (default: today), as an exact decimal."""
        quote = await erp.get_fx_rate(from_currency, to, date)
        return FxRateOut(rate=str(quote.rate), as_of=quote.as_of)

    async def get_fx_rate_entry(**kwargs: Any) -> FxRateOut:
        # The SDK passes validated arguments under their wire names; `from` is a keyword.
        return await get_fx_rate(from_currency=kwargs.pop("from"), **kwargs)

    async def get_auto_approved_total(
        ctx: Ctx, currency: Currency | None = None
    ) -> AutoApprovedTotalOut:
        """The acting buyer's automatically approved money actions of the last 30 days, summed
        in `currency` (default: the buyer's profile currency). Read only."""
        buyer = require_acting_buyer(ctx)
        wanted = currency if currency is not None else (await erp.get_buyer(buyer)).currency
        try:
            total = await auto_approved_total(deps, buyer, wanted)
        except UnknownCurrencyError:
            raise ValidationError("unknown currency") from None
        except Exception:  # a store or FX failure of any kind: typed, never a crash
            raise Unavailable("the auto-approved total cannot be read", retryable=True) from None
        return AutoApprovedTotalOut(total=total, window_days=AUTO_WINDOW.days)

    async def get_known_contact_domains(ctx: Ctx) -> KnownContactDomainsOut:
        """The registrable domains of every buyer's verified contacts, sorted. Takes no
        arguments and no acting buyer. Read only."""
        emails = await erp.list_verified_contact_emails()
        domains = {d for d in map(registrable_domain, emails) if d is not None}
        return KnownContactDomainsOut(domains=sorted(domains))

    async def get_reference_scope(reference: Ref, ctx: Ctx) -> ReferenceScopeOut:
        """Whether an order reference (SO or customer PO number) is the acting buyer's order
        (`own`), another buyer's (`other`) or no order (`none`). Nothing else. Read only."""
        buyer = require_acting_buyer(ctx)
        try:
            await erp.get_order(buyer, reference)
            return ReferenceScopeOut(scope="own")
        except NotFound:
            pass
        others: set[str] = set()
        for email in await erp.list_verified_contact_emails():
            contact = await erp.find_contact_by_email(email)
            if contact is not None and contact.buyer_id != buyer:
                others.add(contact.buyer_id)
        for other in sorted(others):
            try:
                await erp.get_order(other, reference)
            except NotFound:
                continue
            return ReferenceScopeOut(scope="other")
        return ReferenceScopeOut(scope="none")

    tools: list[tuple[Callable[..., Any], Callable[..., Any] | None]] = [
        (find_contact_by_email, None),
        (get_buyer_profile, None),
        (list_orders, None),
        (get_order, None),
        (get_shipment_tracking, None),
        (get_invoice, None),
        (list_documents, None),
        (get_product, None),
        (search_products, None),
        (get_claims, None),
        (get_refund_history, None),
        (get_fx_rate, get_fx_rate_entry),
        (get_auto_approved_total, None),
        (get_known_contact_domains, None),
        (get_reference_scope, None),
    ]
    built: list[Tool] = []
    for fn, entry in tools:
        tool = Tool.from_function(fn, context_kwarg="ctx", annotations=_READ_ONLY)
        if entry is not None:
            tool = tool.model_copy(update={"fn": entry})
        if fn in (get_known_contact_domains, get_reference_scope):
            tool = _refuse_unknown_arguments(tool)
        built.append(tool)
    return built


__all__ = [
    "ACTING_BUYER_META_KEY",
    "UNSCOPED_TOOLS",
    "acting_buyer_from_meta",
    "read_tools",
    "registrable_domain",
    "require_acting_buyer",
]
