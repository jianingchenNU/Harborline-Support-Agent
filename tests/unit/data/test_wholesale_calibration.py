"""Wholesale calibration (Ningbo exporter): carton-rounded multiplied quantities, per-order
payment terms and shipment mode by order USD value, and the resulting distributions."""

from __future__ import annotations

import random
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from transform_online_retail import (
    PAYMENT_TERMS,
    RawRow,
    TransformConfig,
    carton_qty_for,
    payment_terms_for,
    round_to_carton,
    shipment_mode_for,
    usd_minor_from_gbp,
)
from transform_online_retail import transform as _transform

CFG = TransformConfig()


def transform(rows: list[RawRow], cfg: TransformConfig, hs: dict[str, str]) -> dict[str, list[Any]]:
    return _transform(rows, cfg, hs)  # pyright: ignore[reportReturnType]


TT100 = "100% T/T before shipment"
TT3070 = "30/70 T/T"
LC = "L/C at sight"
SEA = {"SEA_FCL", "SEA_LCL"}
HS = {"mug": "6912"}

# --------------------------------------------------------------------------- config defaults


def test_config_defaults() -> None:
    assert CFG.wholesale_multiplier == 12
    assert CFG.tt_full_max_usd_minor == 500_000
    assert CFG.lc_min_usd_minor == 3_000_000
    assert CFG.lc_buyer_rate == 0.30
    assert CFG.sea_fcl_min_usd_minor == 1_500_000
    assert CFG.sea_lcl_min_usd_minor == 300_000
    assert CFG.air_min_usd_minor == 100_000


# --------------------------------------------------------------------------- pure functions


@pytest.mark.parametrize(
    ("value", "capable", "expected"),
    [
        (0, True, TT100),
        (499_999, True, TT100),
        (500_000, True, TT3070),
        (500_001, True, TT3070),
        (2_999_999, True, TT3070),
        (3_000_000, True, LC),
        (3_000_001, True, LC),
        (499_999, False, TT100),
        (500_000, False, TT3070),
        (2_999_999, False, TT3070),
        (3_000_000, False, TT3070),
        (3_000_001, False, TT3070),
        (50_000_000, False, TT3070),
    ],
)
def test_payment_terms_for_boundaries(value: int, capable: bool, expected: str) -> None:
    assert payment_terms_for(value, capable, CFG) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, "EXPRESS"),
        (99_999, "EXPRESS"),
        (100_000, "AIR"),
        (100_001, "AIR"),
        (299_999, "AIR"),
        (300_000, "SEA_LCL"),
        (300_001, "SEA_LCL"),
        (1_499_999, "SEA_LCL"),
        (1_500_000, "SEA_FCL"),
        (1_500_001, "SEA_FCL"),
        (99_000_000, "SEA_FCL"),
    ],
)
def test_shipment_mode_for_boundaries(value: int, expected: str) -> None:
    assert shipment_mode_for(value, CFG) == expected


def test_boundaries_follow_custom_config() -> None:
    cfg = TransformConfig(
        tt_full_max_usd_minor=1000, lc_min_usd_minor=5000, sea_fcl_min_usd_minor=9000,
        sea_lcl_min_usd_minor=4000, air_min_usd_minor=2000,
    )  # fmt: skip
    assert payment_terms_for(999, True, cfg) == TT100
    assert payment_terms_for(1000, True, cfg) == TT3070
    assert payment_terms_for(5000, True, cfg) == LC
    assert shipment_mode_for(1999, cfg) == "EXPRESS"
    assert shipment_mode_for(2000, cfg) == "AIR"
    assert shipment_mode_for(4000, cfg) == "SEA_LCL"
    assert shipment_mode_for(9000, cfg) == "SEA_FCL"


@given(v=st.integers(0, 10**9), capable=st.booleans())
@settings(deadline=None)
def test_payment_terms_total_and_lc_only_if_capable(v: int, capable: bool) -> None:
    terms = payment_terms_for(v, capable, CFG)
    assert terms in PAYMENT_TERMS
    assert (terms == LC) <= capable
    assert (terms == LC) == (capable and v >= CFG.lc_min_usd_minor)
    assert (terms == TT100) == (v < CFG.tt_full_max_usd_minor)


@given(a=st.integers(0, 10**9), b=st.integers(0, 10**9))
@settings(deadline=None)
def test_shipment_mode_monotone(a: int, b: int) -> None:
    rank = {"EXPRESS": 0, "AIR": 1, "SEA_LCL": 2, "SEA_FCL": 3}
    lo, hi = sorted((a, b))
    assert rank[shipment_mode_for(lo, CFG)] <= rank[shipment_mode_for(hi, CFG)]


# --------------------------------------------------------------------------- quantities


def _one_invoice(lines: list[tuple[str, str, int, str]]) -> list[RawRow]:
    when = datetime(2011, 11, 1, 10, 0)  # noqa: DTZ001
    return [
        RawRow("700000", code, f"{code} MUG", qty, when, Decimal(price), "15000", "Germany")
        for code, price, qty, _ in lines
    ]


