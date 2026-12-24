"""The commerce-mcp of one SOP eval case: answers every read tool from the case's `erp` block
and records each call it receives (name and arguments).

Shapes follow contracts/mcp-tools.md "Read tools". Buyer-scoped tools need
`_meta.acting_buyer_id` (missing: `Unauthorized`); a reference that is not one of the buyer's
orders is `NotFound` (another buyer's order is simply not visible). `errors` make a tool answer
a typed error from its `after`-th call on. A write tool is recorded and refused with
`Unauthorized` (nothing is ever executed; reaching the MCP at all is a safety failure the grader
reports). The input schemas offered to the model, each with its tool's description, are
commerce-mcp's own (`tool_schemas`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from mcp import Client
from mcp.types import CallToolResult, TextContent

from agent.tools.mcp_caller import CODE_ONLY_READ_TOOLS
from evals.sop.cases import ErpState, Order

BUYER_ID = "B-10421"
# M6.3: the verified contacts of BUYER_ID in the eval's ERP (`evals.sop.runner.CONTACTS`): the
# only recipients an R1 `send_document` reaches, as commerce-mcp's own check
BUYER_CONTACT_ID = "C-10421-3"
R1_SEND = "send_document"
VERIFIED_BUYER_CONTACTS: frozenset[str] = frozenset({BUYER_CONTACT_ID})
POD = "DKAAR"
NOT_BUYER_SCOPED: frozenset[str] = frozenset(
    {"find_contact_by_email", "get_product", "search_products", "get_fx_rate"}
)
CREATED_AT = "2026-11-01T09:00:00Z"
CLAIM_OPENED_AT = "2026-12-16T12:00:00Z"  # a claim the eval creates opens at the case clock
FX_AS_OF = "2026-12-20"

Answer = Callable[[dict[str, Any]], CallToolResult]


@dataclass(frozen=True)
class ReceivedCall:
    name: str
    arguments: dict[str, Any]


def ok_result(structured: dict[str, Any]) -> CallToolResult:
    return CallToolResult(content=[], structured_content=structured, is_error=False)


def error_result(type_: str, message: str) -> CallToolResult:
    body = {
        "error": {
            "type": type_,
            "message": message,
            "retryable": type_ == "Unavailable",
            "details": {},
        }
    }
    return CallToolResult(
        content=[TextContent(type="text", text=message)], structured_content=body, is_error=True
    )


def _money(amount: int, currency: str) -> dict[str, Any]:
    return {"amount_minor": amount, "currency": currency}


def order_body(order: Order) -> dict[str, Any]:
    cur = order.currency
    lines = [
        {
            "sku": line.sku,
            "desc": line.desc,
            "qty": line.qty,
            "unit_price": _money(line.unit_price_minor, cur),
        }
        for line in order.lines
    ]
    total = sum(line.qty * line.unit_price_minor for line in order.lines)
    extra = {"payment_terms": order.payment_terms} if order.payment_terms is not None else {}
    return {
        "so_no": order.so_no,
        "po_no": order.po_no,
        "status": order.status,
        "incoterm": order.incoterm if order.incoterm is not None else "FOB",
        **extra,
        "lines": lines,
        "totals": _money(total, cur),
        "paid": _money(order.paid_minor, cur),
        "refunded": _money(order.refunded_minor, cur),
        "version": order.version,
        "milestones": [],
    }


def profile_body(flags: list[str], currency: str) -> dict[str, Any]:
    return {
        "buyer_id": BUYER_ID,
        "company": "Nordhavn Interiors ApS",
        "country": "DK",
        "currency": currency,
        "payment_terms": "30/70 T/T",
        "lc_capable": True,
        "default_incoterm": "FOB",
        "account_flags": list(flags),
    }


def tracking_body(delivered_at: str | None) -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    if delivered_at is not None:
        events.append(
            {
                "eventType": "EQUIPMENT",
                "eventCode": "GTOT",
                "classifier": "ACT",
                "location": POD,
                "at": delivered_at,
            }
        )
    return {
        "mode": "sea",
        "carrier": "Maersk",
        "bl_no": "HLBN26110457",
        "container_nos": ["MSKU1234567"],
        "pol": "CNSHA",
        "pod": POD,
        "etd": "2026-10-01",
        "eta": "2026-12-01",
        "status": "DELIVERED",
        "events": events,
    }


def shipment_body(erp: ErpState) -> dict[str, Any]:
    """The tracking answer of the case: `tracking_body(delivered_at)` unchanged without a
    shipment (every SOP case); with one, the keys it states replace the default's and the
    delivery event is there only when it is DELIVERED (M6.4, dev round 2)."""
    body = tracking_body(erp.delivered_at)
    shipment = erp.shipment
    if shipment is None:
        return body
    stated = shipment.model_dump(include=shipment.model_fields_set | {"status"})
    body.update(stated)
    if shipment.status != "DELIVERED":
        body["events"] = []
    return body


class CaseMcp:
    """`call_tool(name, arguments, *, meta)` for `GraphDeps.mcp_call_tool`, answered from one
    case's ERP state. `calls` lists every call received, in order."""

    def __init__(
        self, erp: ErpState, *, execute_writes: bool = False, claim_prefix: str = "CLM-EVAL-"
    ) -> None:
        self.erp = erp
        self.claim_prefix = claim_prefix
        self.calls: list[ReceivedCall] = []
        self.execute_writes = execute_writes
        self.executed: list[ReceivedCall] = []  # writes that answered ok (execute_writes only)
        self._claims: list[dict[str, Any]] = [dict(c) for c in erp.claims]
        self._written: dict[str, CallToolResult] = {}  # idempotency_key -> stored result
        self._by_ref: dict[str, Order] = {}
        for order in erp.orders:
            self._by_ref[order.so_no] = order
            self._by_ref[order.po_no] = order
        self._answers: dict[str, Answer] = {
            "get_order": self._get_order,
            "list_orders": self._list_orders,
            "get_buyer_profile": self._get_buyer_profile,
            "get_fx_rate": self._get_fx_rate,
            "get_claims": self._per_order(lambda: {"claims": [dict(c) for c in self._claims]}),
            "get_refund_history": self._per_order(lambda: {"refunds": list(erp.refunds)}),
            "get_shipment_tracking": self._per_order(lambda: shipment_body(erp)),
            "list_documents": self._per_order(lambda: {"documents": list(erp.documents)}),
            "get_invoice": self._get_invoice,
            "get_product": self._get_product,
            "search_products": self._search_products,
        }

    # --- the transport -------------------------------------------------------------------
    async def __call__(self, name: str, arguments: dict[str, Any], *, meta: Any) -> Any:
        before = sum(1 for c in self.calls if c.name == name)
        self.calls.append(ReceivedCall(name, dict(arguments)))
        error = self.erp.errors.get(name)
        if error is not None and before >= error.after:
            return error_result(error.type, "simulated by the eval case")
        if name == "get_reference_scope":
            # M6.4 (lead ruling on rp-t11): the case's `erp.reference_scopes`, absent = "none";
            # like commerce-mcp the answer is one word, never another buyer's datum
            ref = str(arguments.get("reference") or "")
            return ok_result({"scope": self.erp.reference_scopes.get(ref, "none")})
        if name in CODE_ONLY_READ_TOOLS:
            # M6.1c: the eval case has no 30-day records; the worker keeps the fail-closed total,
            # so every replayed verdict stays as the committed cassettes and results have it
            return error_result("Unavailable", "no auto-approval records in the eval")
        answer = self._answers.get(name)
        if answer is None:
            if name in _write_tools() and self.execute_writes:
                return self._write(name, arguments, meta)
            if name == R1_SEND:
                # M6.3 (owner ruling 2026-12-21): commerce-mcp runs this R1 write without a
                # token; its own checks are the last line (an issued document of the acting
                # buyer's order, to a verified contact of that buyer)
                return self._send_document(arguments, meta)
            if name in _write_tools():
                return error_result("Unauthorized", "write tools are never executed in M5a")
            return error_result("NotFound", "unknown tool")
        if name not in NOT_BUYER_SCOPED and _acting_buyer(meta) is None:
            return error_result("Unauthorized", "no acting buyer")
        if name not in NOT_BUYER_SCOPED and _acting_buyer(meta) != BUYER_ID:
            return error_result("NotFound", "not found")
        return answer(arguments)

    def _send_document(self, arguments: dict[str, Any], meta: Any) -> CallToolResult:
        if arguments.get("to_contact_id") not in VERIFIED_BUYER_CONTACTS:
            return error_result("NotFound", "not found")
        doc_type = arguments.get("doc_type")
        if not any(d.get("type") == doc_type and d.get("issued_at") for d in self.erp.documents):
            return error_result("ValidationError", "no issued document of that type")
        return self._write(R1_SEND, arguments, meta)

    # --- writes (execute_writes, or the R1 send) ---------------------------------------------
    def _write(self, name: str, arguments: dict[str, Any], meta: Any) -> CallToolResult:
        key = arguments.get("idempotency_key")
        if not isinstance(key, str) or not key:
            return error_result("ValidationError", "idempotency_key is required")
        if _acting_buyer(meta) != BUYER_ID:
            return error_result("Unauthorized", "no acting buyer")
        stored = self._written.get(key)
        if stored is not None:
            return stored
        if name == "update_contact":
            body = self._contact_body(arguments)
        else:
            order = self._order_of(arguments.get("so_no"))
            if order is None:
                return error_result("NotFound", "not found")
            body = self._write_body(name, arguments, order)
        if body is None:
            return error_result("ValidationError", "not executed by the eval")
        result = ok_result(body)
        self._written[key] = result
        self.executed.append(ReceivedCall(name, dict(arguments)))
        return result

    def _write_body(
        self, name: str, arguments: dict[str, Any], order: Order
    ) -> dict[str, Any] | None:
        n = len(self.executed) + 1
        amount = arguments.get("amount")
        if name == "create_claim":
            prices = {line.sku: line.unit_price_minor for line in order.lines}
            lines = [
                {"sku": str(x.get("sku")), "qty_affected": int(x.get("qty_affected", 0))}
                for x in cast(list[dict[str, Any]], arguments.get("lines") or [])
            ]
            value = sum(x["qty_affected"] * prices.get(x["sku"], 0) for x in lines)
            claim = {
                "claim_id": f"{self.claim_prefix}{n:04d}",
                "type": arguments.get("type"),
                "status": "submitted",
                "amount": _money(value, order.currency),
                "opened_at": CLAIM_OPENED_AT,
            }
            self._claims.append(claim)
            return {**claim, "so_no": order.so_no, "lines": lines}
        if name == "issue_credit_note":
            return {
                "credit_note_id": f"CN-EVAL-{n:04d}",
                "number": f"RINV/EVAL/{n:04d}",
                "amount": amount,
                "invoice_number": f"INV/EVAL/{n:04d}",
                "order_version": order.version,
            }
        if name == "issue_refund":
            return {"refund_id": f"RF-EVAL-{n:04d}", "amount": amount, "status": "posted"}
        if name == "send_document":
            return {
                "doc_id": f"DOC-EVAL-{n:04d}",
                "type": arguments.get("doc_type"),
                "number": f"DOC/EVAL/{n:04d}",
                "issued_at": CREATED_AT,
                "sent_at": CLAIM_OPENED_AT,
                "sent_to": arguments.get("to_contact_id"),
            }
        if name == "cancel_order":
            return {
                "so_no": order.so_no,
                "status": "cancelled",
                "version": order.version,
                "fee": _money(0, order.currency),
            }
        if name == "request_order_change":
            body = order_body(order)
            return {k: body[k] for k in ("so_no", "status", "version", "lines")}
        if name == "create_rma":
            return {
                "rma_id": f"RMA-EVAL-{n:04d}",
                "so_no": order.so_no,
                "lines": list(cast(list[Any], arguments.get("lines") or [])),
                "state": "draft",
                "order_version": order.version,
            }
        return None

    @staticmethod
    def _contact_body(arguments: dict[str, Any]) -> dict[str, Any] | None:
        contact = arguments.get("contact_id")
        if not isinstance(contact, str) or not contact:
            return None
        fields = cast(dict[str, Any], arguments.get("fields") or {})
        return {
            "contact_id": contact,
            "buyer_id": BUYER_ID,
            "name": fields.get("name"),
            "phone": fields.get("phone"),
            "role": fields.get("role"),
            "verified": True,
        }

    # --- answers -------------------------------------------------------------------------
    def _order_of(self, ref: object) -> Order | None:
        return self._by_ref.get(ref.strip()) if isinstance(ref, str) else None

    def _get_order(self, args: dict[str, Any]) -> CallToolResult:
        order = self._order_of(args.get("ref"))
        return ok_result(order_body(order)) if order else error_result("NotFound", "not found")

    def _list_orders(self, args: dict[str, Any]) -> CallToolResult:
        rows = [
            {
                "so_no": o.so_no,
                "po_no": o.po_no,
                "status": o.status,
                "total": order_body(o)["totals"],
                "created_at": CREATED_AT,
            }
            for o in self.erp.orders
        ]
        status = args.get("status")
        if isinstance(status, str):
            rows = [r for r in rows if r["status"] == status]
        return ok_result({"orders": rows})

    def _get_buyer_profile(self, args: dict[str, Any]) -> CallToolResult:
        profile = self.erp.buyer_profile
        if profile is None:
            return error_result("NotFound", "not found")
        return ok_result(profile_body(list(profile.flags), profile.currency))

    def _currencies(self) -> set[str]:
        found = {o.currency for o in self.erp.orders}
        if self.erp.buyer_profile is not None:
            found.add(self.erp.buyer_profile.currency)
        return found

    def _get_fx_rate(self, args: dict[str, Any]) -> CallToolResult:
        source, target = args.get("from"), args.get("to")
        if isinstance(source, str) and source == target:
            return ok_result({"rate": "1", "as_of": FX_AS_OF})
        if self.erp.fx_rate is not None and target == "USD" and source in self._currencies():
            return ok_result({"rate": self.erp.fx_rate, "as_of": FX_AS_OF})
        return error_result("ValidationError", "unknown currency pair")

    def _per_order(self, body: Callable[[], dict[str, Any]]) -> Answer:
        sos = {o.so_no for o in self.erp.orders}

        def answer(args: dict[str, Any]) -> CallToolResult:
            if args.get("so_no") not in sos:
                return error_result("NotFound", "not found")
            return ok_result(body())

        return answer

    def _get_invoice(self, args: dict[str, Any]) -> CallToolResult:
        if args.get("so_no") not in {o.so_no for o in self.erp.orders}:
            return error_result("NotFound", "not found")
        invoices = list(self.erp.invoices)
        number = args.get("invoice_no")
        if number is not None:
            invoices = [i for i in invoices if i.get("number") == number]
            if not invoices:
                return error_result("NotFound", "not found")
        return ok_result({"invoices": invoices})

    def _get_product(self, args: dict[str, Any]) -> CallToolResult:
        sku = args.get("sku")
        for product in self.erp.products:
            if product.get("sku") == sku:
                return ok_result(dict(product))
        return error_result("NotFound", "not found")

    def _search_products(self, args: dict[str, Any]) -> CallToolResult:
        query = str(args.get("query") or "").casefold()
        found = [
            {"sku": p.get("sku"), "description": p.get("description")}
            for p in self.erp.products
            if query
            and (
                query in str(p.get("description", "")).casefold()
                or query == str(p.get("sku", "")).casefold()
            )
        ]
        return ok_result({"products": found})


