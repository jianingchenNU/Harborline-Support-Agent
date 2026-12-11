"""Arrangers for the order-status scenario outline (features/12_erp_integration.feature).

The outline names an ERP state ("picking assigned") and a latest logistics event ("ACT
TRANSPORT DEPA at POL"). How to get an order into that state differs per backend:
FakeArranger edits the in-memory order; OdooArranger picks a seeded order that is already in
that state (Odoo is never poked into a state; data/build is the source of truth).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Protocol

from erp_gateway.status import Milestone
from erp_gateway.tracking import FakeLogisticsGateway, ShipmentInfo
from fakes.erp_builders import maybe_await, milestone, state, utc

FAKE_BUYER = "B-10421"
FAKE_SO = "SO-2026-01842"

# erp_state text -> (ErpOrderState kwargs, seed statuses that match in Odoo)
ERP_STATES: dict[str, tuple[dict[str, Any], tuple[str, ...]]] = {
    "confirmed, deposit invoice unpaid": (
        {"deposit_paid": False, "picking": "confirmed"},
        ("PENDING_DEPOSIT",),
    ),
    "deposit paid, picking waiting": (
        {"deposit_paid": True, "picking": "waiting"},
        ("IN_PRODUCTION",),
    ),
    "picking assigned": ({"deposit_paid": True, "picking": "assigned"}, ("READY_TO_SHIP",)),
    "picking done": (
        {"deposit_paid": True, "picking": "done"},
        ("SHIPPED", "ARRIVED", "DELIVERED"),
    ),
    "cancelled": (
        {"state": "cancel", "deposit_paid": False, "picking": None},
        ("CANCELLED",),
    ),
}
_DEPOSIT_ROWS = {"confirmed, deposit invoice unpaid", "deposit paid, picking waiting"}

_EVENT = re.compile(
    r"^(?P<cls>PLN|EST|ACT) (?P<type>SHIPMENT|TRANSPORT|EQUIPMENT) (?P<code>[A-Z]+)"
    r"(?: (?P<load>laden|empty))? at (?P<where>POL|POD)$"
)


def parse_event(text: str, pol: str | None, pod: str | None) -> Milestone | None:
    """'ACT EQUIPMENT GTOT laden at POD' -> Milestone at the shipment's pod; 'none' -> None."""
    if text == "none":
        return None
    m = _EVENT.match(text)
    assert m, f"unrecognised event text: {text!r}"
    empty = {"laden": "LADEN", "empty": "EMPTY", None: None}[m["load"]]
    location = pol if m["where"] == "POL" else pod
    assert location, f"order has no {m['where']} to place {text!r}"
    return milestone(m["type"], m["cls"], m["code"], location, utc(2026, 11, 25, 10), empty=empty)


class ErpArranger(Protocol):
    async def prepare(self, erp_state_text: str, event_text: str) -> tuple[str, str]:
        """Bring an order into `erp_state_text` with `event_text` as its latest logistics
        event; returns (buyer_id, so_no) of that order."""
        ...


class FakeArranger:
    def __init__(self, erp: Any, logistics: FakeLogisticsGateway) -> None:
        self._erp = erp
        self._logistics = logistics

    async def prepare(self, erp_state_text: str, event_text: str) -> tuple[str, str]:
        kwargs, _ = ERP_STATES[erp_state_text]
        order = await self._erp.get_order(FAKE_BUYER, FAKE_SO)
        await maybe_await(self._erp.set_order_state(FAKE_SO, state(**kwargs)))
        event = parse_event(event_text, order.pol, order.pod)
        if event is not None:
            assert order.bl_no
            await maybe_await(self._logistics.add_event(order.bl_no, event))
        return FAKE_BUYER, FAKE_SO


def _read(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


class OdooArranger:
    """Picks a seeded order (data/build, or $HL_SEED_BUILD_DIR) whose seed status matches the
    row, of a buyer without credit_hold; uses the "30/70 T/T" terms for the deposit rows.
    Builds that order's shipment in the logistics fake (no events), then adds the row's."""

    def __init__(
        self, erp: Any, logistics: FakeLogisticsGateway, build_dir: Path | None = None
    ) -> None:
        self._erp = erp
        self._logistics = logistics
        self._dir = build_dir or Path(os.environ.get("HL_SEED_BUILD_DIR", "data/build"))

    def _pick(self, erp_state_text: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
        _, statuses = ERP_STATES[erp_state_text]
        held = {b["ref"] for b in _read(self._dir / "buyers.jsonl") if "credit_hold" in b["flags"]}
        shipments = {s["order_ref"]: s for s in _read(self._dir / "shipments.jsonl")}
        needs_shipment = erp_state_text == "picking done"
        for order in _read(self._dir / "orders.jsonl"):
            if order["status"] not in statuses or order["buyer_ref"] in held:
                continue
            if erp_state_text in _DEPOSIT_ROWS and order["payment_terms"] != "30/70 T/T":
                continue
            shipment = shipments.get(order["ref"])
            if needs_shipment and shipment is None:
                continue
            return order, shipment
        raise AssertionError(
            f"no seeded order for {erp_state_text!r} (statuses {statuses}) in {self._dir}"
        )

    async def prepare(self, erp_state_text: str, event_text: str) -> tuple[str, str]:
        order, shipment = self._pick(erp_state_text)
        pol = pod = None
        if shipment is not None:
            equipment = _read(self._dir / "equipment.jsonl")
            self._logistics.add_shipment(
                ShipmentInfo(
                    bl_no=shipment["bl_number"],
                    carrier_booking_ref=shipment["carrier_booking_ref"],
                    carrier=shipment["carrier"],
                    mode=shipment["mode"],
                    pol=shipment["pol"],
                    pod=shipment["pod"],
                    vessel=shipment["vessel"],
                    voyage=shipment["voyage"],
                    container_nos=sorted(
                        e["container_number"]
                        for e in equipment
                        if e["shipment_ref"] == shipment["ref"]
                    ),
                )
            )
            pol, pod = shipment["pol"], shipment["pod"]
            event = parse_event(event_text, pol, pod)
            if event is not None:
                self._logistics.add_event(shipment["bl_number"], event)
        else:
            assert event_text == "none", f"{order['so_no']} has no shipment for {event_text!r}"
        return order["buyer_ref"], order["so_no"]