def test_order_line_qty_is_multiplied_then_rounded_to_carton() -> None:
    raw = [("A1001", "1.25", 5, ""), ("A1002", "6.50", 7, ""), ("A1003", "0.42", 1, ""),
           ("A1004", "12.50", 2, "")]  # fmt: skip
    out = transform(_one_invoice(raw), TransformConfig(), HS)
    products = {p.ref: p for p in out["products"]}
    qty = {products[ln.product_ref].sku: ln.qty for ln in out["order_lines"]}
    for code, price, q, _ in raw:
        carton = carton_qty_for(usd_minor_from_gbp(Decimal(price), TransformConfig()))
        assert qty[code] == round_to_carton(q * 12, carton), code
        assert qty[code] % carton == 0
        assert qty[code] > 0


def test_multiplier_is_configurable() -> None:
    raw = [("A1001", "1.25", 5, "")]
    out = transform(_one_invoice(raw), TransformConfig(wholesale_multiplier=3), HS)
    carton = carton_qty_for(usd_minor_from_gbp(Decimal("1.25"), TransformConfig()))
    assert [ln.qty for ln in out["order_lines"]] == [round_to_carton(15, carton)]


def test_moq_is_multiplied_median_rounded_to_carton(
    raw_rows: list[Any], built: dict[str, list[Any]]
) -> None:
    qtys: dict[str, list[int]] = defaultdict(list)
    for r in raw_rows:
        if not r.invoice.startswith("C") and r.customer_id and r.quantity > 0 and r.price > 0:
            qtys[r.stock_code].append(r.quantity)
    assert built["products"]
    for p in built["products"]:
        med = statistics.median(qtys[p.sku])
        allowed = {
            round_to_carton(int(med) * 12, p.carton_qty),
            round_to_carton(int(med * 12), p.carton_qty),
        }
        assert p.moq in allowed, (p.sku, p.moq, allowed)
        assert p.moq % p.carton_qty == 0


def test_all_line_quantities_are_positive_carton_multiples(built: dict[str, list[Any]]) -> None:
    products = {p.ref: p for p in built["products"]}
    assert built["order_lines"]
    for ln in built["order_lines"]:
        assert ln.qty > 0
        assert ln.qty % products[ln.product_ref].carton_qty == 0, ln.ref


def test_credit_notes_scale_and_never_exceed_the_order(
    raw_rows: list[Any], hs_map: dict[str, str], cfg: Any
) -> None:
    from dataclasses import replace

    one = transform(raw_rows, replace(cfg, wholesale_multiplier=1), hs_map)
    twelve = transform(raw_rows, cfg, hs_map)
    orders = {o.ref: o for o in twelve["orders"]}
    assert twelve["credit_notes"]
    for cn in twelve["credit_notes"]:
        assert 0 < cn.amount_minor <= orders[cn.order_ref].amount_total_minor
    base = {c.ref: c for c in one["credit_notes"]}
    for cn in twelve["credit_notes"]:
        if cn.ref in base:
            assert cn.amount_minor >= base[cn.ref].amount_minor, cn.ref


# --------------------------------------------------------------------------- distributions


def synthetic_rows(n_orders: int = 300, seed: int = 7) -> list[RawRow]:
    """Deterministic UK-web-shop-sized baskets: one invoice per customer, 4-22 lines."""
    rng = random.Random(seed)  # noqa: S311
    prices = [Decimal(p) for p in ("0.42", "0.65", "0.85", "1.25", "1.65", "2.10", "2.95",
                                   "3.75", "4.95", "6.50", "7.95", "12.50")]  # fmt: skip
    catalog = [(str(20000 + i), f"ITEM {i} MUG", rng.choice(prices)) for i in range(120)]
    qtys = [1, 2, 3, 4, 6, 8, 10, 12, 12, 24, 24, 48]
    countries = ["United Kingdom"] * 6 + ["Germany", "France", "USA", "Australia", "EIRE"]
    base = datetime(2011, 12, 9)  # noqa: DTZ001
    rows: list[RawRow] = []
    for i in range(n_orders):
        when = base - timedelta(days=rng.randint(0, 400), hours=rng.randint(8, 17))
        country = rng.choice(countries)
        for code, desc, price in rng.sample(catalog, rng.randint(4, 22)):
            rows.append(
                RawRow(
                    f"6{i:05d}", code, desc, rng.choice(qtys), when, price, str(13000 + i), country
                )
            )
    return rows


@pytest.fixture(scope="module")
def big() -> dict[str, list[Any]]:
    return transform(synthetic_rows(), TransformConfig(), HS)


def _usd_values(out: dict[str, list[Any]]) -> dict[str, int]:
    price = {p.ref: p.list_price_usd_minor for p in out["products"]}
    value: dict[str, int] = defaultdict(int)
    for ln in out["order_lines"]:
        value[ln.order_ref] += ln.qty * price[ln.product_ref]
    return dict(value)


