"""OdooAdapter over Json2Client with an httpx.MockTransport (M1.5 part 2). No network.

The mock serves canned rows per model and records every request, so the tests can assert
paths, request bodies and the order of calls (reads first, no write before the version check).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from common.errors import Conflict, NotFound, Unavailable, ValidationError
from common.money import Money
from erp_gateway.idempotency import payload_hash
from erp_gateway.json2 import Json2Client
from erp_gateway.models import ClaimLineInput, IdempotencyRecord, LineChange, RmaLineInput
from erp_gateway.money import to_odoo
from erp_gateway.odoo import FIELDS_USED, OdooAdapter
from erp_gateway.snapshot import missing_fields
from erp_gateway.tracking import FakeLogisticsGateway
from fakes.erp_builders import idem_key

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
    "hl_create_claim",
    "hl_register_document_sent",
    "hl_change_order_lines",
    "hl_cancel_order",
    "hl_book_credit_note",
    "hl_book_refund",
}
HL_WRITES = {m for m in ALLOWED_METHODS if m.startswith("hl_")}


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
        "harborline.idempotency.log": [],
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
        try:
            return httpx.Response(200, json=self._serve(model, method, body))
        except _OdooError as exc:
            return httpx.Response(
                422,
                json={
                    "name": "odoo.exceptions.ValidationError",
                    "message": str(exc),
                    "arguments": [str(exc)],
                    "debug": "",
                },
            )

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
        if method in HL_WRITES:
            return self._hl_write(model, method, body)
        return True

    # --- the addon's idempotent write helpers (one call per gateway write) -----------------
    # Assumed wire contract (tests/unit/erp_gateway/test_odoo_adapter.py is the only place it
    # is written down for the mock): a helper returns the JSON `result` dict that the ledger
    # stores; create-ish helpers return the primary record id and `order_version` (the
    # `x_hl_version` after the write) so that a duplicate returns the original identity.
    def ledger(self) -> list[dict[str, Any]]:
        return self.rows["harborline.idempotency.log"]

    def _hl_write(self, model: str, method: str, body: dict[str, Any]) -> dict[str, Any]:
        key, phash = body["idempotency_key"], body["payload_hash"]
        hit = next((r for r in self.ledger() if r["key"] == key), None)
        if hit is not None:
            if hit["payload_hash"] != phash:
                raise _OdooError(f"idempotency_key_reuse: {key}")
            stored: dict[str, Any] = json.loads(hit["result"])
            return stored
        res_ids, result = self._hl_apply(model, method, body)
        self.ledger().append(
            {
                "id": len(self.ledger()) + 1,
                "key": key,
                "operation": method,
                "res_model": model,
                "res_ids": json.dumps(res_ids),
                "payload_hash": phash,
                "result": json.dumps(result),
                "create_date": "2026-12-01 10:00:00",
            }
        )
        return result

    def _bump(self) -> int:
        self.order["x_hl_version"] += 1
        return int(self.order["x_hl_version"])

    def _hl_apply(
        self, model: str, method: str, body: dict[str, Any]
    ) -> tuple[list[int], dict[str, Any]]:
        if method == "hl_create_return":
            return [777], {
                "picking_id": 777,
                "name": "WH/IN/00001",
                "state": "assigned",
                "order_version": self._bump(),
            }
        if method in ("hl_book_credit_note", "hl_book_refund"):
            self.next_id += 1
            kind = "refund" if method == "hl_book_refund" else "credit_note"
            self.rows["account.move"].append(
                {
                    "id": self.next_id,
                    "name": f"RINV/2026/{self.next_id}",
                    "move_type": "out_refund",
                    "state": "posted",
                    "payment_state": "paid" if kind == "refund" else "not_paid",
                    "amount_total": body["amount"],
                    "amount_residual": 0.0,
                    "invoice_date": "2026-12-01",
                    "invoice_date_due": "2026-12-01",
                    "invoice_origin": SO,
                    "currency_id": [2, "EUR"],
                    "partner_id": [5, "Nordhavn Interiors ApS"],
                    "commercial_partner_id": [5, "Nordhavn Interiors ApS"],
                    "x_hl_source_invoice_id": [801, "INV"],
                    "x_hl_refund_kind": kind,
                    "create_date": "2026-12-01 10:00:00",
                }
            )
            return [self.next_id], {"move_id": self.next_id, "order_version": self._bump()}
        if method == "hl_create_claim":
            self._serve(
                "harborline.claim",
                "create",
                {
                    "vals_list": [
                        {
                            "order_id": OID,
                            "claim_type": body["claim_type"],
                            "description": body["description"],
                            "state": "submitted",
                            "line_ids": [
                                [0, 0, {"order_line_id": 101, "quantity": 3, "amount": 150.0}]
                            ],
                        }
                    ]
                },
            )
            claim_id = int(self.rows["harborline.claim"][-1]["id"])
            return [claim_id], {"claim_id": claim_id}
        if method == "hl_cancel_order":
            self.order["state"] = "cancel"
            return [OID], {"order_version": self._bump()}
        if method == "hl_change_order_lines":
            return [OID], {"order_version": self._bump()}
        if method == "hl_register_document_sent":
            return [301], {"doc_id": 301}
        # hl_update_contact
        for r in self.rows["res.partner"]:
            if r["id"] in body["ids"]:
                r.update({k: v for k, v in body.items() if k in ("name", "phone", "function")})
        return list(body["ids"]), {"contact_id": body["ids"][0]}


class _OdooError(Exception):
    """An Odoo ValidationError raised by a mocked addon helper."""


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


async def test_a_fee_invoice_has_the_cancellation_fee_purpose(world: Any) -> None:
    # M2 gate round 2 (R2): `x_hl_fee_for_order_id` set -> purpose "cancellation_fee"
    odoo, _, adapter = world
    odoo.rows["account.move"].append(
        {
            **_invoice(803, "INV/2026/0003", 150.0, "2026-10-21"),
            "x_hl_fee_for_order_id": [OID, SO],
        }
    )
    purposes = {i.number: i.purpose for i in await adapter.get_invoices(B, SO)}
    assert purposes == {
        "INV/2026/0001": "sale",
        "INV/2026/0002": "sale",
        "INV/2026/0003": "cancellation_fee",
    }


def test_the_fee_marker_is_a_used_move_field() -> None:
    assert "x_hl_fee_for_order_id" in FIELDS_USED["account.move"]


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
        await getattr(adapter, name)(B, SO, idempotency_key=idem_key(), **kwargs)
    assert exc.value.details["current_version"] == "7"
    assert odoo.writes() == []


async def test_credit_note_is_one_helper_call(world: Any) -> None:
    odoo, _, adapter = world
    res = await adapter.create_credit_note(
        B,
        SO,
        expected_version="7",
        amount=eur(115000),
        reason="short shipment",
        idempotency_key="k-cn-1",
    )
    assert [m for m in odoo.methods() if m.split("/")[1] in WRITE_METHODS | {"action_post"}] == []
    assert odoo.writes() == ["sale.order/hl_book_credit_note"]
    body = odoo.bodies("sale.order", "hl_book_credit_note")[0]
    assert body["ids"] == [OID]
    assert body["buyer_id"] == 5  # the company partner id, not a contact
    assert body["idempotency_key"] == "k-cn-1"
    assert body["payload_hash"] == payload_hash(
        "create_credit_note",
        B,
        {"so_no": SO, "amount": eur(115000), "reason": "short shipment"},
    )
    assert body["amount"] == 1150.0
    assert body["reason"] == "short shipment"
    assert body["source_invoice_id"] == 801  # earliest posted invoice
    assert res.amount == eur(115000)
    assert res.order_version == "8"
    assert res.number
    assert res.invoice_number == "INV/2026/0001"


async def test_refund_is_one_helper_call(world: Any) -> None:
    odoo, _, adapter = world
    refund = await adapter.create_refund(
        B,
        SO,
        expected_version="7",
        amount=eur(5000),
        reason="goodwill",
        idempotency_key="k-rf-1",
    )
    assert odoo.writes() == ["sale.order/hl_book_refund"]  # no wizard, no separate posting
    body = odoo.bodies("sale.order", "hl_book_refund")[0]
    assert body["ids"] == [OID]
    assert body["buyer_id"] == 5
    assert body["idempotency_key"] == "k-rf-1"
    assert body["payload_hash"] == payload_hash(
        "create_refund", B, {"so_no": SO, "amount": eur(5000), "reason": "goodwill"}
    )
    assert body["amount"] == 50.0
    assert body["reason"] == "goodwill"
    assert body["source_invoice_id"] == 801
    assert (refund.kind, refund.amount, refund.reason) == ("refund", eur(5000), "goodwill")


@pytest.mark.parametrize(
    "amount",
    [eur(0), eur(-1), Money(amount_minor=100, currency="USD"), eur(1100001)],
    ids=["zero", "negative", "wrong-currency", "above-paid"],
)
async def test_invalid_amounts_fail_validation_without_any_write(world: Any, amount: Money) -> None:
    odoo, _, adapter = world
    with pytest.raises(ValidationError):
        await adapter.create_credit_note(
            B, SO, expected_version="7", amount=amount, reason="r", idempotency_key=idem_key()
        )
    assert odoo.writes() == []


async def test_cancel_pre_shipment_order(world: Any) -> None:
    odoo, _, adapter = world
    pre_shipment(odoo)
    out = await adapter.cancel_order(
        B, SO, expected_version="7", reason_code="buyer_request", idempotency_key="k-cx-1"
    )
    assert odoo.writes() == ["sale.order/hl_cancel_order"]
    body = odoo.bodies("sale.order", "hl_cancel_order")[0]
    assert body["ids"] == [OID]
    assert (body["buyer_id"], body["idempotency_key"]) == (5, "k-cx-1")
    assert out.status == "CANCELLED"


async def test_cancel_shipped_order_is_rejected_before_writing(world: Any) -> None:
    odoo, _, adapter = world
    with pytest.raises(ValidationError):
        await adapter.cancel_order(
            B, SO, expected_version="7", reason_code="x", idempotency_key=idem_key()
        )
    assert odoo.writes() == []


async def test_change_order_lines_is_one_helper_call(world: Any) -> None:
    odoo, _, adapter = world
    pre_shipment(odoo)
    await adapter.change_order_lines(
        B,
        SO,
        expected_version="7",
        changes=[LineChange(sku="P-100", new_qty=20)],
        idempotency_key="k-ln-1",
    )
    assert odoo.writes() == ["sale.order/hl_change_order_lines"]
    body = odoo.bodies("sale.order", "hl_change_order_lines")[0]
    assert body["ids"] == [OID]
    assert (body["buyer_id"], body["idempotency_key"]) == (5, "k-ln-1")
    assert re.fullmatch(r"[0-9a-f]{64}", body["payload_hash"])
    (change,) = body["changes"]  # key names are the helper's; the values are the contract
    assert {101, 20} <= set(change.values())


async def test_change_order_lines_pins_the_current_unit_price_in_the_helper_call(
    world: Any,
) -> None:
    """Odoo re-prices a line from the pricelist when only the quantity is written."""
    odoo, _, adapter = world
    pre_shipment(odoo)
    await adapter.change_order_lines(
        B,
        SO,
        expected_version="7",
        changes=[LineChange(sku="P-100", new_qty=20)],
        idempotency_key=idem_key(),
    )
    (change,) = odoo.bodies("sale.order", "hl_change_order_lines")[0]["changes"]
    assert to_odoo(eur(5000)) in set(change.values())
    assert {"price_unit", "technical_price_unit"} <= set(FIELDS_USED["sale.order.line"])


async def test_change_order_lines_validation_never_writes(world: Any) -> None:
    odoo, _, adapter = world
    with pytest.raises(ValidationError):  # shipped
        await adapter.change_order_lines(
            B,
            SO,
            expected_version="7",
            changes=[LineChange(sku="P-100", new_qty=1)],
            idempotency_key=idem_key(),
        )
    pre_shipment(odoo)
    with pytest.raises(ValidationError):  # unknown sku
        await adapter.change_order_lines(
            B,
            SO,
            expected_version="7",
            changes=[LineChange(sku="NOPE", new_qty=1)],
            idempotency_key=idem_key(),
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
        idempotency_key="k-rma-1",
    )
    assert odoo.writes() == ["sale.order/hl_create_return"]
    body = odoo.bodies("sale.order", "hl_create_return")[0]
    assert body["ids"] == [OID]
    assert body["lines"] == [{"sku": "P-100", "qty": 5}]
    assert body["reason"] == "damaged"
    assert body["idempotency_key"] == "k-rma-1"
    assert re.fullmatch(r"[0-9a-f]{64}", body["payload_hash"])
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
            idempotency_key=idem_key(),
        )
    assert odoo.writes() == []


async def test_update_contact_sends_only_given_fields(world: Any) -> None:
    odoo, _, adapter = world
    await adapter.update_contact(
        B, "C-10421-1", name="Anna L.", role="Buyer", idempotency_key=idem_key()
    )
    body = odoo.bodies("res.partner", "hl_update_contact")[0]
    assert body["ids"] == [31]
    rest = {k: v for k, v in body.items() if k not in ("ids", "idempotency_key", "payload_hash")}
    assert rest == {"buyer_id": 5, "name": "Anna L.", "function": "Buyer"}
    assert body["idempotency_key"]
    assert re.fullmatch(r"[0-9a-f]{64}", body["payload_hash"])


async def test_update_contact_passes_the_buyer_partner_not_the_contact_as_buyer_id(
    world: Any,
) -> None:
    odoo, _, adapter = world
    await adapter.update_contact(B, "C-10421-1", phone="+45 1", idempotency_key=idem_key())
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
        idempotency_key=idem_key(),
    )
    body = odoo.bodies("sale.order", "hl_create_return")[0]
    assert body["buyer_id"] == 5
    assert isinstance(body["buyer_id"], int)


async def test_create_claim_is_one_helper_call(world: Any) -> None:
    odoo, _, adapter = world
    claim = await adapter.create_claim(
        B,
        SO,
        claim_type="damage",
        lines=[ClaimLineInput(sku="P-100", qty_affected=3, amount=eur(15000))],
        description="cracked",
        idempotency_key="k-cl-1",
    )
    assert odoo.writes() == ["sale.order/hl_create_claim"]
    body = odoo.bodies("sale.order", "hl_create_claim")[0]
    assert body["ids"] == [OID]
    assert (body["buyer_id"], body["idempotency_key"]) == (5, "k-cl-1")
    assert (body["claim_type"], body["description"]) == ("damage", "cracked")
    assert len(body["lines"]) == 1
    assert re.fullmatch(r"[0-9a-f]{64}", body["payload_hash"])
    assert claim.claim_id == "CLM-2026-0001"
    assert (claim.so_no, claim.amount) == (SO, eur(15000))


# --- idempotency ledger (erp-integration §3, §9) -------------------------------------------------
def _credit_notes(odoo: Odoo) -> list[dict[str, Any]]:
    return [m for m in odoo.rows["account.move"] if m["move_type"] == "out_refund"]


async def test_lookup_idempotency_reads_the_ledger_row_by_key(world: Any) -> None:
    odoo, _, adapter = world
    odoo.ledger().append(
        {
            "id": 5,
            "key": "k-found",
            "operation": "create_credit_note",
            "res_model": "account.move",
            "res_ids": "[801, 802]",
            "payload_hash": "ab" * 32,
            "result": json.dumps({"move_id": 801, "order_version": 8}),
            "create_date": "2026-12-01 10:00:00",
        }
    )
    rec = await adapter.lookup_idempotency("k-found")
    assert isinstance(rec, IdempotencyRecord)
    assert rec.key == "k-found"
    assert rec.operation == "create_credit_note"
    assert rec.res_model == "account.move"
    assert rec.res_ids == ["801", "802"]
    assert rec.payload_hash == "ab" * 32
    assert rec.result == {"move_id": 801, "order_version": 8}
    assert rec.created_at.isoformat() == "2026-12-01T10:00:00+00:00"
    (body,) = odoo.bodies("harborline.idempotency.log", "search_read")
    assert ["key", "=", "k-found"] in body["domain"]
    assert odoo.writes() == []


async def test_lookup_idempotency_unknown_key_is_none(world: Any) -> None:
    odoo, _, adapter = world
    assert await adapter.lookup_idempotency("k-nope") is None
    assert odoo.writes() == []


async def test_duplicate_credit_note_writes_once_and_returns_the_original(world: Any) -> None:
    odoo, _, adapter = world
    args: dict[str, Any] = {"amount": eur(115000), "reason": "short", "idempotency_key": "k-dup"}
    first = await adapter.create_credit_note(B, SO, expected_version="7", **args)
    again = await adapter.create_credit_note(B, SO, expected_version="7", **args)
    assert len(_credit_notes(odoo)) == 1
    assert len(odoo.ledger()) == 1
    assert (again.credit_note_id, again.number, again.order_version) == (
        first.credit_note_id,
        first.number,
        first.order_version,
    )


async def test_duplicate_after_the_version_moved_returns_the_stored_result(world: Any) -> None:
    odoo, _, adapter = world
    first = await adapter.create_credit_note(
        B, SO, expected_version="7", amount=eur(100), reason="r", idempotency_key="k-first"
    )
    await adapter.create_credit_note(  # another write moves the order version on
        B,
        SO,
        expected_version=first.order_version,
        amount=eur(200),
        reason="r",
        idempotency_key="k-second",
    )
    again = await adapter.create_credit_note(  # retry with the original, now stale, version
        B, SO, expected_version="7", amount=eur(100), reason="r", idempotency_key="k-first"
    )
    assert again.credit_note_id == first.credit_note_id
    assert again.order_version == first.order_version == "8"
    assert len(_credit_notes(odoo)) == 2
    assert [r["key"] for r in odoo.ledger()] == ["k-first", "k-second"]


async def test_the_payload_hash_ignores_the_expected_version(world: Any) -> None:
    odoo, _, adapter = world
    args: dict[str, Any] = {"amount": eur(100), "reason": "r"}
    await adapter.create_credit_note(B, SO, expected_version="7", idempotency_key="k-h1", **args)
    await adapter.create_credit_note(B, SO, expected_version="8", idempotency_key="k-h2", **args)
    first, second = odoo.bodies("sale.order", "hl_book_credit_note")[:2]
    assert first["payload_hash"] == second["payload_hash"]


async def test_same_key_with_a_different_payload_is_rejected(world: Any) -> None:
    odoo, _, adapter = world
    await adapter.create_credit_note(
        B, SO, expected_version="7", amount=eur(100), reason="r", idempotency_key="k-reuse"
    )
    with pytest.raises(ValidationError, match="idempotency_key_reuse"):
        await adapter.create_credit_note(
            B, SO, expected_version="8", amount=eur(999), reason="r", idempotency_key="k-reuse"
        )
    assert len(_credit_notes(odoo)) == 1
    assert len(odoo.ledger()) == 1


async def test_different_args_give_different_hashes_and_same_args_the_same(world: Any) -> None:
    odoo, _, adapter = world
    for key, minor in (("k-a", 100), ("k-b", 200), ("k-c", 100)):
        await adapter.create_refund(
            B,
            SO,
            expected_version=str(odoo.order["x_hl_version"]),
            amount=eur(minor),
            reason="r",
            idempotency_key=key,
        )
    a, b, c = (x["payload_hash"] for x in odoo.bodies("sale.order", "hl_book_refund"))
    assert a != b
    assert a == c


async def test_a_rejected_write_leaves_no_ledger_row(world: Any) -> None:
    odoo, _, adapter = world
    with pytest.raises(ValidationError):
        await adapter.create_credit_note(
            B, SO, expected_version="7", amount=eur(0), reason="r", idempotency_key="k-bad"
        )
    with pytest.raises(Conflict):
        await adapter.create_credit_note(
            B, SO, expected_version="6", amount=eur(100), reason="r", idempotency_key="k-bad"
        )
    assert odoo.ledger() == []
    assert await adapter.lookup_idempotency("k-bad") is None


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
