"""erp_gateway.tracking: ETA/ETD rules, FakeLogisticsGateway, get_shipment_tracking (M1.5)."""

from __future__ import annotations

import random
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from common.errors import NotFound
from erp_gateway.tracking import (
    FakeLogisticsGateway,
    ShipmentTracking,
    compute_eta,
    compute_etd,
    get_shipment_tracking,
)
from fakes.erp_builders import BL, POD, POL, maybe_await, milestone, utc

BASE = utc(2026, 11, 1)


def arri(cls: str, on: date, created_days: int, loc: str = POD) -> Any:
    at = utc(on.year, on.month, on.day, 12)
    return milestone(
        "TRANSPORT", cls, "ARRI", loc, at, created_at=BASE + timedelta(days=created_days)
    )


def depa(cls: str, on: date, created_days: int, loc: str = POL) -> Any:
    at = utc(on.year, on.month, on.day, 12)
    return milestone(
        "TRANSPORT", cls, "DEPA", loc, at, created_at=BASE + timedelta(days=created_days)
    )


D1, D2, D3 = date(2026, 12, 18), date(2026, 12, 21), date(2026, 12, 25)


def test_eta_none_without_arrival_events() -> None:
    assert compute_eta([], POD) is None
    assert compute_eta([depa("ACT", D1, 0)], POD) is None


def test_eta_uses_latest_created_estimate_over_plan() -> None:
    assert compute_eta([arri("PLN", D1, 1), arri("EST", D2, 2)], POD) == D2


def test_eta_estimate_wins_over_plan_even_if_plan_created_later() -> None:
    assert compute_eta([arri("EST", D2, 1), arri("PLN", D1, 5)], POD) == D2


def test_eta_latest_created_estimate_wins_not_latest_date() -> None:
    assert compute_eta([arri("EST", D3, 1), arri("EST", D2, 2)], POD) == D2


def test_eta_falls_back_to_latest_created_plan() -> None:
    assert compute_eta([arri("PLN", D3, 1), arri("PLN", D1, 2)], POD) == D1


def test_eta_actual_wins_over_everything() -> None:
    events = [arri("EST", D3, 9), arri("PLN", D2, 8), arri("ACT", D1, 1)]
    assert compute_eta(events, POD) == D1


def test_eta_ignores_other_locations_and_codes() -> None:
    events = [arri("EST", D2, 1, loc="SGSIN"), depa("EST", D3, 2, loc=POD)]
    assert compute_eta(events, POD) is None


def test_etd_follows_the_same_rule() -> None:
    assert compute_etd([depa("PLN", D1, 1), depa("EST", D2, 2)], POL) == D2
    assert compute_etd([depa("EST", D2, 2), depa("ACT", D1, 3)], POL) == D1
    assert compute_etd([arri("EST", D2, 1)], POL) is None


@given(st.randoms(use_true_random=False))
def test_eta_is_independent_of_event_order(rnd: random.Random) -> None:
    events = [arri("PLN", D1, 1), arri("EST", D3, 2), arri("EST", D2, 3), arri("PLN", D3, 4)]
    shuffled = list(events)
    rnd.shuffle(shuffled)
    assert compute_eta(shuffled, POD) == compute_eta(events, POD) == D2


# --- fake logistics ----------------------------------------------------------------------
async def test_fake_logistics_loads_seed(erp_seed_dir: Path) -> None:
    logistics = FakeLogisticsGateway.from_seed_dir(erp_seed_dir)
    info = await logistics.get_shipment(BL)
    assert (info.bl_no, info.pol, info.pod, info.carrier) == (BL, POL, POD, "Maersk")
    assert info.container_nos == ["MSKU1234567"]
    events = await logistics.list_events(BL)
    depa_ev = next(e for e in events if e.code == "DEPA")
    assert depa_ev.classifier == "ACT"
    assert depa_ev.created_at == depa_ev.event_datetime


async def test_fake_logistics_unknown_shipment_is_not_found(logistics: Any) -> None:
    with pytest.raises(NotFound):
        await logistics.get_shipment("NOPE")


async def test_fake_logistics_add_event(logistics: Any) -> None:
    before = len(await logistics.list_events(BL))
    await maybe_await(logistics.add_event(BL, arri("PLN", D1, 1)))
    assert len(await logistics.list_events(BL)) == before + 1


# --- get_shipment_tracking ---------------------------------------------------------------
async def test_tracking_for_shipped_order(erp: Any, logistics: Any) -> None:
    t = await get_shipment_tracking(erp, logistics, "B-10421", "SO-2026-01842")
    assert isinstance(t, ShipmentTracking)
    assert (t.so_no, t.bl_no, t.pol, t.pod) == ("SO-2026-01842", BL, POL, POD)
    assert t.status == "SHIPPED"
    assert t.mode == "SEA_FCL"
    assert t.carrier == "Maersk"
    assert t.container_nos == ["MSKU1234567"]
    assert t.etd == date(2026, 11, 20)
    assert t.eta is None
    assert {e.event_code for e in t.events} >= {"DEPA"}


async def test_tracking_eta_from_latest_estimate_and_sorted_events(
    erp: Any, logistics: Any
) -> None:
    await maybe_await(logistics.add_event(BL, arri("EST", D2, 3)))
    await maybe_await(logistics.add_event(BL, arri("PLN", D1, 1)))
    t = await get_shipment_tracking(erp, logistics, "B-10421", "SO-2026-01842")
    assert t.eta == D2
    keys = [(e.at, e.created_at) for e in t.events]
    assert keys == sorted(keys)
    codes = {(e.event_code, e.classifier) for e in t.events}
    assert {("DEPA", "ACT"), ("ARRI", "PLN"), ("ARRI", "EST")} <= codes


async def test_tracking_is_scoped_to_the_buyer(erp: Any, logistics: Any) -> None:
    with pytest.raises(NotFound):
        await get_shipment_tracking(erp, logistics, "B-20001", "SO-2026-01842")


async def test_tracking_for_order_without_shipment_is_not_found(erp: Any, logistics: Any) -> None:
    with pytest.raises(NotFound):
        await get_shipment_tracking(erp, logistics, "B-30001", "SO-2026-03001")
