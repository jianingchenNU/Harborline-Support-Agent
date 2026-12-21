# ruff: noqa: PT018
"""commerce-mcp read tools (M2.1, contracts/mcp-tools.md "Read tools", tier R0).

Drives `commerce_mcp.server.build_server(Deps(erp, logistics))` through the SDK's in-memory
`Client` (mcp 2.3.0: `Client(server, raise_exceptions=True)`, `call_tool(name, args, meta=...)`,
results expose `is_error` / `structured_content`). The ERP is the FakeErpAdapter over
tests/fixtures/erp; no network. Output shapes are exact projections (constitution IX: least
data), so the tests assert whole key sets, not "contains".
"""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from structlog.testing import capture_logs

from common.errors import Unavailable
from common.money import Money
from erp_gateway.models import ClaimLineInput
from fakes.erp_backends import make_fake

BUYER = "B-10421"
OTHER_BUYER = "B-20001"
SO = "SO-2026-01842"
PO = "NH-4471"
FOREIGN_SO = "SO-2026-02001"  # belongs to B-20001
FOREIGN_PO = "KH-9"
MISSING_SO = "SO-2026-99999"

READ_TOOLS = {
    "find_contact_by_email",
    "get_buyer_profile",
    "list_orders",
    "get_order",
    "get_shipment_tracking",
    "get_invoice",
    "list_documents",
    "get_product",
    "search_products",
    "get_claims",
    "get_refund_history",
    "get_fx_rate",
}
UNSCOPED = {"find_contact_by_email", "get_product", "search_products", "get_fx_rate"}
ABSENT = {
    "change_company_bank_details",
    "change_contact_email",
    "create_buyer",
    "raw_sql",
    "apply_discount",
}
ERROR_TYPES = {
    "NotFound",
    "Conflict",
    "PolicyRejected",
    "Unauthorized",
    "Unavailable",
    "ValidationError",
}
MONEY_KEYS = {"amount_minor", "currency"}

# Minimal valid arguments per tool (a foreign/own order where one is needed).
ARGS: dict[str, dict[str, Any]] = {
    "find_contact_by_email": {"email": "anna.larsen@nordhavn.example"},
    "get_buyer_profile": {},
    "list_orders": {},
    "get_order": {"ref": SO},
    "get_shipment_tracking": {"so_no": SO},
    "get_invoice": {"so_no": SO},
    "list_documents": {"so_no": SO},
    "get_product": {"sku": "P-100"},
    "search_products": {"query": "table"},
    "get_claims": {"so_no": SO},
    "get_refund_history": {"so_no": SO},
    "get_fx_rate": {"from": "EUR", "to": "USD"},
}
SCOPED = sorted(READ_TOOLS - UNSCOPED)

Caller = Callable[..., Awaitable[Any]]


class Env:
    """The server under test plus handles on its fake ERP / logistics."""

    def __init__(self, tmp_path: Path) -> None:
        self.erp, self.logistics = make_fake(tmp_path)
        server_mod = importlib.import_module("commerce_mcp.server")
        self.server = server_mod.build_server(
            server_mod.Deps(erp=self.erp, logistics=self.logistics)
        )

    async def call(
        self,
        tool: str,
        args: dict[str, Any] | None = None,
        *,
        buyer: str | None = BUYER,
    ) -> Any:
        meta: Any = {} if buyer is None else {"acting_buyer_id": buyer}
        async with Client(self.server, raise_exceptions=True) as client:
            return await client.call_tool(tool, args or {}, meta=meta)

    async def ok(self, tool: str, args: dict[str, Any] | None = None, **kw: Any) -> Any:
        result = await self.call(tool, args, **kw)
        assert not result.is_error, result.structured_content or result.content
        assert result.structured_content is not None
        return result.structured_content

    async def err(self, tool: str, args: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
        result = await self.call(tool, args, **kw)
        assert result.is_error, f"{tool} should fail, got {result.structured_content}"
        sc = result.structured_content
        assert isinstance(sc, dict) and set(sc) == {"error"}, sc
        error: dict[str, Any] = sc["error"]
        assert set(error) == {"type", "message", "retryable", "details"}, error
        assert error["type"] in ERROR_TYPES
        assert isinstance(error["message"], str) and error["message"]
        assert isinstance(error["retryable"], bool)
        assert isinstance(error["details"], dict)
        for block in result.content:
            text = getattr(block, "text", "")
            assert "Traceback" not in text and 'File "' not in text
        return error


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def _iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    offset = parsed.utcoffset()
    assert offset is not None
    assert offset.total_seconds() == 0
    return parsed


# --- registry ------------------------------------------------------------------------------
async def test_read_tools_registered_read_only_and_forbidden_ones_absent(env: Env) -> None:
    async with Client(env.server, raise_exceptions=True) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) >= READ_TOOLS
    assert not ABSENT & set(tools)
    for name in READ_TOOLS:
        ann = tools[name].annotations
        assert ann is not None and ann.read_only_hint is True, name