def test_synthetic_scale_and_median_order_value(big: dict[str, list[Any]]) -> None:
    values = _usd_values(big)
    assert 250 <= len(values) <= 300
    assert 8_000_00 <= statistics.median(values.values()) <= 20_000_00


def test_terms_are_decided_per_order_from_value_and_buyer(
    big: dict[str, list[Any]],
) -> None:
    buyers = {b.ref: b for b in big["buyers"]}
    values = _usd_values(big)
    seen: Counter[str] = Counter()
    for o in big["orders"]:
        capable = buyers[o.buyer_ref].lc_capable
        assert o.payment_terms == payment_terms_for(values[o.ref], capable, CFG), o.ref
        seen[o.payment_terms] += 1
    assert set(seen) == {TT100, TT3070, LC}  # the sample exercises all three


def test_only_lc_capable_buyers_have_lc_orders(big: dict[str, list[Any]]) -> None:
    buyers = {b.ref: b for b in big["buyers"]}
    lc_orders = [o for o in big["orders"] if o.payment_terms == LC]
    assert lc_orders
    for o in lc_orders:
        assert buyers[o.buyer_ref].lc_capable is True, o.ref
    assert {b.payment_terms for b in buyers.values()} <= set(PAYMENT_TERMS)


def test_no_buyer_default_terms_is_lc(
    big: dict[str, list[Any]], built: dict[str, list[Any]]
) -> None:
    """The buyer's default terms are a real T/T default; L/C capability is a separate flag."""
    for out in (big, built):
        assert out["buyers"]
        assert {b.payment_terms for b in out["buyers"]} <= {TT3070, TT100}
    assert {b.payment_terms for b in big["buyers"]} == {TT3070, TT100}


def test_lc_capable_is_a_bool_and_share_is_near_configured_rate(
    big: dict[str, list[Any]],
) -> None:
    assert all(type(b.lc_capable) is bool for b in big["buyers"])
    share = sum(b.lc_capable for b in big["buyers"]) / len(big["buyers"])
    assert 0.20 <= share <= 0.40


def test_lc_capability_is_independent_of_default_terms(big: dict[str, list[Any]]) -> None:
    capable = {b.payment_terms for b in big["buyers"] if b.lc_capable}
    assert capable == {TT3070, TT100}  # capable buyers have T/T defaults of both kinds


def test_lc_capability_follows_the_configured_rate() -> None:
    none = transform(synthetic_rows(60), TransformConfig(lc_buyer_rate=0.0), HS)
    allc = transform(synthetic_rows(60), TransformConfig(lc_buyer_rate=1.0), HS)
    assert not any(b.lc_capable for b in none["buyers"])
    assert not any(o.payment_terms == LC for o in none["orders"])
    assert all(b.lc_capable for b in allc["buyers"])
    assert any(o.payment_terms == LC for o in allc["orders"])


def test_lc_orders_start_in_production_not_pending_deposit(big: dict[str, list[Any]]) -> None:
    lc = [o for o in big["orders"] if o.payment_terms == LC]
    assert lc
    assert all(o.status != "PENDING_DEPOSIT" for o in lc)


def test_shipment_mode_follows_value_and_sea_dominates_by_value(
    big: dict[str, list[Any]],
) -> None:
    values = _usd_values(big)
    ship = {s.order_ref: s for s in big["shipments"]}
    assert len(ship) > 100
    sea_value = sum(v for r, v in values.items() if r in ship and ship[r].mode in SEA)
    total = sum(v for r, v in values.items() if r in ship)
    assert sea_value / total >= 0.80
    for ref, s in ship.items():
        assert s.mode == shipment_mode_for(values[ref], CFG), ref
        if values[ref] >= CFG.sea_fcl_min_usd_minor:
            assert s.mode == "SEA_FCL"
    equipment_ships = {e.shipment_ref for e in big["equipment"]}
    assert equipment_ships == {s.ref for s in ship.values() if s.mode in SEA}


def test_fixture_terms_and_modes_follow_the_pure_functions(
    built: dict[str, list[Any]],
) -> None:
    buyers = {b.ref: b for b in built["buyers"]}
    values = _usd_values(built)
    for o in built["orders"]:
        capable = buyers[o.buyer_ref].lc_capable
        assert o.payment_terms == payment_terms_for(values[o.ref], capable, CFG)
    for s in built["shipments"]:
        assert s.mode == shipment_mode_for(values[s.order_ref], CFG)


def test_synthetic_transform_is_deterministic() -> None:
    a = transform(synthetic_rows(60), TransformConfig(), HS)
    b = transform(synthetic_rows(60), TransformConfig(), HS)
    assert {k: [r.model_dump() for r in v] for k, v in a.items()} == {
        k: [r.model_dump() for r in v] for k, v in b.items()
    }
