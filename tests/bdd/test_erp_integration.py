"""features/12_erp_integration.feature: the four M1.5 scenarios (FakeErpAdapter, no Odoo).

Only these scenarios are bound; the others belong to later tasks (idempotency, concurrency,
Odoo-only) and stay unbound. pytest-bdd has no async step support, so steps drive the async
gateway through the `run` fixture (one event loop per test).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, parsers, scenario, then, when

from common.money import Money
from erp_gateway.money import SEEDED_CURRENCIES, from_odoo, to_odoo
from erp_gateway.status import Milestone
from erp_gateway.tracking import get_shipment_tracking
from fakes.erp_builders import maybe_await, milestone, state, utc

FEATURE = "12_erp_integration.feature"
SO = "SO-2026-01842"


@scenario(FEATURE, "Buyer PO is resolved through the customer reference")
def test_buyer_po_is_resolved() -> None: ...


@scenario(FEATURE, "Order status is derived from ERP state and DCSA events")
def test_order_status_is_derived() -> None: ...


@scenario(FEATURE, "ETA comes from the latest estimated or actual arrival event")
def test_eta_from_latest_event() -> None: ...


@scenario(FEATURE, "Money conversion is exact for every seeded currency")
def test_money_conversion_is_exact() -> None: ...


# --- fixtures -----------------------------------------------------------------------------------
@pytest.fixture
def run() -> Iterator[Callable[[Any], Any]]:
    loop = asyncio.new_event_loop()
    try:
        yield loop.run_until_complete
    finally:
        loop.close()


@pytest.fixture
def erp_seed_dir(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    """Fixture dir; for the status outline the shipment starts with no logistics events, so
    each row controls the one 'latest event' (the seed carries an ACT DEPA otherwise)."""
    ERP_FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "erp"
    if "order_status_is_derived" not in request.node.name:
        return ERP_FIXTURE_DIR
    for f in ERP_FIXTURE_DIR.glob("*.jsonl"):
        (tmp_path / f.name).write_text("" if f.name == "events.jsonl" else f.read_text())
    return tmp_path


@pytest.fixture
def ctx() -> dict[str, Any]:
    return {}


# --- background ---------------------------------------------------------------------------------
@given("the ERP adapter is configured")
def _configured(erp: Any) -> None:
    assert erp is not None


@given(parsers.parse('buyer "{buyer}" ("{company}", currency "{currency}") is seeded'))
def _buyer_seeded(erp: Any, run: Any, buyer: str, company: str, currency: str) -> None:
    b = run(erp.get_buyer(buyer))
    assert (b.company, b.currency) == (company, currency)


@given(
    parsers.parse('order "{so_no}" with customer reference "{po_no}" belongs to buyer "{buyer}"')
)
def _order_belongs(
    erp: Any, run: Any, ctx: dict[str, Any], so_no: str, po_no: str, buyer: str
) -> None:
    order = run(erp.get_order(buyer, so_no))
    assert order.po_no == po_no
    ctx.update(so_no=so_no, buyer=buyer, pol=order.pol, pod=order.pod, bl_no=order.bl_no)


# --- scenario: PO resolution --------------------------------------------------------------------
@when(parsers.parse('commerce-mcp calls "{tool}" with ref "{ref}" for acting buyer "{buyer}"'))
def _call_tool(erp: Any, run: Any, ctx: dict[str, Any], tool: str, ref: str, buyer: str) -> None:
    ctx["result"] = run(getattr(erp, tool)(buyer, ref))


@then(parsers.parse('the result has so_no "{so_no}" and po_no "{po_no}"'))
def _result_ids(ctx: dict[str, Any], so_no: str, po_no: str) -> None:
    assert (ctx["result"].so_no, ctx["result"].po_no) == (so_no, po_no)


@then("the result has a non-empty version token")
def _result_version(ctx: dict[str, Any]) -> None:
    assert isinstance(ctx["result"].version, str)
    assert ctx["result"].version


# --- scenario outline: status derivation --------------------------------------------------------
_ERP_STATES: dict[str, dict[str, Any]] = {
    "confirmed, deposit invoice unpaid": {"deposit_paid": False, "picking": "confirmed"},
    "deposit paid, picking waiting": {"deposit_paid": True, "picking": "waiting"},
    "picking assigned": {"deposit_paid": True, "picking": "assigned"},
    "picking done": {"deposit_paid": True, "picking": "done"},
    "cancelled": {"state": "cancel", "deposit_paid": False, "picking": None},
}
_EVENT = re.compile(
    r"^(?P<cls>PLN|EST|ACT) (?P<type>SHIPMENT|TRANSPORT|EQUIPMENT) (?P<code>[A-Z]+)"
    r"(?: (?P<load>laden|empty))? at (?P<where>POL|POD)$"
)


def _parse_event(text: str, ctx: dict[str, Any]) -> Milestone | None:
    if text == "none":
        return None
    m = _EVENT.match(text)
    assert m, f"unrecognised event text: {text!r}"
    empty = {"laden": "LADEN", "empty": "EMPTY", None: None}[m["load"]]
    location = ctx["pol"] if m["where"] == "POL" else ctx["pod"]
    return milestone(m["type"], m["cls"], m["code"], location, utc(2026, 11, 25, 10), empty=empty)


@given(parsers.parse('the order\'s ERP state is "{erp_state}"'))
def _set_erp_state(erp: Any, run: Any, ctx: dict[str, Any], erp_state: str) -> None:
    run(maybe_await(erp.set_order_state(ctx["so_no"], state(**_ERP_STATES[erp_state]))))


@given(parsers.parse('the latest logistics event is "{event}"'))
def _add_latest_event(logistics: Any, run: Any, ctx: dict[str, Any], event: str) -> None:
    ev = _parse_event(event, ctx)
    if ev is not None:
        run(maybe_await(logistics.add_event(ctx["bl_no"], ev)))


@when("the order status is derived")
def _derive(erp: Any, run: Any, ctx: dict[str, Any]) -> None:
    ctx["order"] = run(erp.get_order(ctx["buyer"], ctx["so_no"]))


@then(parsers.parse('the status is "{status}"'))
def _status_is(ctx: dict[str, Any], status: str) -> None:
    assert ctx["order"].status == status


# --- scenario: ETA ------------------------------------------------------------------------------
@given(parsers.parse('shipment "{bl}" has a PLN ARRI at POD on "{on}"'))
def _plan_arrival(logistics: Any, run: Any, ctx: dict[str, Any], bl: str, on: str) -> None:
    assert ctx["bl_no"] == bl
    d = date.fromisoformat(on)
    ev = milestone(
        "TRANSPORT", "PLN", "ARRI", ctx["pod"], utc(d.year, d.month, d.day, 12), utc(2026, 11, 1)
    )
    run(maybe_await(logistics.add_event(bl, ev)))


@given(parsers.parse('a later EST ARRI at POD on "{on}"'))
def _est_arrival(logistics: Any, run: Any, ctx: dict[str, Any], on: str) -> None:
    d = date.fromisoformat(on)
    ev = milestone(
        "TRANSPORT", "EST", "ARRI", ctx["pod"], utc(d.year, d.month, d.day, 12), utc(2026, 11, 8)
    )
    run(maybe_await(logistics.add_event(ctx["bl_no"], ev)))


@when(parsers.parse('"get_shipment_tracking" is called for "{so_no}"'))
def _call_tracking(erp: Any, logistics: Any, run: Any, ctx: dict[str, Any], so_no: str) -> None:
    ctx["tracking"] = run(get_shipment_tracking(erp, logistics, ctx["buyer"], so_no))


@then(parsers.parse('the eta is "{eta}"'))
def _eta_is(ctx: dict[str, Any], eta: str) -> None:
    assert ctx["tracking"].eta == date.fromisoformat(eta)


@then(
    parsers.parse(
        'the events list contains the DCSA codes "{first}" and "{second}" with classifiers'
    )
)
def _events_have_codes(ctx: dict[str, Any], first: str, second: str) -> None:
    events = ctx["tracking"].events
    for code in (first, second):
        assert any(e.event_code == code and e.classifier in {"PLN", "EST", "ACT"} for e in events)


# --- scenario: money ----------------------------------------------------------------------------
@then(
    "for each seeded currency, converting ERP amounts to minor units "
    "and back returns the same value"
)
def _money_round_trip() -> None:
    assert SEEDED_CURRENCIES
    for currency in SEEDED_CURRENCIES:
        for minor in (0, 1, 99, 100, 123456789, -250, 10**12):
            m = Money(amount_minor=minor, currency=currency)
            assert from_odoo(to_odoo(m), currency) == m