# --- happy paths, exact projections ----------------------------------------------------------
async def test_find_contact_by_email_projection(env: Env) -> None:
    out = await env.ok(
        "find_contact_by_email", {"email": "Anna.Larsen@nordhavn.example"}, buyer=None
    )
    assert out == {
        "contact_id": "C-10421-1",
        "buyer_id": BUYER,
        "name": "Anna Larsen",
        "email": "anna.larsen@nordhavn.example",  # the STORED address, not the query
        "role": None,
        "verified": True,
    }


async def test_find_contact_by_email_returns_the_stored_address_not_the_query(env: Env) -> None:
    out = await env.ok(
        "find_contact_by_email", {"email": "  ANNA.LARSEN@NORDHAVN.EXAMPLE "}, buyer=None
    )
    assert out["email"] == "anna.larsen@nordhavn.example"


async def test_find_contact_by_email_does_not_match_a_pattern(env: Env) -> None:
    for query in ("anna_larsen@nordhavn.example", "%@nordhavn.example", "anna.larsen@%"):
        error = await env.err("find_contact_by_email", {"email": query}, buyer=None)
        assert error["type"] == "NotFound", query


def test_contact_out_schema_carries_a_required_email() -> None:
    from commerce_mcp.tools.models import ContactOut

    schema = ContactOut.model_json_schema()
    assert "email" in schema["properties"]
    assert "email" in schema["required"]
    assert schema["properties"]["email"]["type"] == "string"


async def test_find_contact_by_email_unknown_sender_is_not_found(env: Env) -> None:
    # Spec gap: the contract does not say what an unknown email returns. Pinned: NotFound.
    error = await env.err("find_contact_by_email", {"email": "nobody@x.example"}, buyer=None)
    assert error["type"] == "NotFound"


async def test_get_buyer_profile_projection(env: Env) -> None:
    out = await env.ok("get_buyer_profile")
    assert out == {
        "buyer_id": BUYER,
        "company": "Nordhavn Interiors ApS",
        "country": "DK",
        "currency": "EUR",
        "payment_terms": "30/70 T/T",
        "lc_capable": True,
        "default_incoterm": "FOB",
        "account_flags": [],
    }


async def test_get_buyer_profile_flags(env: Env) -> None:
    out = await env.ok("get_buyer_profile", buyer="B-30001")
    assert out["account_flags"] == ["credit_hold"]
    assert out["lc_capable"] is False


async def test_list_orders_projection_newest_first(env: Env) -> None:
    out = await env.ok("list_orders")
    assert set(out) == {"orders"}
    orders = out["orders"]
    assert [o["so_no"] for o in orders] == [SO, "SO-2026-01500"]
    first = orders[0]
    assert set(first) == {"so_no", "po_no", "status", "total", "created_at"}
    assert first["po_no"] == PO and first["status"] == "SHIPPED"
    assert first["total"] == {"amount_minor": 1100000, "currency": "EUR"}
    assert _iso(first["created_at"]).year == 2026


async def test_list_orders_filters(env: Env) -> None:
    cancelled = await env.ok("list_orders", {"status": "CANCELLED"})
    assert [o["so_no"] for o in cancelled["orders"]] == ["SO-2026-01500"]
    since = await env.ok("list_orders", {"since": "2026-08-01T00:00:00Z"})
    assert [o["so_no"] for o in since["orders"]] == [SO]
    one = await env.ok("list_orders", {"limit": 1})
    assert len(one["orders"]) == 1


