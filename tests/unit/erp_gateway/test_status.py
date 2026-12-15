"""erp_gateway.status.derive_order_status: rules, totality and invariants (M1.5)."""

from __future__ import annotations

import random
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import get_args

import pytest
from hypothesis import given
from hypothesis import strategies as st

from erp_gateway.status import ErpOrderState, Milestone, OrderStatus, derive_order_status
from fakes.erp_builders import POD, POL, milestone, state, utc

AT = utc(2026, 11, 25, 10)
DEPA = milestone("TRANSPORT", "ACT", "DEPA", POL, AT)
ARRI = milestone("TRANSPORT", "ACT", "ARRI", POD, AT)
GTOT = milestone("EQUIPMENT", "ACT", "GTOT", POD, AT, empty="LADEN")


def derive(s: ErpOrderState, events: Sequence[Milestone] = ()) -> str:
    return derive_order_status(s, events, pol=POL, pod=POD)


@pytest.mark.parametrize(
    ("s", "events", "expected"),
    [
        (state(deposit_paid=False, picking="confirmed"), [], "PENDING_DEPOSIT"),
        (state(deposit_paid=True, picking="waiting"), [], "IN_PRODUCTION"),
        (state(picking="assigned"), [], "READY_TO_SHIP"),
        (state(picking="done"), [DEPA], "SHIPPED"),
        (state(picking="done"), [ARRI], "ARRIVED"),
        (state(picking="done"), [GTOT], "DELIVERED"),
        (state(state="cancel", picking=None), [], "CANCELLED"),
    ],
)
def test_feature_rows(s: ErpOrderState, events: list[Milestone], expected: str) -> None:
    assert derive(s, events) == expected


def test_no_picking_and_deposit_paid_is_in_production() -> None:
    assert derive(state(picking=None, deposit_paid=True)) == "IN_PRODUCTION"


def test_no_deposit_required_under_lc_is_in_production() -> None:
    assert derive(state(deposit_required=False, deposit_paid=False, picking="confirmed")) == (
        "IN_PRODUCTION"
    )


def test_ready_to_ship_beats_pending_deposit() -> None:
    assert derive(state(deposit_paid=False, picking="assigned")) == "READY_TO_SHIP"


def test_delivered_needs_picking_done() -> None:
    assert derive(state(picking="assigned"), [GTOT]) == "READY_TO_SHIP"


def test_empty_container_gate_out_is_not_delivery() -> None:
    empty = milestone("EQUIPMENT", "ACT", "GTOT", POD, AT, empty="EMPTY")
    assert derive(state(picking="done"), [empty]) == "READY_TO_SHIP"


def test_estimated_and_planned_events_never_change_status() -> None:
    est = milestone("TRANSPORT", "EST", "ARRI", POD, AT)
    pln = milestone("TRANSPORT", "PLN", "DEPA", POL, AT)
    assert derive(state(picking="done"), [est, pln]) == "READY_TO_SHIP"


def test_events_at_other_locations_are_ignored() -> None:
    elsewhere = milestone("TRANSPORT", "ACT", "DEPA", "SGSIN", AT)
    assert derive(state(picking="assigned"), [elsewhere]) == "READY_TO_SHIP"


def test_physical_progress_beats_earlier_milestones() -> None:
    assert derive(state(picking="done"), [DEPA, ARRI]) == "ARRIVED"
    assert derive(state(picking="done"), [DEPA, ARRI, GTOT]) == "DELIVERED"


@pytest.mark.parametrize("picking", [None, "confirmed", "assigned"])
def test_credit_hold_stops_pre_shipment_progress(picking: str | None) -> None:
    assert derive(state(credit_hold=True, picking=picking)) == "ON_HOLD"


def test_physical_milestones_win_over_credit_hold() -> None:
    assert derive(state(credit_hold=True, picking="done"), [DEPA]) == "SHIPPED"


def test_cancelled_beats_credit_hold_and_events() -> None:
    assert derive(state(state="cancel", credit_hold=True), [DEPA, ARRI, GTOT]) == "CANCELLED"


# --- properties --------------------------------------------------------------------------
_STATUSES = set(get_args(OrderStatus))

milestones = st.builds(
    milestone,
    event_type=st.sampled_from(["SHIPMENT", "TRANSPORT", "EQUIPMENT"]),
    classifier=st.sampled_from(["PLN", "EST", "ACT"]),
    code=st.sampled_from(["DEPA", "ARRI", "GTOT", "LOAD", "DISC"]),
    location=st.sampled_from([POL, POD, "SGSIN"]),
    at=st.datetimes(
        min_value=datetime(2025, 1, 1),  # noqa: DTZ001 (hypothesis bounds must be naive)
        max_value=datetime(2027, 12, 31),  # noqa: DTZ001
        timezones=st.just(UTC),
    ),
    empty=st.sampled_from([None, "EMPTY", "LADEN"]),
)
order_states = st.builds(
    state,
    state=st.sampled_from(["sale", "cancel"]),
    deposit_required=st.booleans(),
    deposit_paid=st.booleans(),
    picking=st.sampled_from([None, "draft", "waiting", "confirmed", "assigned", "done", "cancel"]),
    credit_hold=st.booleans(),
)


@given(order_states, st.lists(milestones, max_size=8))
def test_total_and_returns_a_known_status(s: ErpOrderState, events: list[Milestone]) -> None:
    assert derive(s, events) in _STATUSES


@given(order_states, st.lists(milestones, max_size=8), st.randoms(use_true_random=False))
def test_event_order_is_irrelevant(
    s: ErpOrderState, events: list[Milestone], rnd: random.Random
) -> None:
    shuffled = list(events)
    rnd.shuffle(shuffled)
    assert derive(s, shuffled) == derive(s, events)


@given(order_states, st.lists(milestones, max_size=8), st.lists(milestones, max_size=5))
def test_adding_planned_or_estimated_events_changes_nothing(
    s: ErpOrderState, events: list[Milestone], extra: list[Milestone]
) -> None:
    non_actual = [e.model_copy(update={"classifier": "EST"}) for e in extra]
    assert derive(s, [*events, *non_actual]) == derive(s, events)


@given(order_states, st.lists(milestones, max_size=8))
def test_cancelled_dominates(s: ErpOrderState, events: list[Milestone]) -> None:
    cancelled = s.model_copy(update={"state": "cancel"})
    assert derive(cancelled, events) == "CANCELLED"
