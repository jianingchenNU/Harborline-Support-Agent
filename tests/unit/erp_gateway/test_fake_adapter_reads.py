"""FakeErpAdapter read methods over tests/fixtures/erp (M1.5)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from common.errors import HarborlineError, NotFound, Unavailable, ValidationError
from common.money import Money
from fakes.erp_builders import maybe_await, state, utc

B = "B-10421"
SO = "SO-2026-01842"


def eur(minor: int) -> Money:
    return Money(amount_minor=minor, currency="EUR")


async def test_find_contact_by_email_is_case_insensitive_and_trimmed(erp: Any) -> None:
    c = await erp.find_contact_by_email("  Anna.Larsen@NORDHAVN.example ")
    assert c is not None
    assert (c.contact_id, c.buyer_id, c.name, c.verified) == ("C-10421-1", B, "Anna Larsen", True)
    assert await erp.find_contact_by_email("nobody@nowhere.example") is None


async def test_get_buyer(erp: Any) -> None:
    b = await erp.get_buyer(B)
    assert b.company == "Nordhavn Interiors ApS"
    assert (b.country, b.currency, b.payment_terms) == ("DK", "EUR", "30/70 T/T")
    assert b.default_incoterm == "FOB"
    assert b.account_flags == []
    assert (await erp.get_buyer("B-30001")).account_flags == ["credit_hold"]
    with pytest.raises(NotFound):
        await erp.get_buyer("B-99999")


async def test_get_buyer_reports_lc_capability_from_the_seed(erp: Any) -> None:
    capable = await erp.get_buyer(B)
    assert capable.lc_capable is True
    assert capable.payment_terms == "30/70 T/T"  # default terms stay the buyer's real default
    for other in ("B-20001", "B-30001", "B-40001"):
        assert (await erp.get_buyer(other)).lc_capable is False


async def test_get_buyer_lc_capable_defaults_to_false_when_the_seed_omits_it(
    tmp_path: Any,
) -> None:
    import json

    from erp_gateway.fake import FakeErpAdapter
    from erp_gateway.tracking import FakeLogisticsGateway
    from fakes.erp_backends import copy_fixture_dir

    seed = copy_fixture_dir(tmp_path / "erp")
    rows = [json.loads(line) for line in (seed / "buyers.jsonl").read_text().splitlines()]
    for r in rows:
        r.pop("lc_capable")
    (seed / "buyers.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    adapter = FakeErpAdapter.from_seed_dir(seed, FakeLogisticsGateway.from_seed_dir(seed))
    assert (await adapter.get_buyer(B)).lc_capable is False


async def test_get_order_by_so_number_and_by_po(erp: Any) -> None:
    by_so = await erp.get_order(B, SO)
    by_po = await erp.get_order(B, "NH-4471")
    assert by_so == by_po
    assert (by_so.so_no, by_so.po_no, by_so.buyer_id) == (SO, "NH-4471", B)
    assert by_so.status == "SHIPPED"
    assert (by_so.incoterm, by_so.payment_terms, by_so.currency) == ("FOB", "30/70 T/T", "EUR")
    assert by_so.total == eur(1100000)
    assert by_so.paid == eur(1100000)
    assert by_so.refunded == eur(0)
    assert (by_so.bl_no, by_so.pol, by_so.pod) == ("HLBN26110457", "CNSHA", "DKAAR")
    assert by_so.version
    assert by_so.created_at == utc(2026, 9, 1, 9)


async def test_get_order_lines(erp: Any) -> None:
    order = await erp.get_order(B, SO)
    rows = {ln.sku: ln for ln in order.lines}
    assert set(rows) == {"P-100", "P-200"}
    assert rows["P-100"].qty == 100
    assert rows["P-100"].unit_price == eur(5000)
    assert rows["P-100"].subtotal == eur(500000)
    assert rows["P-200"].subtotal == eur(600000)
    assert sum(ln.subtotal.amount_minor for ln in order.lines) == order.total.amount_minor


async def test_get_order_without_shipment_has_no_logistics_fields(erp: Any) -> None:
    order = await erp.get_order("B-20001", "SO-2026-02001")
    assert (order.bl_no, order.pol, order.pod) == (None, None, None)
    assert order.status == "IN_PRODUCTION"


async def test_credit_hold_buyer_order_is_on_hold(erp: Any) -> None:
    assert (await erp.get_order("B-30001", "SO-2026-03001")).status == "ON_HOLD"


async def test_other_buyers_order_looks_exactly_like_a_missing_one(erp: Any) -> None:
    async def message(ref: str) -> str:
        with pytest.raises(NotFound) as exc:
            await erp.get_order("B-20001", ref)
        return exc.value.message.replace(ref, "<ref>")

    missing = await message("SO-2026-99999")
    assert await message(SO) == missing
    assert await message("NH-4471") == missing


async def test_list_orders_newest_first_and_scoped(erp: Any) -> None:
    orders = await erp.list_orders(B)
    assert [o.so_no for o in orders] == [SO, "SO-2026-01500"]
    assert orders[0].po_no == "NH-4471"
    assert orders[0].total == eur(1100000)
    assert orders[0].created_at == utc(2026, 9, 1, 9)
    assert [o.so_no for o in await erp.list_orders("B-20001")] == ["SO-2026-02001"]


async def test_list_orders_filters(erp: Any) -> None:
    assert [o.so_no for o in await erp.list_orders(B, status="CANCELLED")] == ["SO-2026-01500"]
    assert [o.so_no for o in await erp.list_orders(B, since=utc(2026, 8, 1))] == [SO]
    assert [o.so_no for o in await erp.list_orders(B, limit=1)] == [SO]


@pytest.mark.parametrize("limit", [0, 21, -1])
async def test_list_orders_limit_bounds(erp: Any, limit: int) -> None:
    with pytest.raises(ValidationError):
        await erp.list_orders(B, limit=limit)


async def test_get_invoices(erp: Any) -> None:
    invoices = await erp.get_invoices(B, SO)
    assert len(invoices) == 2
    assert {i.kind for i in invoices} == {"invoice"}
    assert sorted(i.amount.amount_minor for i in invoices) == [330000, 770000]
    for inv in invoices:
        assert inv.residual == eur(0)
        assert inv.paid == inv.amount
        assert inv.payment_state == "paid"
        assert inv.number


async def test_get_invoices_shows_unpaid_balance(erp: Any) -> None:
    invoices = await erp.get_invoices("B-30001", "SO-2026-03001")
    by_amount = {i.amount.amount_minor: i for i in invoices}
    assert by_amount[30000].payment_state == "paid"
    assert by_amount[70000].payment_state == "not_paid"
    assert by_amount[70000].residual == Money(amount_minor=70000, currency="USD")


async def test_list_documents(erp: Any) -> None:
    docs = await erp.list_documents(B, SO)
    assert [(d.doc_id, d.doc_type, d.number) for d in docs] == [
        ("DOC-1842-CI", "CI", "CI-2026-01842")
    ]
    assert docs[0].issued_at == utc(2026, 11, 19, 9)
    assert (docs[0].sent_at, docs[0].sent_to) == (None, None)


async def test_get_product_and_search(erp: Any) -> None:
    p = await erp.get_product("P-100")
    assert (p.sku, p.description, p.hs_code, p.moq, p.carton_qty) == (
        "P-100",
        "Oak side table",
        "940360",
        50,
        4,
    )
    assert p.certifications == ["FSC"]
    assert p.list_price == Money(amount_minor=5400, currency="USD")
    with pytest.raises(NotFound):
        await erp.get_product("NOPE")
    assert [x.sku for x in await erp.search_products("OAK")] == ["P-100"]
    assert [x.sku for x in await erp.search_products("p-200")] == ["P-200"]
    assert len(await erp.search_products("P-", limit=2)) == 2
    assert await erp.search_products("zzz-nothing") == []


@pytest.mark.parametrize("limit", [0, 11])
async def test_search_products_limit_bounds(erp: Any, limit: int) -> None:
    with pytest.raises(ValidationError):
        await erp.search_products("P", limit=limit)


async def test_claims_and_refund_history_start_empty(erp: Any) -> None:
    assert await erp.get_claims(B, SO) == []
    assert await erp.get_refund_history(B, SO) == []


async def test_claims_and_refund_history_are_scoped(erp: Any) -> None:
    for call in (erp.get_claims, erp.get_refund_history, erp.get_invoices, erp.list_documents):
        with pytest.raises(NotFound):
            await call("B-20001", SO)


async def test_fx_rates(erp: Any) -> None:
    q = await erp.get_fx_rate("USD", "EUR")
    assert (q.from_currency, q.to_currency, q.rate) == ("USD", "EUR", Decimal("0.92"))
    assert isinstance(q.as_of, date)
    assert (await erp.get_fx_rate("USD", "JPY")).rate == Decimal(150)
    assert (await erp.get_fx_rate("EUR", "EUR")).rate == Decimal(1)
    cross = (await erp.get_fx_rate("EUR", "GBP")).rate
    assert abs(cross - Decimal("0.79") / Decimal("0.92")) < Decimal("0.000001")


async def test_fx_unknown_currency_is_an_error(erp: Any) -> None:
    with pytest.raises((NotFound, ValidationError)):
        await erp.get_fx_rate("USD", "XXX")


# --- test hooks ----------------------------------------------------------------------------
async def test_calls_are_recorded_in_order(erp: Any) -> None:
    await erp.get_buyer(B)
    await erp.get_order(B, SO)
    assert erp.calls[-2:] == ["get_buyer", "get_order"]


async def test_fail_next_raises_once_then_recovers(erp: Any) -> None:
    erp.fail_next(Unavailable("ERP down"))
    with pytest.raises(Unavailable):
        await erp.get_order(B, SO)
    assert (await erp.get_order(B, SO)).so_no == SO


async def test_set_order_state_drives_status_and_bumps_version(erp: Any) -> None:
    before = await erp.get_order("B-20001", "SO-2026-02001")
    await maybe_await(
        erp.set_order_state("SO-2026-02001", state(picking="assigned", deposit_paid=True))
    )
    after = await erp.get_order("B-20001", "SO-2026-02001")
    assert after.status == "READY_TO_SHIP"
    assert after.version != before.version


async def test_versions_are_stringified_counters_starting_at_one(erp: Any) -> None:
    assert (await erp.get_order(B, SO)).version == "1"


def test_all_errors_share_the_harborline_base() -> None:
    assert issubclass(NotFound, HarborlineError)