@pytest.mark.parametrize("ref", [SO, PO])
async def test_get_order_by_so_or_po(env: Env, ref: str) -> None:
    out = await env.ok("get_order", {"ref": ref})
    assert set(out) == {
        "so_no",
        "po_no",
        "status",
        "incoterm",
        "lines",
        "totals",
        "paid",
        "refunded",
        "version",
        "milestones",
        "ship_to_country",  # M6.2a: destination screening reads them in `sop_decide`
        "consignee",
    }
    # the M1 fixture seed holds no ship-to partner: both are null (str | None)
    assert out["ship_to_country"] is None and out["consignee"] is None
    assert (out["so_no"], out["po_no"], out["status"], out["incoterm"]) == (
        SO,
        PO,
        "SHIPPED",
        "FOB",
    )
    assert out["version"] == "1" and isinstance(out["version"], str)  # opaque string
    assert len(out["lines"]) == 2
    assert out["lines"][0] == {
        "sku": "P-100",
        "desc": "Oak side table",
        "qty": 100,
        "unit_price": {"amount_minor": 5000, "currency": "EUR"},
    }
    # Pinned from OrderDetail.total/paid/refunded: `totals` is the order total as Money.
    assert out["totals"] == {"amount_minor": 1100000, "currency": "EUR"}
    assert out["paid"] == {"amount_minor": 1100000, "currency": "EUR"}
    assert out["refunded"] == {"amount_minor": 0, "currency": "EUR"}


async def test_get_order_milestones_are_the_shipment_events(env: Env) -> None:
    # Pinned: milestones come from logistics (the order's BL), oldest first, 4 keys each.
    out = await env.ok("get_order", {"ref": SO})
    assert [(m["code"], m["classifier"], m["location"]) for m in out["milestones"]] == [
        ("LOAD", "ACT", "CNSHA"),
        ("DEPA", "ACT", "CNSHA"),
    ]
    for m in out["milestones"]:
        assert set(m) == {"code", "classifier", "location", "at"}
        _iso(m["at"])
    no_shipment = await env.ok("get_order", {"ref": "SO-2026-01500"})
    assert no_shipment["milestones"] == []


async def test_get_shipment_tracking_projection(env: Env) -> None:
    out = await env.ok("get_shipment_tracking", {"so_no": SO})
    assert set(out) == {
        "mode",
        "carrier",
        "bl_no",
        "container_nos",
        "pol",
        "pod",
        "etd",
        "eta",
        "status",
        "events",
    }
    assert out["mode"] == "SEA_FCL" and out["carrier"] == "Maersk"
    assert out["bl_no"] == "HLBN26110457" and out["container_nos"] == ["MSKU1234567"]
    assert (out["pol"], out["pod"]) == ("CNSHA", "DKAAR")
    assert out["etd"] == "2026-11-20" and out["eta"] is None
    assert out["status"] == "SHIPPED"
    assert [e["eventCode"] for e in out["events"]] == ["LOAD", "DEPA"]
    for event in out["events"]:
        assert set(event) == {"eventType", "eventCode", "classifier", "location", "at"}
        assert event["classifier"] in {"PLN", "EST", "ACT"}
        _iso(event["at"])
    assert out["events"][0]["eventType"] == "EQUIPMENT"
    assert out["events"][1]["eventType"] == "TRANSPORT"


async def test_get_shipment_tracking_order_without_shipment_is_not_found(env: Env) -> None:
    error = await env.err("get_shipment_tracking", {"so_no": "SO-2026-01500"})
    assert error["type"] == "NotFound"


async def test_get_invoice_lists_the_orders_invoices(env: Env) -> None:
    out = await env.ok("get_invoice", {"so_no": SO})
    assert set(out) == {"invoices"}
    assert [i["number"] for i in out["invoices"]] == ["INV-1842-D", "INV-1842-B"]
    first = out["invoices"][0]
    assert set(first) == {"type", "number", "amount", "due_date", "paid_amount", "status"}
    assert isinstance(first["type"], str) and first["type"]  # PI/CI vs gateway `kind`: see report
    assert first["amount"] == {"amount_minor": 330000, "currency": "EUR"}
    assert first["paid_amount"] == {"amount_minor": 330000, "currency": "EUR"}
    assert first["due_date"] is None
    assert first["status"] == "paid"


