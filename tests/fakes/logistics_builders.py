"""Builders for logistics-mock tests (M1.7). Test-only.

Interface assumed from the implementation (logistics_mock.models.SimEvent): a frozen pydantic
model with fields ref, shipment_ref, equipment_ref, event_type, classifier, code,
event_datetime, event_created_datetime, location, empty_indicator.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from logistics_mock.models import SimEvent

from erp_gateway.seed import Equipment, Shipment
from erp_gateway.status import Milestone

POL = "CNSHA"
POD = "DKAAR"
BL = "HLBN26110457"
BKG = "BK-778812"
SHP = "SHP-1842"
CONTAINER = "MSKU1234567"
T0 = datetime(2026, 11, 1, tzinfo=UTC)

# Plan order of one container's journey: (event_type, code, location, empty_indicator).
PLAN: list[tuple[str, str, str, str | None]] = [
    ("EQUIPMENT", "GTOT", POL, "EMPTY"),
    ("EQUIPMENT", "STUF", POL, "LADEN"),
    ("EQUIPMENT", "GTIN", POL, "LADEN"),
    ("EQUIPMENT", "LOAD", POL, "LADEN"),
    ("TRANSPORT", "DEPA", POL, None),
    ("TRANSPORT", "ARRI", POD, None),
    ("EQUIPMENT", "DISC", POD, "LADEN"),
    ("EQUIPMENT", "GTOT", POD, "LADEN"),
]
PLAN_CODES = [(t, c, loc) for t, c, loc, _ in PLAN]


def shipment(**kw: Any) -> Shipment:
    base: dict[str, Any] = {
        "ref": SHP,
        "order_ref": "ord-1842",
        "bl_number": BL,
        "carrier_booking_ref": BKG,
        "carrier": "Maersk",
        "mode": "SEA_FCL",
        "pol": POL,
        "pod": POD,
        "vessel": "MAERSK EDINBURGH",
        "voyage": "612E",
        "delayed": False,
    }
    return Shipment.model_validate(base | kw)


def equipment(**kw: Any) -> Equipment:
    base: dict[str, Any] = {
        "ref": "EQ-1",
        "shipment_ref": SHP,
        "container_number": CONTAINER,
        "iso_equipment_code": "22G1",
    }
    return Equipment.model_validate(base | kw)


def sim_event(
    ref: str,
    event_type: str,
    classifier: str,
    code: str,
    at: datetime,
    *,
    location: str = POL,
    created: datetime | None = None,
    empty: str | None = None,
    equipment_ref: str | None = None,
    shipment_ref: str = SHP,
) -> SimEvent:
    return SimEvent.model_validate(
        {
            "ref": ref,
            "shipment_ref": shipment_ref,
            "equipment_ref": equipment_ref,
            "event_type": event_type,
            "classifier": classifier,
            "code": code,
            "event_datetime": at,
            "event_created_datetime": created or at,
            "location": location,
            "empty_indicator": empty,
        }
    )


def plan_events(
    deltas_hours: list[int],
    *,
    start: datetime = T0,
    delay_hours: int | None = None,
    shipment_ref: str = SHP,
    equipment_ref: str = "EQ-1",
    prefix: str = "P",
) -> list[SimEvent]:
    """PLN events for PLAN at strictly increasing times (each delta >= 1h).

    With `delay_hours`, an EST ARRI (later than the PLN ARRI) is added and the plan after
    ARRI starts after the EST time."""
    assert len(deltas_hours) == len(PLAN)
    out: list[SimEvent] = []
    t = start
    for i, ((et, code, loc, empty), d) in enumerate(zip(PLAN, deltas_hours, strict=True)):
        t = t + timedelta(hours=d)
        eq = equipment_ref if et == "EQUIPMENT" else None
        out.append(
            sim_event(
                f"{prefix}-{i}",
                et,
                "PLN",
                code,
                t,
                location=loc,
                created=start,
                empty=empty,
                equipment_ref=eq,
                shipment_ref=shipment_ref,
            )
        )
        if code == "ARRI" and delay_hours is not None:
            t = t + timedelta(hours=delay_hours)
            out.append(
                sim_event(
                    f"{prefix}-{i}-est",
                    et,
                    "EST",
                    code,
                    t,
                    location=loc,
                    created=start + timedelta(hours=1),
                    shipment_ref=shipment_ref,
                )
            )
    return out


def to_milestone(e: SimEvent) -> Milestone:
    return Milestone(
        event_type=e.event_type,  # pyright: ignore[reportArgumentType]
        classifier=e.classifier,  # pyright: ignore[reportArgumentType]
        code=e.code,
        location=e.location,
        empty_indicator=e.empty_indicator,  # pyright: ignore[reportArgumentType]
        event_datetime=e.event_datetime,
        created_at=e.event_created_datetime,
    )
