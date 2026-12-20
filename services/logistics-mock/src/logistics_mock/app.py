"""FastAPI app: shipments, DCSA T&T 2.2 `GET /v2/events`, and the dev-only simulation clock.

Field names and enums follow DCSA_TNT 2.2.0 / EVENT_DOMAIN 1.0.4. An event is visible only once
its `eventCreatedDateTime` is at or before the simulation clock (no clock: all visible).

Deviation from the DCSA schema: SHIPMENT events also carry `transportCall.UNLocationCode`, so a
document milestone keeps its place (the gateway's Milestone needs a location)."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from logistics_mock.config import LogisticsSettings, get_settings
from logistics_mock.models import (
    EQUIPMENT_EVENT_TYPE_CODES,
    EVENT_TYPES,
    SHIPMENT_EVENT_TYPE_CODES,
    TRANSPORT_EVENT_TYPE_CODES,
    Equipment,
    Shipment,
    SimEvent,
)
from logistics_mock.simulate import advance
from logistics_mock.store import EventStore, SqlEventStore
from pydantic import AwareDatetime

from common.db import create_engine, make_session_factory

CODE_FIELD = {
    "TRANSPORT": "transportEventTypeCode",
    "EQUIPMENT": "equipmentEventTypeCode",
    "SHIPMENT": "shipmentEventTypeCode",
}


def _iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def _enum_list(name: str, raw: str | None, allowed: frozenset[str]) -> set[str] | None:
    """Parse a DCSA comma-separated enum filter (style=form, explode=false); 400 on bad values."""
    if raw is None or raw.strip() == "":
        return None
    values = {v.strip() for v in raw.split(",") if v.strip()}
    bad = sorted(values - allowed)
    if bad:
        raise HTTPException(status_code=400, detail=f"invalid {name}: {', '.join(bad)}")
    return values


def to_dcsa(event: SimEvent, shipment: Shipment, equipment: Equipment | None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "eventID": event.ref,
        "eventType": event.event_type,
        "eventClassifierCode": event.classifier,
        "eventDateTime": _iso(event.event_datetime),
        "eventCreatedDateTime": _iso(event.event_created_datetime),
        CODE_FIELD[event.event_type]: event.code,
    }
    if event.event_type == "EQUIPMENT":
        if equipment is not None:
            body["equipmentReference"] = equipment.container_number
            body["ISOEquipmentCode"] = equipment.iso_equipment_code
        if event.empty_indicator is not None:
            body["emptyIndicatorCode"] = event.empty_indicator
    body["transportCall"] = {"UNLocationCode": event.location}
    body["documentReferences"] = [
        {"documentReferenceType": "BKG", "documentReferenceValue": shipment.carrier_booking_ref},
        {"documentReferenceType": "TRD", "documentReferenceValue": shipment.bl_number},
    ]
    return body


def create_app(
    *, store: EventStore | None = None, settings: LogisticsSettings | None = None
) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        yield
        engine = getattr(app.state, "engine", None)
        if engine is not None:
            await engine.dispose()

    app = FastAPI(title="Harborline logistics mock (DCSA T&T 2.2)", lifespan=lifespan)
    if store is None:
        engine = create_engine(settings.database_url.get_secret_value())
        app.state.engine = engine  # disposed on shutdown (lifespan)
        store = SqlEventStore(make_session_factory(engine))
    db: EventStore = store

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"status": "ok"}

    @app.get("/v1/shipments")
    async def get_shipment(  # pyright: ignore[reportUnusedFunction]
        bl_number: Annotated[str, Query(alias="blNumber")],
    ) -> dict[str, Any]:
        shipment = await db.get_shipment_by_bl(bl_number)
        if shipment is None:
            raise HTTPException(status_code=404, detail="shipment not found")
        containers = sorted(e.container_number for e in await db.list_equipment(shipment.ref))
        return {
            "blNumber": shipment.bl_number,
            "carrierBookingReference": shipment.carrier_booking_ref,
            "carrier": shipment.carrier,
            "mode": shipment.mode,
            "pol": shipment.pol,
            "pod": shipment.pod,
            "vessel": shipment.vessel,
            "voyage": shipment.voyage,
            "containers": containers,
        }

    @app.get("/v2/events")
    async def list_events(  # pyright: ignore[reportUnusedFunction]
        transport_document_reference: Annotated[
            str | None, Query(alias="transportDocumentReference")
        ] = None,
        carrier_booking_reference: Annotated[
            str | None, Query(alias="carrierBookingReference")
        ] = None,
        event_type: Annotated[str | None, Query(alias="eventType")] = None,
        transport_event_type_code: Annotated[
            str | None, Query(alias="transportEventTypeCode")
        ] = None,
        equipment_event_type_code: Annotated[
            str | None, Query(alias="equipmentEventTypeCode")
        ] = None,
        shipment_event_type_code: Annotated[
            str | None, Query(alias="shipmentEventTypeCode")
        ] = None,
        equipment_reference: Annotated[str | None, Query(alias="equipmentReference")] = None,
        limit: Annotated[int, Query(ge=1)] = 100,
    ) -> list[dict[str, Any]]:
        types = _enum_list("eventType", event_type, EVENT_TYPES)
        codes: dict[str, set[str] | None] = {
            "TRANSPORT": _enum_list(
                "transportEventTypeCode", transport_event_type_code, TRANSPORT_EVENT_TYPE_CODES
            ),
            "EQUIPMENT": _enum_list(
                "equipmentEventTypeCode", equipment_event_type_code, EQUIPMENT_EVENT_TYPE_CODES
            ),
            "SHIPMENT": _enum_list(
                "shipmentEventTypeCode", shipment_event_type_code, SHIPMENT_EVENT_TYPE_CODES
            ),
        }

        # Filtered requests read only the selected shipments (targeted lookups, no full scan);
        # each filter narrows the candidate set and an empty set returns before any event read.
        equipment_refs: set[str] | None = None
        if (
            transport_document_reference is None
            and carrier_booking_reference is None
            and equipment_reference is None
        ):
            shipments = {s.ref: s for s in await db.list_shipments()}
        else:
            candidates: dict[str, Shipment] | None = None
            if transport_document_reference is not None:
                by_bl = await db.get_shipment_by_bl(transport_document_reference)
                candidates = {} if by_bl is None else {by_bl.ref: by_bl}
            if carrier_booking_reference is not None and candidates != {}:
                booked = await db.get_shipments_by_booking_ref(carrier_booking_reference)
                candidates = {s.ref: s for s in booked if candidates is None or s.ref in candidates}
            if equipment_reference is not None and candidates != {}:
                found = await db.find_equipment(equipment_reference)
                equipment_refs = {e.ref for e in found}
                wanted = {e.shipment_ref for e in found}
                if candidates is not None:
                    candidates = {r: s for r, s in candidates.items() if r in wanted}
                else:
                    candidates = {s.ref: s for s in await db.get_shipments_by_refs(wanted)}
            shipments = candidates or {}
        selected = set(shipments)
        if not selected:
            return []

        equipment = {e.ref: e for r in selected for e in await db.list_equipment(r)}
        clock = await db.get_clock()
        out: list[SimEvent] = []
        for e in await db.list_events(selected):
            if clock is not None and e.event_created_datetime > clock:
                continue
            if types is not None and e.event_type not in types:
                continue
            wanted_codes = codes[e.event_type]
            if wanted_codes is not None and e.code not in wanted_codes:
                continue
            if equipment_refs is not None and e.equipment_ref not in equipment_refs:
                continue
            out.append(e)
        out.sort(key=lambda e: (e.event_datetime, e.event_created_datetime, e.ref))
        return [
            to_dcsa(
                e,
                shipments[e.shipment_ref],
                equipment.get(e.equipment_ref) if e.equipment_ref else None,
            )
            for e in out[:limit]
        ]

    if settings.enable_sim_advance:

        @app.post("/v1/sim/advance")
        async def sim_advance(  # pyright: ignore[reportUnusedFunction]
            to: Annotated[AwareDatetime, Query()],
        ) -> JSONResponse:
            to = to.astimezone(UTC)
            now = await db.get_clock()
            try:
                created = advance(await db.list_events(), now=now or to, to=to)
            except ValueError as exc:
                return JSONResponse({"detail": str(exc)}, status_code=409)
            await db.upsert_events(created)
            await db.set_clock(to)
            return JSONResponse({"now": _iso(to), "created": len(created)})

    return app


__all__ = ["create_app", "to_dcsa"]