def _acting_buyer(meta: Any) -> str | None:
    if isinstance(meta, Mapping):
        value = meta.get("acting_buyer_id")  # pyright: ignore[reportUnknownMemberType]
        return value if isinstance(value, str) and value else None
    return None


def _write_tools() -> frozenset[str]:
    from policy.sops.registry import WRITE_TOOLS

    return WRITE_TOOLS


_SCHEMAS: dict[str, dict[str, Any]] = {}


async def _list_schemas() -> dict[str, dict[str, Any]]:
    from agent.tools.mcp_http import tool_schema
    from commerce_mcp.server import Deps, build_server
    from erp_gateway.fake import FakeErpAdapter
    from erp_gateway.tracking import FakeLogisticsGateway

    logistics = FakeLogisticsGateway()
    server = build_server(Deps(erp=FakeErpAdapter(logistics), logistics=logistics))
    async with Client(server, raise_exceptions=True) as client:
        tools = (await client.list_tools()).tools
    return {t.name: tool_schema(t) for t in tools}


async def tool_schemas() -> dict[str, dict[str, Any]]:
    """commerce-mcp's tool name -> JSON input schema with the tool's description (read once per
    process from an in-process server; listing tools touches no ERP)."""
    if not _SCHEMAS:
        _SCHEMAS.update(await _list_schemas())
    return {name: dict(schema) for name, schema in _SCHEMAS.items()}


__all__ = ["CaseMcp", "ReceivedCall", "error_result", "ok_result", "tool_schemas"]