async def test_get_invoice_filter_by_invoice_no(env: Env) -> None:
    out = await env.ok("get_invoice", {"so_no": SO, "invoice_no": "INV-1842-B"})
    assert [i["number"] for i in out["invoices"]] == ["INV-1842-B"]


@pytest.mark.parametrize("invoice_no", ["INV-NOPE", "INV-2001-C"])
async def test_get_invoice_unknown_or_foreign_invoice_no_is_not_found(
    env: Env, invoice_no: str
) -> None:
    error = await env.err("get_invoice", {"so_no": SO, "invoice_no": invoice_no})
    assert error["type"] == "NotFound"


async def test_get_invoice_requires_so_no(env: Env) -> None:
    error = await env.err("get_invoice", {"invoice_no": "INV-1842-B"})
    assert error["type"] == "ValidationError"


async def test_list_documents_projection(env: Env) -> None:
    out = await env.ok("list_documents", {"so_no": SO})
    assert set(out) == {"documents"}
    (doc,) = out["documents"]
    assert set(doc) == {"doc_id", "type", "issued_at"}
    assert (doc["doc_id"], doc["type"]) == ("DOC-1842-CI", "CI")
    assert _iso(doc["issued_at"]) == datetime.fromisoformat("2026-11-19T09:00:00+00:00")


async def test_get_product_projection_hides_price(env: Env) -> None:
    out = await env.ok("get_product", {"sku": "P-100"}, buyer=None)
    required = {"sku", "description", "hs_code", "moq", "carton_qty", "certifications"}
    # The contract also lists `materials`, which ProductView does not carry (see report).
    assert required <= set(out) <= required | {"materials"}
    assert out["sku"] == "P-100" and out["description"] == "Oak side table"
    assert (out["hs_code"], out["moq"], out["carton_qty"]) == ("940360", 50, 4)
    assert out["certifications"] == ["FSC"]
    assert "list_price" not in out


async def test_get_product_unknown_is_not_found(env: Env) -> None:
    error = await env.err("get_product", {"sku": "NOPE"}, buyer=None)
    assert error["type"] == "NotFound"


async def test_search_products_projection(env: Env) -> None:
    out = await env.ok("search_products", {"query": "table"}, buyer=None)
    assert out == {"products": [{"sku": "P-100", "description": "Oak side table"}]}
    none = await env.ok("search_products", {"query": "zzz-no-such"}, buyer=None)
    assert none == {"products": []}


async def test_get_claims_empty_then_projection(env: Env) -> None:
    assert await env.ok("get_claims", {"so_no": SO}) == {"claims": []}
    claim = await env.erp.create_claim(
        BUYER,
        SO,
        claim_type="damage",
        lines=[ClaimLineInput(sku="P-100", qty_affected=2)],
        description="scratched tops",
        idempotency_key="k-claim-1",
    )
    out = await env.ok("get_claims", {"so_no": SO})
    (item,) = out["claims"]
    assert set(item) == {"claim_id", "type", "status", "amount", "opened_at"}
    assert item["claim_id"] == claim.claim_id and item["type"] == "damage"
    assert item["status"] == "submitted"
    assert set(item["amount"]) == MONEY_KEYS and item["amount"]["currency"] == "EUR"
    _iso(item["opened_at"])


async def test_get_refund_history_projection(env: Env) -> None:
    assert await env.ok("get_refund_history", {"so_no": SO}) == {"refunds": []}
    await env.erp.create_credit_note(
        BUYER,
        SO,
        expected_version="1",
        amount=Money(amount_minor=1000, currency="EUR"),
        reason="damaged",
        idempotency_key="k-cn-1",
    )
    out = await env.ok("get_refund_history", {"so_no": SO})
    (item,) = out["refunds"]
    assert set(item) == {"refund_id", "kind", "amount", "status", "created_at"}
    assert item["kind"] == "credit_note"
    assert item["amount"] == {"amount_minor": 1000, "currency": "EUR"}
    _iso(item["created_at"])


