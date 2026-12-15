"""features/12_erp_integration.feature: the four M1.5 scenarios plus the four M2.3 write-flow
scenarios (credit note, concurrency, version mismatch, retry after timeout). The PO and status
scenarios (`@deterministic @odoo`) run on the FakeErpAdapter and, marked `odoo`, on the
OdooAdapter (`make test-odoo`); the credit-note scenario runs on the Fake here and on Odoo in
test_erp_integration_odoo.py. Fixtures and the write-flow steps live in tests/bdd/conftest.py.

The "ERP unavailable routes to humans" scenario belongs to the worker (a later task) and the
Odoo-only ones to test_erp_integration_odoo.py; they stay unbound here.
"""

from __future__ import annotations

import importlib
from datetime import date
from typing import Any

from mcp import Client
from pytest_bdd import given, parsers, scenario, then, when

from common.money import Money
from erp_gateway.money import SEEDED_CURRENCIES, from_odoo, to_odoo
from fakes.erp_builders import maybe_await, milestone, utc

FEATURE = "12_erp_integration.feature"
SO = "SO-2026-01842"


@scenario(FEATURE, "Buyer PO is resolved through the customer reference")
def test_buyer_po_is_resolved(backend: Any) -> None:
    # `backend` is requested explicitly so conftest's pytest_generate_tests can pick the legs.
    ...


@scenario(FEATURE, "Order status is derived from ERP state and DCSA events")
def test_order_status_is_derived(backend: Any) -> None:
    # `backend` is requested explicitly so conftest's pytest_generate_tests can pick the legs.
    ...


@scenario(FEATURE, "ETA comes from the latest estimated or actual arrival event")
def test_eta_from_latest_event(backend: Any) -> None:
    # `backend` is requested explicitly so conftest's pytest_generate_tests can pick the legs.
    ...


@scenario(FEATURE, "Money conversion is exact for every seeded currency")
def test_money_conversion_is_exact(backend: Any) -> None:
    # `backend` is requested explicitly so conftest's pytest_generate_tests can pick the legs.
    ...


@scenario(FEATURE, "Credit note is booked in the ERP as a customer refund document")
def test_credit_note_is_booked(backend: Any) -> None:
    # Fake leg; the Odoo leg is test_credit_note_is_booked_in_odoo (test_erp_integration_odoo.py).
    ...


@scenario(FEATURE, "Concurrent writes on the same order are serialized")
def test_concurrent_writes_are_serialized(backend: Any) -> None:
    # `backend` is requested explicitly so conftest's pytest_generate_tests can pick the legs.
    ...


@scenario(FEATURE, "Version mismatch fails closed")
def test_version_mismatch_fails_closed(backend: Any) -> None:
    # `backend` is requested explicitly so conftest's pytest_generate_tests can pick the legs.
    ...


@scenario(FEATURE, "Retried ERP write after a timeout does not duplicate the credit note")
def test_retried_write_after_timeout(backend: Any) -> None:
    # `backend` is requested explicitly so conftest's pytest_generate_tests can pick the legs.
    ...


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
@given(parsers.parse('the order\'s ERP state is "{erp_state}"'))
def _set_erp_state(ctx: dict[str, Any], erp_state: str) -> None:
    ctx["erp_state"] = erp_state


@given(parsers.parse('the latest logistics event is "{event}"'))
def _add_latest_event(arranger: Any, run: Any, ctx: dict[str, Any], event: str) -> None:
    """Fake: edits the order and adds the event. Odoo: picks a seeded order in that state."""
    ctx["buyer"], ctx["so_no"] = run(arranger.prepare(ctx["erp_state"], event))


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


async def _tracking_via_mcp(erp: Any, logistics: Any, buyer: str, so_no: str) -> dict[str, Any]:
    """The ETA scenario goes through the commerce-mcp tool (in-memory MCP client), not the
    gateway helper: the acting buyer travels in `_meta`, the result is the tool's projection."""
    server_mod = importlib.import_module("commerce_mcp.server")
    server = server_mod.build_server(server_mod.Deps(erp=erp, logistics=logistics))
    async with Client(server, raise_exceptions=True) as client:
        result = await client.call_tool(
            "get_shipment_tracking", {"so_no": so_no}, meta={"acting_buyer_id": buyer}
        )
    assert not result.is_error, result.structured_content
    assert result.structured_content is not None
    return result.structured_content


@when(parsers.parse('"get_shipment_tracking" is called for "{so_no}"'))
def _call_tracking(erp: Any, logistics: Any, run: Any, ctx: dict[str, Any], so_no: str) -> None:
    ctx["tracking"] = run(_tracking_via_mcp(erp, logistics, ctx["buyer"], so_no))


@then(parsers.parse('the eta is "{eta}"'))
def _eta_is(ctx: dict[str, Any], eta: str) -> None:
    assert date.fromisoformat(ctx["tracking"]["eta"]) == date.fromisoformat(eta)


@then(
    parsers.parse(
        'the events list contains the DCSA codes "{first}" and "{second}" with classifiers'
    )
)
def _events_have_codes(ctx: dict[str, Any], first: str, second: str) -> None:
    events = ctx["tracking"]["events"]
    for code in (first, second):
        assert any(
            e["eventCode"] == code and e["classifier"] in {"PLN", "EST", "ACT"} for e in events
        )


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
