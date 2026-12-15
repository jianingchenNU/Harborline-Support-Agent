"""logistics_mock.simulate.advance: PLN/EST -> ACT as the clock moves (erp-integration.md §7).

Assumed signature: advance(events, *, now, to) -> list[SimEvent] (the NEW ACT events only;
pure; ValueError when to < now)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from logistics_mock.models import SimEvent
from logistics_mock.simulate import advance

from erp_gateway.tracking import compute_eta
from fakes.logistics_builders import (
    PLAN,
    PLAN_CODES,
    POD,
    T0,
    plan_events,
    sim_event,
    to_milestone,
)

HOURS = [24, 48, 12, 6, 24, 24 * 14, 12, 24]


def acts(events: list[SimEvent]) -> list[SimEvent]:
    return sorted((e for e in events if e.classifier == "ACT"), key=lambda e: e.event_datetime)


def key(e: SimEvent) -> tuple[object, ...]:
    return (
        e.shipment_ref,
        e.equipment_ref or "",
        e.event_type,
        e.classifier,
        e.code,
        e.location,
        e.event_datetime,
        e.event_created_datetime,
    )


def test_nothing_due_creates_nothing() -> None:
    events = plan_events(HOURS)
    assert advance(events, now=T0, to=T0) == []


def test_due_milestones_become_act_at_their_time() -> None:
    events = plan_events(HOURS)
    first = events[0]
    new = advance(events, now=T0, to=first.event_datetime)
    assert len(new) == 1
    act = new[0]
    assert act.classifier == "ACT"
    assert (act.code, act.location, act.event_type) == (
        first.code,
        first.location,
        first.event_type,
    )
    assert act.event_datetime == first.event_datetime
    assert act.event_created_datetime == first.event_datetime
    assert act.empty_indicator == first.empty_indicator
    assert act.equipment_ref == first.equipment_ref
    assert act.shipment_ref == first.shipment_ref
    assert act.ref != first.ref


def test_boundary_is_inclusive_and_later_milestones_wait() -> None:
    events = plan_events(HOURS)
    to = events[2].event_datetime
    new = advance(events, now=T0, to=to)
    assert [e.code for e in new] == ["GTOT", "STUF", "GTIN"]


def test_refs_of_new_events_are_unique_and_do_not_collide() -> None:
    events = plan_events(HOURS)
    new = advance(events, now=T0, to=T0 + timedelta(days=365))
    refs = [e.ref for e in events + new]
    assert len(refs) == len(set(refs))


def test_existing_act_is_not_duplicated() -> None:
    events = plan_events(HOURS)
    done = events[0]
    existing = sim_event(
        "ACT-0",
        done.event_type,
        "ACT",
        done.code,
        done.event_datetime + timedelta(minutes=5),
        location=done.location,
        empty=done.empty_indicator,
        equipment_ref=done.equipment_ref,
    )
    new = advance([*events, existing], now=T0, to=done.event_datetime + timedelta(hours=1))
    assert [e.code for e in new if e.code == "GTOT" and e.location == done.location] == []


def test_delay_uses_latest_est_for_arri() -> None:
    events = plan_events(HOURS, delay_hours=72)
    pln = next(e for e in events if e.code == "ARRI" and e.classifier == "PLN")
    est = next(e for e in events if e.code == "ARRI" and e.classifier == "EST")
    # after the PLN time but before the EST time: not arrived yet
    mid = advance(events, now=T0, to=pln.event_datetime + timedelta(hours=1))
    assert not [e for e in mid if e.code == "ARRI"]
    new = advance(events, now=T0, to=est.event_datetime)
    arri = [e for e in new if e.code == "ARRI"]
    assert len(arri) == 1
    assert arri[0].event_datetime == est.event_datetime
    assert arri[0].classifier == "ACT"


def test_clock_cannot_move_backwards() -> None:
    events = plan_events(HOURS)
    with pytest.raises(ValueError):  # noqa: PT011
        advance(events, now=T0 + timedelta(days=1), to=T0)


def test_idempotent_same_time() -> None:
    events = plan_events(HOURS)
    to = events[4].event_datetime
    new = advance(events, now=T0, to=to)
    assert new
    assert advance([*events, *new], now=to, to=to) == []


def test_multiple_shipments_and_equipment_are_independent() -> None:
    a = plan_events(HOURS, shipment_ref="SHP-A", equipment_ref="EQ-A", prefix="A")
    b = plan_events(HOURS, shipment_ref="SHP-B", equipment_ref="EQ-B", prefix="B")
    new = advance([*a, *b], now=T0, to=a[0].event_datetime)
    assert {e.shipment_ref for e in new} == {"SHP-A", "SHP-B"}
    assert len(new) == 2


@st.composite
def scenario(draw: st.DrawFn) -> tuple[list[SimEvent], datetime]:
    deltas = draw(st.lists(st.integers(1, 200), min_size=len(PLAN), max_size=len(PLAN)))
    delay = draw(st.one_of(st.none(), st.integers(1, 300)))
    events = plan_events(deltas, delay_hours=delay)
    to = T0 + timedelta(hours=draw(st.integers(0, 4000)))
    return events, to


@settings(max_examples=75, deadline=None)
@given(scenario())
def test_property_act_events_keep_plan_order(sc: tuple[list[SimEvent], datetime]) -> None:
    events, to = sc
    got = acts(advance(events, now=T0, to=to))
    codes = [(e.event_type, e.code, e.location) for e in got]
    assert codes == PLAN_CODES[: len(codes)]


@settings(max_examples=75, deadline=None)
@given(scenario())
def test_property_no_act_after_the_clock(sc: tuple[list[SimEvent], datetime]) -> None:
    events, to = sc
    new = advance(events, now=T0, to=to)
    assert all(e.classifier == "ACT" for e in new)
    assert all(e.event_datetime <= to for e in new)
    assert all(e.event_created_datetime <= to for e in new)


@settings(max_examples=75, deadline=None)
@given(
    st.lists(st.integers(1, 200), min_size=len(PLAN), max_size=len(PLAN)),
    st.one_of(st.none(), st.integers(1, 300)),
)
def test_property_eta_equals_act_arri_once_arrived(deltas: list[int], delay: int | None) -> None:
    events = plan_events(deltas, delay_hours=delay)
    final = next(
        e for e in events if e.code == "ARRI" and e.classifier == ("EST" if delay else "PLN")
    )
    to = final.event_datetime + timedelta(hours=1)
    new = advance(events, now=T0, to=to)
    act_arri = [e for e in new if e.code == "ARRI" and e.classifier == "ACT"]
    assert len(act_arri) == 1
    assert act_arri[0].event_datetime == final.event_datetime
    eta = compute_eta([to_milestone(e) for e in [*events, *new]], POD)
    assert eta == act_arri[0].event_datetime.date()


@settings(max_examples=75, deadline=None)
@given(
    st.lists(st.integers(1, 200), min_size=len(PLAN), max_size=len(PLAN)),
    st.one_of(st.none(), st.integers(1, 300)),
    st.lists(st.integers(0, 1500), min_size=1, max_size=6),
)
def test_property_steps_equal_one_jump(
    deltas: list[int], delay: int | None, steps: list[int]
) -> None:
    events = plan_events(deltas, delay_hours=delay)
    times = [T0 + timedelta(hours=h) for h in sorted(steps)]
    once = advance(events, now=T0, to=times[-1])

    state = list(events)
    now = T0
    for t in times:
        state += advance(state, now=now, to=t)
        now = t
    stepped = state[len(events) :]
    assert sorted(map(key, stepped)) == sorted(map(key, once))
    assert len({e.ref for e in state}) == len(state)