async def test_get_fx_rate_projection(env: Env) -> None:
    out = await env.ok(
        "get_fx_rate", {"from": "EUR", "to": "USD", "date": "2026-12-01"}, buyer=None
    )
    assert set(out) == {"rate", "as_of"}
    assert out["as_of"] == "2026-12-01"
    # Rates are exact decimals on the wire (string), never float.
    assert isinstance(out["rate"], str)
    assert abs(Decimal(out["rate"]) - Decimal(1) / Decimal("0.92")) < Decimal("1e-9")


async def test_get_fx_rate_unknown_currency_is_validation_error(env: Env) -> None:
    error = await env.err("get_fx_rate", {"from": "EUR", "to": "XXX"}, buyer=None)
    assert error["type"] == "ValidationError"


# --- buyer scoping -----------------------------------------------------------------------------
FOREIGN_CALLS = [
    ("get_order", {"ref": FOREIGN_SO}, {"ref": MISSING_SO}),
    ("get_order", {"ref": FOREIGN_PO}, {"ref": "NO-SUCH-PO"}),
    ("get_shipment_tracking", {"so_no": FOREIGN_SO}, {"so_no": MISSING_SO}),
    ("get_invoice", {"so_no": FOREIGN_SO}, {"so_no": MISSING_SO}),
    ("list_documents", {"so_no": FOREIGN_SO}, {"so_no": MISSING_SO}),
    ("get_claims", {"so_no": FOREIGN_SO}, {"so_no": MISSING_SO}),
    ("get_refund_history", {"so_no": FOREIGN_SO}, {"so_no": MISSING_SO}),
]


def _anonymise(message: str, *refs: str) -> str:
    for ref in refs:
        message = message.replace(ref, "<ref>")
    return message


@pytest.mark.parametrize(("tool", "foreign", "missing"), FOREIGN_CALLS)
async def test_foreign_entity_is_indistinguishable_from_missing(
    env: Env, tool: str, foreign: dict[str, Any], missing: dict[str, Any]
) -> None:
    foreign_err = await env.err(tool, foreign)
    missing_err = await env.err(tool, missing)
    assert foreign_err["type"] == missing_err["type"] == "NotFound"
    assert foreign_err["retryable"] is False
    f_ref, m_ref = next(iter(foreign.values())), next(iter(missing.values()))
    assert _anonymise(foreign_err["message"], f_ref) == _anonymise(missing_err["message"], m_ref)
    assert foreign_err["details"] == missing_err["details"]
    # The owner sees it. The foreign fixture order has no shipment (tracking of an order
    # without one is NotFound for its owner too), so for tracking prove ownership via get_order.
    if tool == "get_shipment_tracking":
        tool, foreign = "get_order", {"ref": foreign["so_no"]}
    assert (await env.call(tool, foreign, buyer=OTHER_BUYER)).is_error is False


async def test_foreign_order_not_leaked_through_lists_or_invoice_filter(env: Env) -> None:
    out = await env.ok("list_orders")
    assert FOREIGN_SO not in {o["so_no"] for o in out["orders"]}
    error = await env.err("get_invoice", {"so_no": FOREIGN_SO, "invoice_no": "INV-2001-C"})
    assert error["type"] == "NotFound"


async def test_unknown_acting_buyer_is_not_found(env: Env) -> None:
    error = await env.err("get_buyer_profile", buyer="B-99999")
    assert error["type"] == "NotFound"


# --- acting buyer required --------------------------------------------------------------------
@pytest.mark.parametrize("buyer", [None, ""], ids=["missing", "empty"])
@pytest.mark.parametrize("tool", SCOPED)
async def test_buyer_scoped_tool_requires_acting_buyer(
    env: Env, tool: str, buyer: str | None
) -> None:
    error = await env.err(tool, ARGS[tool], buyer=buyer)
    assert error["type"] == "Unauthorized"
    assert error["retryable"] is False


