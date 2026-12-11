"""M1.2 (data.md §2): D1 -> neutral seed JSONL. Unit + property tests for the transform."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from transform_online_retail import (
    TransformConfig,
    carton_qty_for,
    convert_minor,
    hs_code_for,
    is_valid_iso6346,
    iso6346_check_digit,
    round_to_carton,
    shift_dates,
    transform,
    usd_minor_from_gbp,
    write_build,
)

from erp_gateway.seed import SEED_FILES

NOW = datetime(2026, 12, 9, tzinfo=UTC)
CARTONS = {6, 12, 24, 48}
NO_DEADLINE = settings(deadline=None)

# --------------------------------------------------------------------------- ISO 6346


@pytest.mark.parametrize("number", ["CSQU3054383", "MSKU9070323", "ABCU0000070"])
def test_known_valid_container_numbers(number: str) -> None:
    assert is_valid_iso6346(number)
    assert iso6346_check_digit(number[:10]) == int(number[10])


def test_check_digit_ten_maps_to_zero() -> None:
    # weighted sum of ABCU000007 is 10 (mod 11)
    assert iso6346_check_digit("ABCU000007") == 0
    assert is_valid_iso6346("ABCU0000070")
    assert not is_valid_iso6346("ABCU0000071")


@pytest.mark.parametrize(
    "number", ["", "CSQU305438", "CSQU30543833", "CSQU3054384", "csqu3054383", "CSQU30A4383"]
)
def test_invalid_container_numbers(number: str) -> None:
    assert not is_valid_iso6346(number)


@given(
    owner=st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ", min_size=3, max_size=3),
    category=st.sampled_from("UJZ"),
    serial=st.integers(0, 999_999),
)
@NO_DEADLINE
def test_check_digit_roundtrip(owner: str, category: str, serial: int) -> None:
    first10 = f"{owner}{category}{serial:06d}"
    digit = iso6346_check_digit(first10)
    assert 0 <= digit <= 9
    assert is_valid_iso6346(f"{first10}{digit}")
    assert not is_valid_iso6346(f"{first10}{(digit + 1) % 10}")


# --------------------------------------------------------------------------- money helpers


def test_usd_minor_from_gbp_default_config() -> None:
    # 1.00 GBP * 1.27 * 1.55 * 100 = 196.85 -> 197
    assert usd_minor_from_gbp(Decimal("1.00"), TransformConfig()) == 197


@pytest.mark.parametrize(
    ("price", "expected"), [("0.005", 0), ("0.015", 2), ("0.025", 2), ("0.035", 4), ("0.045", 4)]
)
def test_usd_minor_from_gbp_is_round_half_even(price: str, expected: int) -> None:
    cfg = TransformConfig(gbp_usd=Decimal(1), inflation=Decimal(1))
    result = usd_minor_from_gbp(Decimal(price), cfg)
    assert type(result) is int
    assert result == expected


@given(a=st.decimals(0, 5000, places=2), b=st.decimals(0, 5000, places=2))
@NO_DEADLINE
def test_usd_minor_from_gbp_monotone_and_int(a: Decimal, b: Decimal) -> None:
    cfg = TransformConfig()
    lo, hi = sorted((a, b))
    r_lo, r_hi = usd_minor_from_gbp(lo, cfg), usd_minor_from_gbp(hi, cfg)
    assert type(r_lo) is int
    assert r_lo <= r_hi
    expected = int((lo * cfg.gbp_usd * cfg.inflation * 100).quantize(Decimal(1), ROUND_HALF_EVEN))
    assert r_lo == expected


@given(a=st.integers(1, 10_000_000), b=st.integers(1, 10_000_000))
def test_carton_qty_in_band_and_non_increasing(a: int, b: int) -> None:
    lo, hi = sorted((a, b))
    assert carton_qty_for(lo) in CARTONS
    assert carton_qty_for(hi) in CARTONS
    assert carton_qty_for(lo) >= carton_qty_for(hi)


def test_carton_qty_extremes() -> None:
    assert carton_qty_for(1) == 48
    assert carton_qty_for(10_000_000) == 6


@given(qty=st.integers(0, 100_000), carton=st.sampled_from(sorted(CARTONS)))
def test_round_to_carton(qty: int, carton: int) -> None:
    result = round_to_carton(qty, carton)
    assert result % carton == 0
    assert result >= carton
    assert result >= qty
    assert result == carton or result - carton < qty  # smallest such multiple


def test_round_to_carton_examples() -> None:
    assert round_to_carton(1, 12) == 12
    assert round_to_carton(12, 12) == 12
    assert round_to_carton(13, 12) == 24
    assert round_to_carton(0, 6) == 6


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("BLUE COFFEE MUG", "6912"),
        ("blue coffee mug", "6912"),
        ("Coffee MUGS set", "6912"),
        ("PARTY CANDLE", "3406"),  # first match in map order: candle before party
        ("ENAMEL TEAPOT", None),
        ("", None),
    ],
)
def test_hs_code_for(description: str, expected: str | None, hs_map: dict[str, str]) -> None:
    assert hs_code_for(description, hs_map) == expected


def test_hs_code_first_match_follows_map_order() -> None:
    assert hs_code_for("PARTY MUG", {"mug": "6912", "party": "4823"}) == "6912"
    assert hs_code_for("PARTY MUG", {"party": "4823", "mug": "6912"}) == "4823"


def test_hs_code_keyword_case_insensitive_both_sides() -> None:
    assert hs_code_for("tin sign", {"SIGN": "8310"}) == "8310"


# --------------------------------------------------------------------------- shift_dates

_dates = st.lists(
    st.datetimes(
        datetime(2005, 1, 1),  # noqa: DTZ001
        datetime(2040, 1, 1),  # noqa: DTZ001
        timezones=st.just(UTC),
    ),
    min_size=1,
    max_size=30,
)


@given(dates=_dates)
@NO_DEADLINE
def test_shift_dates_properties(dates: list[datetime]) -> None:
    shifted = shift_dates(dates, NOW)
    assert len(shifted) == len(dates)
    offsets = {s - d for s, d in zip(shifted, dates, strict=True)}
    assert len(offsets) == 1  # one constant offset: order and every gap preserved
    assert all(s <= NOW for s in shifted)
    assert NOW - timedelta(days=60) <= max(shifted) <= NOW
    assert all(s.utcoffset() == timedelta(0) for s in shifted)


def test_shift_dates_empty() -> None:
    assert shift_dates([], NOW) == []


def test_shift_dates_example() -> None:
    dates = [datetime(2010, 1, 1, tzinfo=UTC), datetime(2011, 12, 9, tzinfo=UTC)]
    shifted = shift_dates(dates, NOW)
    assert shifted[1] - shifted[0] == dates[1] - dates[0]
    assert shifted[0] < shifted[1] <= NOW


# --------------------------------------------------------------------------- convert_minor

FX = {
    "USD": Decimal(1),
    "EUR": Decimal("0.9"),
    "GBP": Decimal("0.8"),
    "JPY": Decimal(150),
    "BHD": Decimal("0.376"),
}


def test_convert_minor_exponents() -> None:
    assert convert_minor(10_000, "USD", FX) == 10_000
    assert convert_minor(10_000, "EUR", FX) == 9_000  # 90.00 EUR
    assert convert_minor(10_000, "JPY", FX) == 15_000  # 15000 yen, 0 dp
    assert convert_minor(10_000, "BHD", FX) == 37_600  # 37.600 BHD, 3 dp


def test_convert_minor_rounds_half_even() -> None:
    fx = {"JPY": Decimal(250)}
    assert convert_minor(1, "JPY", fx) == 2  # 0.01 USD = 2.5 yen -> 2
    assert convert_minor(3, "JPY", {"JPY": Decimal(50)}) == 2  # 1.5 -> 2
    assert convert_minor(1, "JPY", {"JPY": Decimal(50)}) == 0  # 0.5 -> 0


@given(amount=st.integers(0, 10**9), cur=st.sampled_from(sorted(FX)))
def test_convert_minor_returns_int(amount: int, cur: str) -> None:
    assert type(convert_minor(amount, cur, FX)) is int


# --------------------------------------------------------------------------- transform output

SO_RE = re.compile(r"^SO-2026-\d{5}$")
FIRST_GENERATED_SO = 10001  # below 10000 is reserved for the hand-made feature fixtures
COUNTRY_CURRENCY = {
    "GB": "GBP",
    "DE": "EUR",
    "FR": "EUR",
    "IE": "EUR",
    "US": "USD",
    "AU": "AUD",
    "JP": "JPY",
    "BH": "BHD",
}
ORDER_RANK = {
    "PENDING_DEPOSIT": 0,
    "IN_PRODUCTION": 1,
    "READY_TO_SHIP": 2,
    "SHIPPED": 3,
    "ARRIVED": 4,
    "DELIVERED": 5,
}
DCSA_SEQUENCE = [
    ("GTOT", "EMPTY"),
    ("STUF", None),
    ("GTIN", "LADEN"),
    ("LOAD", None),
    ("DEPA", None),
    ("ARRI", None),
    ("DISC", None),
    ("GTOT", "LADEN"),
]
# (stem, field) -> stem the field must reference
FKS = {
    ("contacts", "buyer_ref"): "buyers",
    ("orders", "buyer_ref"): "buyers",
    ("order_lines", "order_ref"): "orders",
    ("order_lines", "product_ref"): "products",
    ("invoices", "order_ref"): "orders",
    ("payments", "invoice_ref"): "invoices",
    ("credit_notes", "order_ref"): "orders",
    ("shipments", "order_ref"): "orders",
    ("equipment", "shipment_ref"): "shipments",
    ("events", "shipment_ref"): "shipments",
    ("events", "equipment_ref"): "equipment",
    ("documents", "order_ref"): "orders",
}


def _dump(built: dict[str, list[Any]]) -> dict[str, list[dict[str, Any]]]:
    return {k: [r.model_dump(mode="json") for r in v] for k, v in built.items()}


def test_transform_keys_and_types(built: dict[str, list[Any]]) -> None:
    assert set(built) == set(SEED_FILES)
    for stem, records in built.items():
        assert all(isinstance(r, SEED_FILES[stem]) for r in records)
    for stem in ("fx_rates", "products", "buyers", "contacts", "orders", "order_lines"):
        assert built[stem], stem
    assert built["credit_notes"]
    assert built["shipments"]
    assert built["events"]


def test_refs_unique_per_file(built: dict[str, list[Any]]) -> None:
    for stem, records in built.items():
        refs = [r.ref for r in records]
        assert len(refs) == len(set(refs)), stem


def test_rows_without_customer_are_dropped(
    built: dict[str, list[Any]], raw_rows: list[Any]
) -> None:
    assert any(r.customer_id is None for r in raw_rows)  # fixture sanity
    known = {f"B-{r.customer_id}" for r in raw_rows if r.customer_id is not None}
    refs = {b.ref for b in built["buyers"]}
    assert refs
    assert refs <= known
    assert all(b.ref != "B-" and b.ref != "B-None" for b in built["buyers"])
    assert all(o.buyer_ref in refs for o in built["orders"])


def test_money_fields_are_int(built: dict[str, list[Any]]) -> None:
    checked = 0
    for records in built.values():
        for rec in records:
            for name, value in rec.model_dump().items():
                if name.endswith("_minor"):
                    assert type(value) is int, (rec.ref, name)
                    checked += 1
                if name == "qty":
                    assert type(value) is int
                    assert value > 0
    assert checked > 0


def test_order_total_equals_sum_of_lines(built: dict[str, list[Any]]) -> None:
    sums: dict[str, int] = {}
    for line in built["order_lines"]:
        assert line.subtotal_minor == line.qty * line.price_unit_minor
        sums[line.order_ref] = sums.get(line.order_ref, 0) + line.subtotal_minor
    for order in built["orders"]:
        assert order.amount_total_minor == sums.get(order.ref, 0)
        assert order.amount_total_minor > 0


def test_foreign_keys_resolve(built: dict[str, list[Any]]) -> None:
    refs = {stem: {r.ref for r in records} for stem, records in built.items()}
    for (stem, field), target in FKS.items():
        for rec in built[stem]:
            value = getattr(rec, field)
            if value is None:
                assert field == "equipment_ref"
                continue
            assert value in refs[target], (stem, rec.ref, field, value)


def test_generated_so_numbers_start_at_10001_and_are_consecutive(
    built: dict[str, list[Any]],
) -> None:
    numbers = sorted(int(o.so_no.rsplit("-", 1)[1]) for o in built["orders"])
    assert numbers
    assert numbers[0] == FIRST_GENERATED_SO
    assert numbers == list(range(FIRST_GENERATED_SO, FIRST_GENERATED_SO + len(numbers)))
    assert numbers[-1] <= 99999


def test_ref_formats(built: dict[str, list[Any]]) -> None:
    for o in built["orders"]:
        assert SO_RE.match(o.ref)
        assert o.so_no == o.ref
    for b in built["buyers"]:
        assert re.fullmatch(r"B-\d+", b.ref)
        assert re.fullmatch(r"[A-Z]{2}", b.country)
    for p in built["products"]:
        assert p.ref == f"P-{p.sku}"
    for line in built["order_lines"]:
        assert line.ref.startswith(f"{line.order_ref}-L")


def test_products_catalog_rules(
    built: dict[str, list[Any]], raw_rows: list[Any], hs_map: dict[str, str], cfg: Any
) -> None:
    desc = {r.stock_code: r.description for r in raw_rows}
    gbp = {r.stock_code: r.price for r in raw_rows}  # fixture has one price per code
    assert 0 < len(built["products"]) <= cfg.n_products
    for p in built["products"]:
        assert p.carton_qty in CARTONS
        assert p.moq >= p.carton_qty
        assert p.moq % p.carton_qty == 0
        assert p.hs_code == hs_code_for(desc[p.sku], hs_map)
        assert p.list_price_usd_minor == usd_minor_from_gbp(gbp[p.sku], cfg)
        assert p.carton_qty == carton_qty_for(p.list_price_usd_minor)
    assert any(p.hs_code is None for p in built["products"])
    assert {"6912", "3406", "9404", "4202", "8310", "4823"} <= {
        p.hs_code for p in built["products"]
    }


def test_buyers_currency_follows_country_map(built: dict[str, list[Any]]) -> None:
    by_ref = {b.ref: b for b in built["buyers"]}
    countries = {b.country for b in by_ref.values()}
    assert {"GB", "DE", "FR", "US", "AU", "JP", "BH"} <= countries
    for b in by_ref.values():
        assert b.currency == COUNTRY_CURRENCY[b.country]
    for o in built["orders"]:
        assert o.currency == by_ref[o.buyer_ref].currency
    for inv in built["invoices"]:
        order = next(o for o in built["orders"] if o.ref == inv.order_ref)
        assert inv.currency == order.currency
    assert {b.currency for b in by_ref.values()} >= {"JPY", "BHD"}


def test_buyer_flags_subset(built: dict[str, list[Any]]) -> None:
    allowed = {"vip", "credit_hold"}
    assert all(set(b.flags) <= allowed for b in built["buyers"])
    assert any(b.flags for b in built["buyers"])  # flag_rate=0.5 in the test config


def test_contacts(built: dict[str, list[Any]]) -> None:
    per_buyer: dict[str, int] = {}
    for c in built["contacts"]:
        assert c.email.endswith(".example")
        assert c.email.count("@") == 1
        per_buyer[c.buyer_ref] = per_buyer.get(c.buyer_ref, 0) + 1
    assert set(per_buyer) == {b.ref for b in built["buyers"]}
    assert all(1 <= n <= 3 for n in per_buyer.values())
    assert any(c.verified for c in built["contacts"])


def test_credit_notes_only_against_earlier_orders(built: dict[str, list[Any]]) -> None:
    orders = {o.ref: o for o in built["orders"]}
    assert built["credit_notes"]
    for cn in built["credit_notes"]:
        assert type(cn.amount_minor) is int
        assert cn.source_invoice.startswith("C")
        assert orders[cn.order_ref].date_order < cn.date
        assert cn.currency == orders[cn.order_ref].currency


def test_shipments_only_for_shipped_orders(built: dict[str, list[Any]]) -> None:
    status = {o.ref: o.status for o in built["orders"]}
    for s in built["shipments"]:
        assert status[s.order_ref] in {"SHIPPED", "ARRIVED", "DELIVERED"}
    shipped = {s.order_ref for s in built["shipments"]}
    assert shipped  # at least some orders are old enough to ship


def test_order_status_follows_age(built: dict[str, list[Any]]) -> None:
    ranked = sorted(
        (o for o in built["orders"] if o.status in ORDER_RANK), key=lambda o: o.date_order
    )
    ranks = [ORDER_RANK[o.status] for o in ranked]
    assert ranks == sorted(ranks, reverse=True)  # older -> further along
    assert ranks[0] == ORDER_RANK["DELIVERED"]


def _equipment_by_shipment(built: dict[str, list[Any]]) -> dict[str, list[Any]]:
    out: dict[str, list[Any]] = {}
    for eq in built["equipment"]:
        out.setdefault(eq.shipment_ref, []).append(eq)
    return out


def test_modes_all_exercised(built: dict[str, list[Any]]) -> None:
    modes = {s.mode for s in built["shipments"]}
    assert {"SEA_FCL", "SEA_LCL"} <= modes
    assert modes & {"AIR", "EXPRESS"}


def test_container_numbers_valid(built: dict[str, list[Any]]) -> None:
    assert built["equipment"]
    for eq in built["equipment"]:
        assert is_valid_iso6346(eq.container_number), eq.container_number
        assert eq.iso_equipment_code in {"22G1", "42G1", "45G1"}


def test_only_sea_shipments_have_equipment(built: dict[str, list[Any]]) -> None:
    equipment = _equipment_by_shipment(built)
    for s in built["shipments"]:
        if s.mode in {"SEA_FCL", "SEA_LCL"}:
            assert equipment.get(s.ref), s.ref
        else:
            assert s.ref not in equipment, s.ref
    assert len({e.container_number for e in built["equipment"]}) == len(built["equipment"])


def test_sea_event_sequence_follows_dcsa_order(built: dict[str, list[Any]]) -> None:
    equipment = _equipment_by_shipment(built)
    pln: dict[str, list[Any]] = {}
    for ev in built["events"]:
        if ev.classifier == "PLN":
            pln.setdefault(ev.shipment_ref, []).append(ev)
    checked = 0
    for ship in built["shipments"]:
        if ship.mode not in {"SEA_FCL", "SEA_LCL"}:
            continue
        evs = pln[ship.ref]
        transport = sorted(
            (e for e in evs if e.event_type == "TRANSPORT"), key=lambda e: e.event_datetime
        )
        # transport DEPA/ARRI exactly once per shipment, whatever the container count
        assert [e.code for e in transport] == ["DEPA", "ARRI"], ship.ref
        assert all(e.equipment_ref is None for e in transport)
        assert transport[0].event_datetime < transport[1].event_datetime
        for eq in equipment[ship.ref]:
            own = [e for e in evs if e.equipment_ref == eq.ref]
            assert all(e.event_type == "EQUIPMENT" for e in own)
            merged = sorted([*own, *transport], key=lambda e: e.event_datetime)
            times = [e.event_datetime for e in merged]
            assert times == sorted(set(times)), eq.ref  # strictly increasing
            assert [e.code for e in merged] == [c for c, _ in DCSA_SEQUENCE], eq.ref
            # indicators pinned only where the spec states them (LOAD/DISC may carry LADEN)
            for e, (_, indicator) in zip(merged, DCSA_SEQUENCE, strict=True):
                if indicator is not None:
                    assert e.empty_indicator == indicator, (eq.ref, e.code)
            checked += 1
        # every equipment event belongs to one of this shipment's containers
        refs = {eq.ref for eq in equipment[ship.ref]}
        assert {e.equipment_ref for e in evs if e.event_type == "EQUIPMENT"} == refs
    assert checked > 0


def test_air_express_have_only_transport_events(built: dict[str, list[Any]]) -> None:
    pln: dict[str, list[Any]] = {}
    for ev in built["events"]:
        if ev.classifier == "PLN":
            pln.setdefault(ev.shipment_ref, []).append(ev)
    checked = 0
    for ship in built["shipments"]:
        if ship.mode not in {"AIR", "EXPRESS"}:
            continue
        evs = sorted(pln[ship.ref], key=lambda e: e.event_datetime)
        assert [(e.event_type, e.code) for e in evs] == [
            ("TRANSPORT", "DEPA"),
            ("TRANSPORT", "ARRI"),
        ], ship.ref
        assert evs[0].event_datetime < evs[1].event_datetime
        assert all(e.equipment_ref is None for e in evs)
        checked += 1
    assert checked > 0
    assert set(pln) == {s.ref for s in built["shipments"]}


def test_events_are_planned_or_estimated_utc(built: dict[str, list[Any]]) -> None:
    assert all(e.classifier in {"PLN", "EST"} for e in built["events"])  # ACT is M1.7
    assert all(e.event_datetime.utcoffset() == timedelta(0) for e in built["events"])


def test_delayed_shipments_have_later_est_arrival(built: dict[str, list[Any]]) -> None:
    pln_arri = {
        e.shipment_ref: e.event_datetime
        for e in built["events"]
        if e.classifier == "PLN" and e.code == "ARRI"
    }
    est: dict[str, list[Any]] = {}
    for e in built["events"]:
        if e.classifier == "EST":
            est.setdefault(e.shipment_ref, []).append(e)
    delayed = {s.ref for s in built["shipments"] if s.delayed}
    assert delayed  # delay_rate=0.5 in the test config
    assert set(est) == delayed
    for ref in delayed:
        assert [e.code for e in est[ref]] == ["ARRI"]
        assert est[ref][0].event_datetime > pln_arri[ref]


def test_timestamps_are_utc_and_not_in_future(built: dict[str, list[Any]]) -> None:
    for o in built["orders"]:
        assert o.date_order.utcoffset() == timedelta(0)
        assert o.date_order <= NOW
    for inv in built["invoices"]:
        assert inv.date.utcoffset() == timedelta(0)
    for cn in built["credit_notes"]:
        assert cn.date <= NOW


def test_payments_and_documents(built: dict[str, list[Any]]) -> None:
    assert all(p.anomaly in {None, "late", "overpaid", "partial"} for p in built["payments"])
    assert built["invoices"]
    assert {i.kind for i in built["invoices"]} <= {"deposit", "balance", "commercial"}
    assert all(d.number for d in built["documents"])


def test_caps_are_respected(raw_rows: list[Any], hs_map: dict[str, str]) -> None:
    cfg = TransformConfig(n_products=3, n_buyers=4, max_orders=5)
    out = transform(raw_rows, cfg, hs_map)
    assert len(out["products"]) <= 3
    assert len(out["buyers"]) <= 4
    assert len(out["orders"]) <= 5


def test_orders_group_invoices_per_customer_window(
    built: dict[str, list[Any]], raw_rows: list[Any]
) -> None:
    # fixture invoices of one customer are >= 120 days apart: at most one order per invoice
    invoices = {
        (r.customer_id, r.invoice) for r in raw_rows if r.customer_id and r.invoice[0] != "C"
    }
    assert 0 < len(built["orders"]) <= len(invoices)


def test_transform_is_deterministic(
    raw_rows: list[Any], cfg: Any, hs_map: dict[str, str], built: dict[str, list[Any]]
) -> None:
    again = transform(list(raw_rows), cfg, hs_map)
    assert _dump(again) == _dump(built)


def test_transform_seed_changes_output(raw_rows: list[Any], hs_map: dict[str, str]) -> None:
    a = transform(raw_rows, TransformConfig(n_buyers=10, seed=1), hs_map)
    b = transform(raw_rows, TransformConfig(n_buyers=10, seed=2), hs_map)
    assert _dump(a) != _dump(b)


# --------------------------------------------------------------------------- write_build


def _files(d: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(d.iterdir())}


def _stem(key: str) -> str:
    return key.removesuffix(".jsonl")


def test_write_build_is_byte_deterministic(
    tmp_path: Path, raw_rows: list[Any], cfg: Any, hs_map: dict[str, str]
) -> None:
    d1, d2 = tmp_path / "a", tmp_path / "b"
    m1 = write_build(transform(raw_rows, cfg, hs_map), d1)
    m2 = write_build(transform(list(raw_rows), cfg, hs_map), d2)
    assert m1 == m2
    f1, f2 = _files(d1), _files(d2)
    assert f1 == f2
    assert set(f1) == {f"{s}.jsonl" for s in SEED_FILES} | {"manifest.json"}


def test_write_build_format_and_sorting(tmp_path: Path, built: dict[str, list[Any]]) -> None:
    write_build(built, tmp_path)
    for stem, model in SEED_FILES.items():
        raw = (tmp_path / f"{stem}.jsonl").read_bytes()
        assert b"\r" not in raw
        if built[stem]:
            assert raw.endswith(b"\n")
            lines = raw.decode("utf-8").split("\n")[:-1]
        else:
            assert raw == b""
            lines = []
        assert len(lines) == len(built[stem])
        refs = []
        for line in lines:
            obj = json.loads(line)
            assert line == json.dumps(obj, sort_keys=True, ensure_ascii=False)
            model.model_validate(obj)  # round-trips through the contract models
            refs.append(obj["ref"])
        assert refs == sorted(refs)


def test_write_build_manifest(tmp_path: Path, built: dict[str, list[Any]], cfg: Any) -> None:
    manifest = write_build(built, tmp_path)
    on_disk = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert on_disk["seed"] == cfg.seed == manifest["seed"]
    assert "config" in on_disk
    counts = {_stem(k): v for k, v in on_disk["counts"].items()}
    shas = {_stem(k): v for k, v in on_disk["sha256"].items()}
    assert set(counts) == set(shas) == set(SEED_FILES)
    for stem in SEED_FILES:
        data = (tmp_path / f"{stem}.jsonl").read_bytes()
        assert counts[stem] == data.count(b"\n") == len(built[stem])
        assert shas[stem] == hashlib.sha256(data).hexdigest()
