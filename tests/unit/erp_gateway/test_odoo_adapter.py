"""OdooAdapter over Json2Client with an httpx.MockTransport (M1.5 part 2). No network.

The mock serves canned rows per model and records every request, so the tests can assert
paths, request bodies and the order of calls (reads first, no write before the version check).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from common.errors import Conflict, NotFound, Unavailable, ValidationError
from common.money import Money
from erp_gateway.json2 import Json2Client
from erp_gateway.models import ClaimLineInput, LineChange, RmaLineInput
from erp_gateway.money import to_odoo
from erp_gateway.odoo import FIELDS_USED, OdooAdapter
from erp_gateway.snapshot import missing_fields
from erp_gateway.tracking import FakeLogisticsGateway

SNAPSHOT = Path(__file__).resolve().parents[3] / (
    "specs/001-support-agent/contracts/odoo-fields.snapshot.json"
)
SEED = Path(__file__).resolve().parents[2] / "fixtures" / "erp"
B = "B-10421"
SO = "SO-2026-01842"
OID = 11
WRITE_METHODS = {"create", "write", "unlink"}
ALLOWED_METHODS = {
    "search_read",
    "read",
    "create",
    "write",
    "action_post",
    "action_cancel",
    "action_create_payments",
    "hl_update_contact",
    "hl_create_return",
}


def eur(minor: int) -> Money:
    return Money(amount_minor=minor, currency="EUR")


# --- canned Odoo data (Odoo wire shapes: many2one = [id, name], False for empty) ----------
def _rows() -> dict[str, list[dict[str, Any]]]:
    return {
        "res.currency": [
            {"id": 2, "name": "EUR", "decimal_places": 2},
            {"id": 1, "name": "USD", "decimal_places": 2},
        ],
        "account.incoterms": [{"id": 4, "code": "FOB", "name": "Free On Board"}],
        "account.payment.term": [{"id": 3, "name": "30/70 T/T"}],
        "res.partner": [
            {
                "id": 5,
                "name": "Nordhavn Interiors ApS",
                "ref": B,
                "is_company": True,
                "parent_id": False,
                "commercial_partner_id": [5, "Nordhavn Interiors ApS"],
                "country_id": [59, "Denmark"],
                "country_code": "DK",
                "x_hl_currency_id": [2, "EUR"],
                "x_hl_incoterm_id": [4, "FOB"],
                "property_payment_term_id": [3, "30/70 T/T"],
                "x_account_flags": False,
                "email": False,
                "phone": False,
                "function": False,
            },
            {
                "id": 31,
                "name": "Anna Larsen",
                "ref": "C-10421-1",
                "is_company": False,
                "parent_id": [5, "Nordhavn Interiors ApS"],
                "commercial_partner_id": [5, "Nordhavn Interiors ApS"],
                "email": "anna.larsen@nordhavn.example",
                "phone": False,
                "function": False,
                "x_account_flags": False,
            },
        ],
        "product.product": [
            {"id": 201, "default_code": "P-100", "name": "Oak side table"},
            {"id": 202, "default_code": "P-200", "name": "Linen cushion cover"},
        ],
        "sale.order": [
            {
                "id": OID,
                "name": SO,
                "client_order_ref": "NH-4471",
                "state": "sale",
                "partner_id": [5, "Nordhavn Interiors ApS"],
                "currency_id": [2, "EUR"],
                "payment_term_id": [3, "30/70 T/T"],
                "incoterm": [4, "FOB"],
                "date_order": "2026-09-01 09:00:00",
                "amount_total": 11000.0,
                "order_line": [101, 102],
                "picking_ids": [701],
                "x_hl_version": 7,
            }
        ],
        "sale.order.line": [
            {
                "id": 101,
                "order_id": [OID, SO],
                "product_id": [201, "Oak side table"],
                "name": "Oak side table",
                "product_uom_qty": 100.0,
                "price_unit": 50.0,
                "price_subtotal": 5000.0,
                "currency_id": [2, "EUR"],
            },
            {
                "id": 102,
                "order_id": [OID, SO],
                "product_id": [202, "Linen cushion cover"],
                "name": "Linen cushion cover",
                "product_uom_qty": 200.0,
                "price_unit": 30.0,
                "price_subtotal": 6000.0,
                "currency_id": [2, "EUR"],
            },
        ],
        "account.move": [
            _invoice(801, "INV/2026/0001", 3300.0, "2026-09-02"),
            _invoice(802, "INV/2026/0002", 7700.0, "2026-10-20"),
        ],
        "stock.picking": [
            {
                "id": 701,
                "name": "WH/OUT/00001",
                "state": "done",
                "picking_type_code": "outgoing",
                "x_bl_number": "HLBN26110457",
                "sale_id": [OID, SO],
                "date_done": "2026-11-18 09:00:00",
            }
        ],
        "harborline.claim": [],
        "harborline.claim.line": [],
        "harborline.trade.document": [
            {
                "id": 301,
                "name": "CI-2026-01842",
                "doc_type": "CI",
                "order_id": [OID, SO],
                "issued_at": "2026-11-19 09:00:00",
                "sent_at": False,
                "sent_to": False,
            }
        ],
        "res.currency.rate": [],
    }


def _invoice(mid: int, name: str, total: float, date: str) -> dict[str, Any]:
    return {
        "id": mid,
        "name": name,
        "move_type": "out_invoice",
        "state": "posted",
        "payment_state": "paid",
        "amount_total": total,
        "amount_residual": 0.0,
        "invoice_date": date,
        "invoice_date_due": date,
        "invoice_origin": SO,
        "currency_id": [2, "EUR"],
        "partner_id": [5, "Nordhavn Interiors ApS"],
        "commercial_partner_id": [5, "Nordhavn Interiors ApS"],
        "x_hl_source_invoice_id": False,
        "x_hl_refund_kind": False,
    }


def _matches(row: dict[str, Any], term: Any) -> bool:
    field, op, value = term
    if "." in field or field not in row:
        return True
    cell = row[field]
    if isinstance(cell, list) and cell:
        cell = cell[0]
    if op == "=":
        return bool(cell == value)
    if op == "in":
        return cell in value
    if op in ("=ilike", "ilike"):
        return str(cell).lower() == str(value).lower()
    return True


def _eval(domain: list[Any], row: dict[str, Any]) -> bool:
    it = iter(domain)

    def parse() -> bool:
        tok = next(it)
        if tok == "|":
            a, b = parse(), parse()
            return a or b
        if tok == "&":
            a, b = parse(), parse()
            return a and b
        if tok == "!":
            return not parse()
        return _matches(row, tok)

    result = True
    while True:
        try:
            result = parse() and result
        except StopIteration:
            return result


class Odoo:
    """Records requests; `.handler` is the httpx handler. Mutations are applied to `.rows`."""

    def __init__(self) -> None:
        self.rows = _rows()
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.next_id = 900
        self.raise_exc: Exception | None = None

    @property
    def order(self) -> dict[str, Any]:
        return self.rows["sale.order"][0]

    def methods(self) -> list[str]:
        return [f"{m}/{meth}" for m, meth, _ in self.calls]

    def bodies(self, model: str, method: str) -> list[dict[str, Any]]:
        return [b for m, meth, b in self.calls if (m, meth) == (model, method)]

    def writes(self) -> list[str]:
        return [
            f"{m}/{meth}"
            for m, meth, _ in self.calls
            if meth in WRITE_METHODS or meth.startswith(("action_", "hl_"))
        ]

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.raise_exc is not None:
            raise self.raise_exc
        _, _, _, model, method = request.url.path.split("/")
        body: dict[str, Any] = json.loads(request.content or b"{}")
        self.calls.append((model, method, body))
        return httpx.Response(200, json=self._serve(model, method, body))

    def _serve(self, model: str, method: str, body: dict[str, Any]) -> Any:
        rows = self.rows.get(model, [])
        if method == "search_read":
            hits = [r for r in rows if _eval(body.get("domain") or [], r)]
            return hits[: body["limit"]] if body.get("limit") else hits
        if method == "read":
            return [r for r in rows if r["id"] in body["ids"]]
        if method == "create":
            out: list[int] = []
            for vals in body["vals_list"]:
                self.next_id += 1
                row: dict[str, Any] = {"id": self.next_id, "state": "draft", **vals}
                if model == "account.move":
                    row.update(
                        name=f"RINV/2026/{self.next_id}",
                        amount_total=vals["invoice_line_ids"][0][2]["price_unit"],
                        amount_residual=0.0,
                        payment_state="not_paid",
                        currency_id=[2, "EUR"],
                        x_hl_source_invoice_id=[vals["x_hl_source_invoice_id"], "INV"],
                    )
                if model == "harborline.claim":
                    line_ids: list[int] = []
                    for cmd in vals["line_ids"]:
                        self.next_id += 1
                        line_ids.append(self.next_id)
                        self.rows["harborline.claim.line"].append(
                            {
                                "id": self.next_id,
                                "claim_id": [row["id"], "CLM-2026-0001"],
                                "currency_id": [2, "EUR"],
                                **{k: v for k, v in cmd[2].items()},
                                "order_line_id": [cmd[2]["order_line_id"], "line"],
                                "product_id": [201, "Oak side table"],
                            }
                        )
                    row.update(
                        line_ids=line_ids,
                        reported_at="2026-12-01 10:00:00",  # required, defaulted by Odoo
                        name="CLM-2026-0001",
                        order_id=[vals["order_id"], SO],
                        currency_id=[2, "EUR"],
                        amount_requested=sum(c[2]["amount"] for c in vals["line_ids"]),
                    )
                self.rows.setdefault(model, []).append(row)
                out.append(row["id"])
            return out
        if method == "write":
            for r in rows:
                if r["id"] in body["ids"]:
                    r.update({k: v for k, v in body["vals"].items() if k != "order_line"})
            if model == "sale.order":
                self.order["x_hl_version"] += 1
            return True
        if method == "action_post":
            for r in rows:
                if r["id"] in body["ids"]:
                    r["state"] = "posted"
            return True
        if method == "action_cancel":
            self.order["state"] = "cancel"
            return True
        if method == "action_create_payments":
            return {}
        if method == "hl_create_return":
            return {"picking_id": 777, "name": "WH/IN/00001", "state": "assigned"}
        return True


def make(odoo: Odoo | None = None) -> tuple[Odoo, Json2Client, OdooAdapter]:
    odoo = odoo or Odoo()
    client = Json2Client(
        "http://odoo.test:8069",
        "harborline",
        SecretStr("k3y-not-a-secret"),
        transport=httpx.MockTransport(odoo.handler),
    )
    logistics = FakeLogisticsGateway.from_seed_dir(SEED)
    return odoo, client, OdooAdapter(client, logistics)


def pre_shipment(odoo: Odoo) -> None:
    odoo.rows["stock.picking"][0].update(state="confirmed", x_bl_number=False)


@pytest.fixture
def world() -> tuple[Odoo, Json2Client, OdooAdapter]:
    return make()


# --- reads --------------------------------------------------------------------------------------
async def test_get_order_maps_canned_rows(world: Any) -> None:
    _, _, adapter = world
    order = await adapter.get_order(B, "NH-4471")
    assert (order.so_no, order.po_no, order.buyer_id) == (SO, "NH-4471", B)
    assert order.version == "7"
    assert order.status == "SHIPPED"
    assert order.currency == "EUR"
    assert order.total == eur(1100000)
    assert order.paid == eur(1100000)
    assert order.refunded == eur(0)
    assert (order.incoterm, order.payment_terms) == ("FOB", "30/70 T/T")
    assert (order.bl_no, order.pol, order.pod) == ("HLBN26110457", "CNSHA", "DKAAR")
    by_sku = {ln.sku: ln for ln in order.lines}
    assert by_sku["P-100"].qty == 100
    assert by_sku["P-100"].unit_price == eur(5000)
    assert by_sku["P-100"].subtotal == eur(500000)
    assert by_sku["P-200"].subtotal == eur(600000)


async def test_only_json2_paths_and_allowed_methods_are_used(world: Any) -> None:
    odoo, client, adapter = world
    await adapter.get_order(B, SO)
    await adapter.get_invoices(B, SO)
    await adapter.get_buyer(B)
    assert client.request_paths
    assert all(p.startswith("/json/2/") for p in client.request_paths)
    assert not any("xmlrpc" in p or "jsonrpc" in p for p in client.request_paths)
    assert {p.rsplit("/", 1)[1] for p in client.request_paths} <= ALLOWED_METHODS
    assert odoo.writes() == []


async def test_order_lookup_is_scoped_by_buyer_ref_and_ref(world: Any) -> None:
    odoo, _, adapter = world
    await adapter.get_order(B, "NH-4471")
    domain = odoo.bodies("sale.order", "search_read")[0]["domain"]
    assert ["partner_id.commercial_partner_id.ref", "=", B] in domain
    assert ["state", "in", ["sale", "cancel"]] in domain
    assert ["name", "=", "NH-4471"] in domain
    assert ["client_order_ref", "=", "NH-4471"] in domain
    assert "|" in domain


async def test_missing_order_is_not_found_and_message_has_no_leak(world: Any) -> None:
    odoo, _, adapter = world
    odoo.rows["sale.order"] = []
    with pytest.raises(NotFound) as exc:
        await adapter.get_order("B-20001", SO)
    assert exc.value.message == f"order {SO} not found"


async def test_get_buyer_reads_currency_and_incoterm_from_the_x_hl_fields(world: Any) -> None:
    odoo, _, adapter = world
    b = await adapter.get_buyer(B)
    assert b.company == "Nordhavn Interiors ApS"
    assert (b.country, b.currency, b.default_incoterm) == ("DK", "EUR", "FOB")
    assert b.payment_terms == "30/70 T/T"
    assert b.account_flags == []
    assert "res.partner/read" in odoo.methods() or "res.partner/search_read" in odoo.methods()


@pytest.mark.parametrize(
    ("row_value", "expected"), [(True, True), (False, False), ("__missing__", False)]
)
async def test_get_buyer_reads_x_lc_capable(world: Any, row_value: Any, expected: bool) -> None:
    odoo, _, adapter = world
    buyer_row = next(r for r in odoo.rows["res.partner"] if r["ref"] == B)
    if row_value == "__missing__":
        buyer_row.pop("x_lc_capable", None)
    else:
        buyer_row["x_lc_capable"] = row_value
    b = await adapter.get_buyer(B)
    assert b.lc_capable is expected
    assert type(b.lc_capable) is bool
    assert b.payment_terms == "30/70 T/T"  # default terms are still property_payment_term_id


async def test_get_buyer_requests_x_lc_capable_from_odoo(world: Any) -> None:
    odoo, _, adapter = world
    await adapter.get_buyer(B)
    requested = [
        f for body in odoo.bodies("res.partner", "search_read") for f in body.get("fields", [])
    ]
    assert "x_lc_capable" in requested


def test_x_lc_capable_is_a_used_partner_field() -> None:
    assert "x_lc_capable" in FIELDS_USED["res.partner"]


# --- version check and writes -----------------------------------------------------------------
async def test_invoices_are_found_by_origin_and_commercial_partner(world: Any) -> None:
    odoo, _, adapter = world
    invoices = await adapter.get_invoices(B, SO)
    assert [i.number for i in invoices] == ["INV/2026/0001", "INV/2026/0002"]
    moves = [b for b in odoo.bodies("account.move", "search_read")]
    assert moves[0]["domain"] == [
        ["move_type", "=", "out_invoice"],
        ["state", "=", "posted"],
        ["invoice_origin", "=", SO],
        ["commercial_partner_id", "=", 5],
    ]
    assert moves[0]["order"] == "invoice_date asc, id asc"
    assert moves[1]["domain"] == [
        ["move_type", "=", "out_refund"],
        ["state", "=", "posted"],
        ["x_hl_source_invoice_id", "in", [801, 802]],
    ]
    assert not [b for b in odoo.bodies("account.move", "read")]  # no invoice_ids read


async def test_invoices_of_another_buyer_with_the_same_origin_are_not_listed(world: Any) -> None:
    odoo, _, adapter = world
    odoo.rows["account.move"].append(
        {**_invoice(803, "INV/2026/0003", 1.0, "2026-10-21"), "commercial_partner_id": [6, "X"]}
    )
    assert [i.number for i in await adapter.get_invoices(B, SO)] == [
        "INV/2026/0001",
        "INV/2026/0002",
    ]


def test_fields_used_include_the_new_fields() -> None:
    assert "x_hl_source_invoice_id" in FIELDS_USED["account.move"]
    assert "commercial_partner_id" in FIELDS_USED["account.move"]
    assert "reversed_entry_id" not in FIELDS_USED["account.move"]


@pytest.mark.parametrize("name", ["cancel_order", "create_credit_note", "create_refund"])
async def test_stale_version_conflicts_before_any_write(world: Any, name: str) -> None:
    odoo, _, adapter = world
    pre_shipment(odoo)
    kwargs: dict[str, Any] = {"expected_version": "6"}
    if name == "cancel_order":
        kwargs["reason_code"] = "buyer_request"
    else:
        kwargs.update(amount=eur(100), reason="r")
    with pytest.raises(Conflict) as exc:
        await getattr(adapter, name)(B, SO, **kwargs)
    assert exc.value.details["current_version"] == "7"
    assert odoo.writes() == []


async def test_credit_note_creates_posts_then_bumps_the_order(world: Any) -> None:
    odoo, _, adapter = world
    res = await adapter.create_credit_note(
        B, SO, expected_version="7", amount=eur(115000), reason="short shipment"
    )
    seq = [m for m in odoo.methods() if m.split("/")[1] in WRITE_METHODS | {"action_post"}]
    assert seq == ["account.move/create", "account.move/action_post", "sale.order/write"]
    vals = odoo.bodies("account.move", "create")[0]["vals_list"][0]
    assert vals["move_type"] == "out_refund"
    assert vals["x_hl_source_invoice_id"] == 801  # earliest posted invoice
    assert "reversed_entry_id" not in vals  # would auto-reconcile the invoice (erp §10.7)
    assert vals["x_hl_refund_kind"] == "credit_note"
    assert vals["invoice_origin"] == SO
    assert vals["invoice_line_ids"][0][2]["price_unit"] == 1150.0
    assert vals["invoice_line_ids"][0][2]["quantity"] == 1
    bump = odoo.bodies("sale.order", "write")[0]
    assert (bump["ids"], bump["vals"]) == ([OID], {})
    assert res.amount == eur(115000)
    assert res.order_version == "8"
    assert res.number
    assert res.invoice_number == "INV/2026/0001"


async def test_refund_registers_a_payment_after_posting(world: Any) -> None:
    odoo, _, adapter = world
    refund = await adapter.create_refund(
        B, SO, expected_version="7", amount=eur(5000), reason="goodwill"
    )
    seq = [m for m in odoo.methods() if m.split("/")[1] in WRITE_METHODS | {"action_post"}]
    assert seq[:2] == ["account.move/create", "account.move/action_post"]
    assert "account.payment.register/create" in seq
    assert odoo.methods().index("account.payment.register/action_create_payments") > (
        odoo.methods().index("account.payment.register/create")
    )
    assert seq[-1] == "sale.order/write"
    vals = odoo.bodies("account.move", "create")[0]["vals_list"][0]
    assert vals["x_hl_refund_kind"] == "refund"
    assert vals["x_hl_source_invoice_id"] == 801
    assert "reversed_entry_id" not in vals
    wizard = odoo.bodies("account.payment.register", "create")[0]
    refund_id = odoo.rows["account.move"][-1]["id"]
    assert wizard["context"]["active_model"] == "account.move"
    assert wizard["context"]["active_ids"] == [refund_id]
    pay = odoo.bodies("account.payment.register", "action_create_payments")[0]
    assert pay["context"]["dont_redirect_to_payments"] is True
    assert (refund.kind, refund.amount) == ("refund", eur(5000))


@pytest.mark.parametrize(
    "amount",
    [eur(0), eur(-1), Money(amount_minor=100, currency="USD"), eur(1100001)],
    ids=["zero", "negative", "wrong-currency", "above-paid"],
)
async def test_invalid_amounts_fail_validation_without_any_write(world: Any, amount: Money) -> None:
    odoo, _, adapter = world
    with pytest.raises(ValidationError):
        await adapter.create_credit_note(B, SO, expected_version="7", amount=amount, reason="r")
    assert odoo.writes() == []


async def test_cancel_pre_shipment_order(world: Any) -> None:
    odoo, _, adapter = world
    pre_shipment(odoo)
    out = await adapter.cancel_order(B, SO, expected_version="7", reason_code="buyer_request")
    assert odoo.bodies("sale.order", "action_cancel")[0]["ids"] == [OID]
    assert out.status == "CANCELLED"


async def test_cancel_shipped_order_is_rejected_before_writing(world: Any) -> None:
    odoo, _, adapter = world
    with pytest.raises(ValidationError):
        await adapter.cancel_order(B, SO, expected_version="7", reason_code="x")
    assert odoo.writes() == []


async def test_change_order_lines_writes_the_line_command(world: Any) -> None:
    odoo, _, adapter = world
    pre_shipment(odoo)
    await adapter.change_order_lines(
        B, SO, expected_version="7", changes=[LineChange(sku="P-100", new_qty=20)]
    )
    write = odoo.bodies("sale.order", "write")[0]
    assert write["ids"] == [OID]
    [[op, line_id, vals]] = write["vals"]["order_line"]
    assert (op, line_id, vals["product_uom_qty"]) == (1, 101, 20)


async def test_change_order_lines_pins_the_current_unit_price_on_the_line_write(
    world: Any,
) -> None:
    """Odoo re-prices a line from the pricelist when only the quantity is written."""
    odoo, _, adapter = world
    pre_shipment(odoo)
    await adapter.change_order_lines(
        B, SO, expected_version="7", changes=[LineChange(sku="P-100", new_qty=20)]
    )
    write = odoo.bodies("sale.order", "write")[0]
    (command,) = write["vals"]["order_line"]
    assert command[:2] == [1, 101]
    assert command[2] == {
        "product_uom_qty": 20,
        "price_unit": to_odoo(eur(5000)),
        "technical_price_unit": to_odoo(eur(5000)),
    }
    assert {"price_unit", "technical_price_unit"} <= set(FIELDS_USED["sale.order.line"])


async def test_change_order_lines_validation_never_writes(world: Any) -> None:
    odoo, _, adapter = world
    with pytest.raises(ValidationError):  # shipped
        await adapter.change_order_lines(
            B, SO, expected_version="7", changes=[LineChange(sku="P-100", new_qty=1)]
        )
    pre_shipment(odoo)
    with pytest.raises(ValidationError):  # unknown sku
        await adapter.change_order_lines(
            B, SO, expected_version="7", changes=[LineChange(sku="NOPE", new_qty=1)]
        )
    assert odoo.writes() == []


async def test_create_rma_calls_the_addon_helper(world: Any) -> None:
    odoo, _, adapter = world
    rma = await adapter.create_rma(
        B,
        SO,
        expected_version="7",
        lines=[RmaLineInput(sku="P-100", qty=5)],
        reason_code="damaged",
    )
    body = odoo.bodies("sale.order", "hl_create_return")[0]
    assert body["ids"] == [OID]
    assert body["lines"] == [{"sku": "P-100", "qty": 5}]
    assert body["reason"] == "damaged"
    assert rma.so_no == SO
    assert rma.lines == [RmaLineInput(sku="P-100", qty=5)]


async def test_create_rma_unknown_sku_is_rejected_without_writing(world: Any) -> None:
    odoo, _, adapter = world
    with pytest.raises(ValidationError):
        await adapter.create_rma(
            B,
            SO,
            expected_version="7",
            lines=[RmaLineInput(sku="NOPE", qty=1)],
            reason_code="damaged",
        )
    assert odoo.writes() == []


async def test_update_contact_sends_only_given_fields(world: Any) -> None:
    odoo, _, adapter = world
    await adapter.update_contact(B, "C-10421-1", name="Anna L.", role="Buyer")
    body = odoo.bodies("res.partner", "hl_update_contact")[0]
    assert body["ids"] == [31]
    assert {k: v for k, v in body.items() if k != "ids"} == {
        "buyer_id": 5,
        "name": "Anna L.",
        "function": "Buyer",
    }


async def test_update_contact_passes_the_buyer_partner_not_the_contact_as_buyer_id(
    world: Any,
) -> None:
    odoo, _, adapter = world
    await adapter.update_contact(B, "C-10421-1", phone="+45 1")
    body = odoo.bodies("res.partner", "hl_update_contact")[0]
    assert body["ids"] == [31]
    assert body["buyer_id"] == 5
    assert body["buyer_id"] != body["ids"][0]


async def test_create_rma_passes_the_acting_buyer_partner_id(world: Any) -> None:
    odoo, _, adapter = world
    await adapter.create_rma(
        B,
        SO,
        expected_version="7",
        lines=[RmaLineInput(sku="P-100", qty=5)],
        reason_code="damaged",
    )
    body = odoo.bodies("sale.order", "hl_create_return")[0]
    assert body["buyer_id"] == 5
    assert isinstance(body["buyer_id"], int)


async def test_create_claim_body(world: Any) -> None:
    odoo, _, adapter = world
    claim = await adapter.create_claim(
        B,
        SO,
        claim_type="damage",
        lines=[ClaimLineInput(sku="P-100", qty_affected=3, amount=eur(15000))],
        description="cracked",
    )
    vals = odoo.bodies("harborline.claim", "create")[0]["vals_list"][0]
    assert (vals["order_id"], vals["claim_type"], vals["state"]) == (OID, "damage", "submitted")
    assert vals["description"] == "cracked"
    assert vals["line_ids"] == [[0, 0, {"order_line_id": 101, "quantity": 3, "amount": 150.0}]]
    assert claim.claim_id == "CLM-2026-0001"
    assert (claim.so_no, claim.amount) == (SO, eur(15000))


# --- missing or invalid Odoo data must raise, never be defaulted ---------------------------------
def _seed_claim(
    odoo: Odoo, *, quantity: Any = 3.0, reported_at: Any = "2026-12-01 10:00:00"
) -> None:
    odoo.rows["harborline.claim"].append(
        {
            "id": 901,
            "name": "CLM-2026-0009",
            "order_id": [OID, SO],
            "claim_type": "damage",
            "state": "submitted",
            "reported_at": reported_at,
            "description": "x",
            "amount_requested": 150.0,
            "currency_id": [2, "EUR"],
            "line_ids": [951],
        }
    )
    odoo.rows["harborline.claim.line"].append(
        {
            "id": 951,
            "claim_id": [901, "CLM-2026-0009"],
            "order_line_id": [101, "line"],
            "product_id": [201, "Oak side table"],
            "quantity": quantity,
            "amount": 150.0,
        }
    )


async def test_claim_with_integer_valued_float_quantity_is_read(world: Any) -> None:
    odoo, _, adapter = world
    _seed_claim(odoo, quantity=3.0)
    (claim,) = await adapter.get_claims(B, SO)
    assert claim.lines[0].qty_affected == 3
    assert claim.opened_at.isoformat() == "2026-12-01T10:00:00+00:00"


@pytest.mark.parametrize("quantity", [False, None, 0, 0.0, -2.0, 2.5, 0.4])
async def test_claim_quantity_missing_zero_negative_or_fractional_raises(
    world: Any, quantity: Any
) -> None:
    odoo, _, adapter = world
    _seed_claim(odoo, quantity=quantity)
    with pytest.raises(ValidationError, match="quantity"):
        await adapter.get_claims(B, SO)


@pytest.mark.parametrize("reported_at", [False, None, ""])
async def test_claim_without_opened_time_raises_instead_of_inventing_now(
    world: Any, reported_at: Any
) -> None:
    odoo, _, adapter = world
    _seed_claim(odoo, reported_at=reported_at)
    with pytest.raises(ValidationError, match="reported_at"):
        await adapter.get_claims(B, SO)


async def test_order_line_integer_valued_float_quantity_is_read(world: Any) -> None:
    odoo, _, adapter = world
    odoo.rows["sale.order.line"][0]["product_uom_qty"] = 3.0
    order = await adapter.get_order(B, SO)
    assert {ln.sku: ln.qty for ln in order.lines}["P-100"] == 3


@pytest.mark.parametrize("qty", [2.5, 0.4, False, None])
async def test_order_line_non_integer_or_missing_quantity_raises(world: Any, qty: Any) -> None:
    odoo, _, adapter = world
    odoo.rows["sale.order.line"][0]["product_uom_qty"] = qty
    with pytest.raises(ValidationError, match="product_uom_qty"):
        await adapter.get_order(B, SO)


# --- failure mapping and field names ------------------------------------------------------------
async def test_timeout_maps_to_unavailable() -> None:
    odoo = Odoo()
    odoo.raise_exc = httpx.ReadTimeout("slow")
    _, _, adapter = make(odoo)
    with pytest.raises(Unavailable):
        await adapter.get_order(B, SO)


def test_fields_used_exist_in_the_snapshot() -> None:
    snapshot = json.loads(SNAPSHOT.read_text())
    bad = {m: missing_fields(snapshot, m, fs) for m, fs in FIELDS_USED.items()}
    assert {m: f for m, f in bad.items() if f} == {}
    assert FIELDS_USED
    assert "x_hl_version" in FIELDS_USED["sale.order"]