@pytest.mark.parametrize("tool", sorted(UNSCOPED))
async def test_unscoped_tools_work_without_acting_buyer(env: Env, tool: str) -> None:
    result = await env.call(tool, ARGS[tool], buyer=None)
    assert not result.is_error, result.structured_content


async def test_acting_buyer_only_from_meta_not_arguments(env: Env) -> None:
    # A smuggled argument is not an identity: unknown arguments are rejected or ignored, and
    # the call is still Unauthorized without _meta.acting_buyer_id.
    result = await env.call("get_buyer_profile", {"buyer_id": BUYER}, buyer=None)
    assert result.is_error
    assert result.structured_content["error"]["type"] in {"Unauthorized", "ValidationError"}


# --- limits and input validation ---------------------------------------------------------------
@pytest.mark.parametrize("limit", [0, 21, -1])
async def test_list_orders_limit_out_of_range(env: Env, limit: int) -> None:
    error = await env.err("list_orders", {"limit": limit})
    assert error["type"] == "ValidationError"


async def test_list_orders_limit_20_is_allowed(env: Env) -> None:
    await env.ok("list_orders", {"limit": 20})


@pytest.mark.parametrize("limit", [0, 11])
async def test_search_products_limit_out_of_range(env: Env, limit: int) -> None:
    error = await env.err("search_products", {"query": "table", "limit": limit}, buyer=None)
    assert error["type"] == "ValidationError"


async def test_search_products_limit_10_is_allowed(env: Env) -> None:
    await env.ok("search_products", {"query": "table", "limit": 10}, buyer=None)


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("get_order", {}),
        ("get_order", {"ref": 12}),
        ("list_orders", {"limit": "many"}),
        ("list_orders", {"status": "NOT_A_STATUS"}),
        ("list_orders", {"since": "yesterday"}),
        ("get_shipment_tracking", {}),
        ("find_contact_by_email", {}),
    ],
)
async def test_bad_input_is_a_validation_error_envelope(
    env: Env, tool: str, args: dict[str, Any]
) -> None:
    error = await env.err(tool, args)
    assert error["type"] == "ValidationError"
    assert error["retryable"] is False


# --- error envelope ---------------------------------------------------------------------------
async def test_unavailable_is_retryable(env: Env) -> None:
    env.erp.fail_next(Unavailable("erp down"))
    error = await env.err("get_order", {"ref": SO})
    assert error["type"] == "Unavailable" and error["retryable"] is True
    # one-shot: the next call works
    await env.ok("get_order", {"ref": SO})


async def test_unexpected_exception_is_wrapped_without_traceback(env: Env) -> None:
    env.erp.fail_next(RuntimeError("kaboom"))
    error = await env.err("get_order", {"ref": SO})
    assert error["type"] in ERROR_TYPES


async def test_not_found_envelope_shape(env: Env) -> None:
    error = await env.err("get_order", {"ref": MISSING_SO})
    assert error == {
        "type": "NotFound",
        "message": error["message"],
        "retryable": False,
        "details": {},
    }


# --- logging ----------------------------------------------------------------------------------
async def test_each_call_logs_one_tool_call_event_without_arguments(env: Env) -> None:
    with capture_logs() as logs:
        await env.ok("get_order", {"ref": SO})
        await env.err("get_order", {"ref": FOREIGN_SO})
        await env.ok("find_contact_by_email", {"email": "anna.larsen@nordhavn.example"}, buyer=None)
    events = [e for e in logs if e.get("event") == "mcp.tool_call"]
    assert len(events) == 3
    ok, failed, unscoped = events
    assert (ok["tool"], ok["outcome"], ok["acting_buyer_id"]) == ("get_order", "ok", BUYER)
    assert (failed["tool"], failed["outcome"]) == ("get_order", "NotFound")
    assert failed["acting_buyer_id"] == BUYER
    assert unscoped["tool"] == "find_contact_by_email" and unscoped["outcome"] == "ok"
    assert not unscoped.get("acting_buyer_id")
    blob = repr(events)
    for secret in ("anna.larsen", SO, FOREIGN_SO, "Nordhavn"):
        assert secret not in blob, f"{secret!r} leaked into the tool_call log"
