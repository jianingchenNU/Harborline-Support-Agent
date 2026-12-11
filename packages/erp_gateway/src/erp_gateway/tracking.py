"""Logistics port + shipment tracking (erp-integration.md §6, §7, features/12 ETA scenario).

ETA rule: among ARRI events at the POD, the ACT one if any; else the EST created last; else
the PLN created last. ETD: the same rule for DEPA at the POL."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Literal, Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict

from common.errors import NotFound
from erp_gateway.protocol import ErpGateway
from erp_gateway.seed import Equipment, Event, Shipment
from erp_gateway.status import Milestone, OrderStatus


class TrackingEvent(BaseModel):
    """DCSA-style event projection returned to callers (contracts/mcp-tools.md)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_type: Literal["SHIPMENT", "TRANSPORT", "EQUIPMENT"]
    event_code: str
    classifier: Literal["PLN", "EST", "ACT"]
    location: str
    at: AwareDatetime
    created_at: AwareDatetime
    empty_indicator: Literal["EMPTY", "LADEN"] | None = None

    @classmethod
    def from_milestone(cls, m: Milestone) -> TrackingEvent:
        return cls(
            event_type=m.event_type,
            event_code=m.code,
            classifier=m.classifier,
            location=m.location,
            at=m.event_datetime,
            created_at=m.created_at,
            empty_indicator=m.empty_indicator,
        )


class ShipmentInfo(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    bl_no: str
    carrier_booking_ref: str
    carrier: str
    mode: str
    pol: str
    pod: str
    vessel: str
    voyage: str
    container_nos: list[str]


class ShipmentTracking(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    so_no: str
    mode: str
    carrier: str
    bl_no: str
    container_nos: list[str]
    pol: str
    pod: str
    etd: date | None
    eta: date | None
    status: OrderStatus
    events: list[TrackingEvent]


def _milestone_date(events: Sequence[Milestone], code: str, location: str) -> date | None:
    matching = [e for e in events if e.code == code and e.location == location]
    for classifier in ("ACT", "EST", "PLN"):
        candidates = [e for e in matching if e.classifier == classifier]
        if candidates:
            latest = max(candidates, key=lambda e: (e.created_at, e.event_datetime))
            return latest.event_datetime.date()
    return None


def compute_eta(events: Sequence[Milestone], pod: str) -> date | None:
    return _milestone_date(events, "ARRI", pod)


def compute_etd(events: Sequence[Milestone], pol: str) -> date | None:
    return _milestone_date(events, "DEPA", pol)


class LogisticsGateway(Protocol):
    async def get_shipment(self, bl_no: str) -> ShipmentInfo: ...
    async def list_events(self, bl_no: str) -> list[Milestone]: ...


class FakeLogisticsGateway:
    """In-memory logistics gateway (seed JSONL or test data)."""

    def __init__(self) -> None:
        self._shipments: dict[str, ShipmentInfo] = {}
        self._events: dict[str, list[Milestone]] = {}

    @classmethod
    def from_seed_dir(cls, path: Path) -> FakeLogisticsGateway:
        gw = cls()
        shipments = [Shipment.model_validate(r) for r in _read_jsonl(path / "shipments.jsonl")]
        equipment = [Equipment.model_validate(r) for r in _read_jsonl(path / "equipment.jsonl")]
        events = [Event.model_validate(r) for r in _read_jsonl(path / "events.jsonl")]
        containers: dict[str, list[str]] = {}
        by_equipment_ref: dict[str, str] = {}
        for eq in equipment:
            containers.setdefault(eq.shipment_ref, []).append(eq.container_number)
            by_equipment_ref[eq.ref] = eq.container_number
        bl_by_ref: dict[str, str] = {}
        for s in shipments:
            bl_by_ref[s.ref] = s.bl_number
            gw.add_shipment(
                ShipmentInfo(
                    bl_no=s.bl_number,
                    carrier_booking_ref=s.carrier_booking_ref,
                    carrier=s.carrier,
                    mode=s.mode,
                    pol=s.pol,
                    pod=s.pod,
                    vessel=s.vessel,
                    voyage=s.voyage,
                    container_nos=sorted(containers.get(s.ref, [])),
                )
            )
        for ev in events:
            bl = bl_by_ref.get(ev.shipment_ref)
            if bl is None:
                continue
            gw.add_event(
                bl,
                Milestone(
                    event_type=ev.event_type,
                    classifier=ev.classifier,
                    code=ev.code,
                    location=ev.location,
                    empty_indicator=ev.empty_indicator,
                    event_datetime=ev.event_datetime,
                    created_at=ev.event_datetime,
                ),
            )
        return gw

    def add_shipment(self, shipment: ShipmentInfo) -> None:
        self._shipments[shipment.bl_no] = shipment
        self._events.setdefault(shipment.bl_no, [])

    def add_event(self, bl_no: str, event: Milestone) -> None:
        self._events.setdefault(bl_no, []).append(event)

    async def get_shipment(self, bl_no: str) -> ShipmentInfo:
        try:
            return self._shipments[bl_no]
        except KeyError:
            raise NotFound(f"shipment {bl_no} not found") from None

    async def list_events(self, bl_no: str) -> list[Milestone]:
        return list(self._events.get(bl_no, []))


def _read_jsonl(path: Path) -> list[dict[str, object]]:
    if not path.exists():
        return []
    rows: list[dict[str, object]] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return rows


async def get_shipment_tracking(
    erp: ErpGateway, logistics: LogisticsGateway, buyer_id: str, so_no: str
) -> ShipmentTracking:
    order = await erp.get_order(buyer_id, so_no)
    if order.bl_no is None:
        raise NotFound(f"no shipment for order {so_no}")
    shipment = await logistics.get_shipment(order.bl_no)
    events = sorted(
        await logistics.list_events(order.bl_no), key=lambda e: (e.event_datetime, e.created_at)
    )
    return ShipmentTracking(
        so_no=order.so_no,
        mode=shipment.mode,
        carrier=shipment.carrier,
        bl_no=shipment.bl_no,
        container_nos=shipment.container_nos,
        pol=shipment.pol,
        pod=shipment.pod,
        etd=compute_etd(events, shipment.pol),
        eta=compute_eta(events, shipment.pod),
        status=order.status,
        events=[TrackingEvent.from_milestone(e) for e in events],
    )


__all__ = [
    "FakeLogisticsGateway",
    "LogisticsGateway",
    "ShipmentInfo",
    "ShipmentTracking",
    "TrackingEvent",
    "compute_eta",
    "compute_etd",
    "get_shipment_tracking",
]
