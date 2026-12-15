"""erp_gateway.logistics_http.HttpLogisticsGateway: error mapping + ASGI round trip."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
import pytest
from logistics_mock.app import create_app
from logistics_mock.config import LogisticsSettings
from logistics_mock.store import InMemoryEventStore

from common.errors import NotFound, Unavailable
from erp_gateway.logistics_http import HttpLogisticsGateway
from erp_gateway.status import Milestone
from erp_gateway.tracking import LogisticsGateway
from fakes.logistics_builders import (
    BKG,
    BL,
    CONTAINER,
    POD,
    POL,
    T0,
    equipment,
    shipment,
    sim_event,
    to_milestone,
)

BASE = "http://logistics.test"


def gateway(handler: Any) -> HttpLogisticsGateway:
    return HttpLogisticsGateway(BASE, transport=httpx.MockTransport(handler))


def test_satisfies_protocol() -> None:
    gw: LogisticsGateway = gateway(lambda r: httpx.Response(200, json=[]))
    assert gw is not None


async def test_get_shipment_maps_fields_and_calls_v1_shipments() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(
            200,
            json={
                "blNumber": BL,
                "carrierBookingReference": BKG,
                "carrier": "Maersk",
                "mode": "SEA_FCL",
                "pol": POL,
                "pod": POD,
                "vessel": "V",
                "voyage": "1E",
                "containers": [CONTAINER],
            },
        )

    info = await gateway(handler).get_shipment(BL)
    assert (info.bl_no, info.carrier_booking_ref, info.container_nos) == (BL, BKG, [CONTAINER])
    assert (info.pol, info.pod, info.vessel, info.voyage) == (POL, POD, "V", "1E")
    assert seen[0].url.path == "/v1/shipments"
    assert seen[0].url.params["blNumber"] == BL


async def test_get_shipment_404_is_not_found() -> None:
    gw = gateway(lambda r: httpx.Response(404, json={"detail": "nope"}))
    with pytest.raises(NotFound):
        await gw.get_shipment("X")


async def test_list_events_maps_dcsa_events_to_milestones() -> None:
    seen: list[httpx.Request] = []
    payload = [
        {
            "eventID": "1",
            "eventType": "EQUIPMENT",
            "eventClassifierCode": "ACT",
            "eventDateTime": "2026-11-19T10:00:00Z",
            "eventCreatedDateTime": "2026-11-19T10:05:00Z",
            "equipmentEventTypeCode": "LOAD",
            "emptyIndicatorCode": "LADEN",
            "equipmentReference": CONTAINER,
            "transportCall": {"UNLocationCode": POL},
            "documentReferences": [],
        },
        {
            "eventID": "2",
            "eventType": "TRANSPORT",
            "eventClassifierCode": "EST",
            "eventDateTime": "2026-12-10T08:00:00Z",
            "eventCreatedDateTime": "2026-11-20T08:00:00Z",
            "transportEventTypeCode": "ARRI",
            "transportCall": {"UNLocationCode": POD},
            "documentReferences": [],
        },
        {
            "eventID": "3",
            "eventType": "SHIPMENT",
            "eventClassifierCode": "ACT",
            "eventDateTime": "2026-11-10T08:00:00Z",
            "eventCreatedDateTime": "2026-11-10T08:00:00Z",
            "shipmentEventTypeCode": "ISSU",
            "transportCall": {"UNLocationCode": POL},
            "documentReferences": [],
        },
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=payload)

    got = await gateway(handler).list_events(BL)
    assert seen[0].url.path == "/v2/events"
    assert seen[0].url.params["transportDocumentReference"] == BL
    assert all(isinstance(m, Milestone) for m in got)
    by_code = {m.code: m for m in got}
    load = by_code["LOAD"]
    assert (load.event_type, load.classifier, load.location, load.empty_indicator) == (
        "EQUIPMENT",
        "ACT",
        POL,
        "LADEN",
    )
    assert load.created_at - load.event_datetime == timedelta(minutes=5)
    arri = by_code["ARRI"]
    assert (arri.event_type, arri.classifier, arri.location, arri.empty_indicator) == (
        "TRANSPORT",
        "EST",
        POD,
        None,
    )
    assert by_code["ISSU"].event_type == "SHIPMENT"


@pytest.mark.parametrize("status", [500, 502, 503])
async def test_5xx_is_unavailable(status: int) -> None:
    gw = gateway(lambda r: httpx.Response(status))
    with pytest.raises(Unavailable):
        await gw.get_shipment(BL)
    with pytest.raises(Unavailable):
        await gw.list_events(BL)


@pytest.mark.parametrize(
    "exc", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), httpx.ConnectTimeout("t")]
)
async def test_transport_errors_are_unavailable(exc: Exception) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise exc

    gw = gateway(handler)
    with pytest.raises(Unavailable) as ei:
        await gw.list_events(BL)
    assert ei.value.retryable is True
    with pytest.raises(Unavailable):
        await gw.get_shipment(BL)


async def test_round_trip_through_real_app_matches_loaded_events() -> None:
    store = InMemoryEventStore()
    await store.upsert_shipments([shipment()])
    await store.upsert_equipment([equipment()])
    loaded = [
        sim_event("a", "SHIPMENT", "ACT", "ISSU", T0, location=POL),
        sim_event(
            "b",
            "EQUIPMENT",
            "ACT",
            "GTOT",
            T0 + timedelta(days=1),
            empty="EMPTY",
            equipment_ref="EQ-1",
        ),
        sim_event(
            "c",
            "EQUIPMENT",
            "ACT",
            "LOAD",
            T0 + timedelta(days=2),
            empty="LADEN",
            equipment_ref="EQ-1",
        ),
        sim_event("d", "TRANSPORT", "ACT", "DEPA", T0 + timedelta(days=3)),
        sim_event(
            "e",
            "TRANSPORT",
            "PLN",
            "ARRI",
            T0 + timedelta(days=18),
            location=POD,
            created=T0 + timedelta(hours=2),
        ),
        sim_event(
            "f",
            "TRANSPORT",
            "EST",
            "ARRI",
            T0 + timedelta(days=21),
            location=POD,
            created=T0 + timedelta(days=4),
        ),
    ]
    await store.upsert_events(loaded)
    await store.set_clock(T0 + timedelta(days=5))
    app = create_app(
        store=store,
        settings=LogisticsSettings(  # pyright: ignore[reportCallIssue]
            database_url="postgresql+asyncpg://logistics:x@localhost/harborline",  # pyright: ignore[reportArgumentType]
            environment="dev",
        ),
    )
    gw = HttpLogisticsGateway(BASE, transport=httpx.ASGITransport(app=app))

    info = await gw.get_shipment(BL)
    assert info.container_nos == [CONTAINER]
    assert info.bl_no == BL
    with pytest.raises(NotFound):
        await gw.get_shipment("NOPE")

    got = await gw.list_events(BL)
    expected = sorted(
        (to_milestone(e) for e in loaded), key=lambda m: (m.event_datetime, m.created_at)
    )
    assert got == expected
