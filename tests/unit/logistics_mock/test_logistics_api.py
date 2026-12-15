"""logistics_mock.app: shipments, DCSA T&T 2.2 /v2/events, visibility by clock, sim/advance."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from logistics_mock.app import create_app
from logistics_mock.config import LogisticsSettings
from logistics_mock.store import InMemoryEventStore

from fakes.logistics_builders import (
    BKG,
    BL,
    CONTAINER,
    POD,
    POL,
    T0,
    equipment,
    plan_events,
    shipment,
    sim_event,
)

DB = "postgresql+asyncpg://logistics:x@localhost:5432/harborline"


def settings(environment: str = "dev", *, sim_advance: bool = False) -> LogisticsSettings:
    return LogisticsSettings(  # pyright: ignore[reportCallIssue]
        database_url=DB,  # pyright: ignore[reportArgumentType]
        environment=environment,  # pyright: ignore[reportArgumentType]
        enable_sim_advance=sim_advance,  # pyright: ignore[reportCallIssue]
    )


async def make_store(clock: datetime | None = None) -> InMemoryEventStore:
    store = InMemoryEventStore()
    await store.upsert_shipments(
        [shipment(), shipment(ref="SHP-2", bl_number="BL-2", carrier_booking_ref="BK-2")]
    )
    await store.upsert_equipment([equipment()])
    await store.upsert_events(
        [
            sim_event(
                "E-gtot",
                "EQUIPMENT",
                "ACT",
                "GTOT",
                T0 + timedelta(days=1),
                empty="EMPTY",
                equipment_ref="EQ-1",
            ),
            sim_event(
                "E-load",
                "EQUIPMENT",
                "ACT",
                "LOAD",
                T0 + timedelta(days=2),
                empty="LADEN",
                equipment_ref="EQ-1",
            ),
            sim_event("E-depa", "TRANSPORT", "ACT", "DEPA", T0 + timedelta(days=3)),
            sim_event(
                "E-arri",
                "TRANSPORT",
                "EST",
                "ARRI",
                T0 + timedelta(days=20),
                location=POD,
                created=T0 + timedelta(days=3),
            ),
            sim_event("E-issu", "SHIPMENT", "ACT", "ISSU", T0 + timedelta(days=1, hours=1)),
            sim_event(
                "E-other", "TRANSPORT", "ACT", "DEPA", T0 + timedelta(days=3), shipment_ref="SHP-2"
            ),
        ]
    )
    if clock is not None:
        await store.set_clock(clock)
    return store


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    store = await make_store(T0 + timedelta(days=10))
    app = create_app(store=store, settings=settings())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://logistics"
    ) as c:
        yield c


async def test_healthz(client: httpx.AsyncClient) -> None:
    r = await client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


async def test_shipment_by_bl(client: httpx.AsyncClient) -> None:
    r = await client.get("/v1/shipments", params={"blNumber": BL})
    assert r.status_code == 200
    assert r.json() == {
        "blNumber": BL,
        "carrierBookingReference": BKG,
        "carrier": "Maersk",
        "mode": "SEA_FCL",
        "pol": POL,
        "pod": POD,
        "vessel": "MAERSK EDINBURGH",
        "voyage": "612E",
        "containers": [CONTAINER],
    }


async def test_unknown_shipment_is_404(client: httpx.AsyncClient) -> None:
    assert (await client.get("/v1/shipments", params={"blNumber": "NOPE"})).status_code == 404


async def events(client: httpx.AsyncClient, **params: str | int) -> list[dict[str, Any]]:
    r = await client.get("/v2/events", params=params)
    assert r.status_code == 200, r.text
    body = r.json()
    assert isinstance(body, list)
    return body


async def test_events_by_bl_use_dcsa_field_names(client: httpx.AsyncClient) -> None:
    body = await events(client, transportDocumentReference=BL)
    by_id = {e["eventID"]: e for e in body}
    assert set(by_id) == {"E-gtot", "E-load", "E-depa", "E-arri", "E-issu"}

    load = by_id["E-load"]
    assert load["eventType"] == "EQUIPMENT"
    assert load["eventClassifierCode"] == "ACT"
    assert load["equipmentEventTypeCode"] == "LOAD"
    assert load["emptyIndicatorCode"] == "LADEN"
    assert load["equipmentReference"] == CONTAINER
    assert load["transportCall"]["UNLocationCode"] == POL
    assert datetime.fromisoformat(load["eventDateTime"]) == T0 + timedelta(days=2)
    assert datetime.fromisoformat(load["eventCreatedDateTime"]) == T0 + timedelta(days=2)
    refs = {
        (d["documentReferenceType"], d["documentReferenceValue"])
        for d in load["documentReferences"]
    }
    assert refs == {("BKG", BKG), ("TRD", BL)}

    assert by_id["E-gtot"]["emptyIndicatorCode"] == "EMPTY"
    depa = by_id["E-depa"]
    assert depa["eventType"] == "TRANSPORT"
    assert depa["transportEventTypeCode"] == "DEPA"
    assert "equipmentEventTypeCode" not in depa
    arri = by_id["E-arri"]
    assert arri["eventClassifierCode"] == "EST"
    assert arri["transportCall"]["UNLocationCode"] == POD
    issu = by_id["E-issu"]
    assert issu["eventType"] == "SHIPMENT"
    assert issu["shipmentEventTypeCode"] == "ISSU"


async def test_events_sorted_by_event_then_created_datetime(client: httpx.AsyncClient) -> None:
    body = await events(client, transportDocumentReference=BL)
    keys = [(e["eventDateTime"], e["eventCreatedDateTime"]) for e in body]
    parsed = [(datetime.fromisoformat(a), datetime.fromisoformat(b)) for a, b in keys]
    assert parsed == sorted(parsed)


async def test_filter_by_carrier_booking_reference(client: httpx.AsyncClient) -> None:
    body = await events(client, carrierBookingReference=BKG)
    assert {e["eventID"] for e in body} == {"E-gtot", "E-load", "E-depa", "E-arri", "E-issu"}
    assert await events(client, carrierBookingReference="BK-NOPE") == []


async def test_unknown_bl_gives_empty_list(client: httpx.AsyncClient) -> None:
    assert await events(client, transportDocumentReference="NOPE") == []


async def test_filter_event_type_comma_list(client: httpx.AsyncClient) -> None:
    body = await events(client, transportDocumentReference=BL, eventType="SHIPMENT,TRANSPORT")
    assert {e["eventType"] for e in body} == {"SHIPMENT", "TRANSPORT"}
    body = await events(client, transportDocumentReference=BL, eventType="EQUIPMENT")
    assert {e["eventID"] for e in body} == {"E-gtot", "E-load"}


async def test_filter_type_specific_codes(client: httpx.AsyncClient) -> None:
    body = await events(
        client, transportDocumentReference=BL, eventType="EQUIPMENT", equipmentEventTypeCode="LOAD"
    )
    assert [e["eventID"] for e in body] == ["E-load"]
    body = await events(
        client, transportDocumentReference=BL, eventType="TRANSPORT", transportEventTypeCode="ARRI"
    )
    assert [e["eventID"] for e in body] == ["E-arri"]
    body = await events(
        client,
        transportDocumentReference=BL,
        eventType="TRANSPORT",
        transportEventTypeCode="ARRI,DEPA",
    )
    assert {e["eventID"] for e in body} == {"E-arri", "E-depa"}


async def test_filter_by_equipment_reference(client: httpx.AsyncClient) -> None:
    body = await events(client, equipmentReference=CONTAINER)
    assert {e["eventID"] for e in body} == {"E-gtot", "E-load"}


async def test_limit_and_unknown_params(client: httpx.AsyncClient) -> None:
    body = await events(client, transportDocumentReference=BL, limit=2, shipmentRef="ignored")
    assert len(body) == 2
    full = await events(client, transportDocumentReference=BL, limit=2)
    assert [e["eventID"] for e in body] == [e["eventID"] for e in full]


@pytest.mark.parametrize(
    "params",
    [
        {"eventType": "BOGUS"},
        {"eventType": "TRANSPORT,BOGUS"},
        {"transportEventTypeCode": "XXXX"},
        {"equipmentEventTypeCode": "NOPE"},
    ],
)
async def test_bad_enum_is_400(client: httpx.AsyncClient, params: dict[str, str]) -> None:
    r = await client.get("/v2/events", params=params)
    assert r.status_code == 400


async def test_events_visible_only_after_created_datetime() -> None:
    store = await make_store(T0 + timedelta(days=2))
    app = create_app(store=store, settings=settings(sim_advance=True))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://logistics"
    ) as c:
        ids = {e["eventID"] for e in await events(c, transportDocumentReference=BL)}
        # E-depa (day 3) and E-arri (created day 3) are not visible yet at day 2
        assert ids == {"E-gtot", "E-load", "E-issu"}
        r = await c.post("/v1/sim/advance", params={"to": (T0 + timedelta(days=3)).isoformat()})
        assert r.status_code == 200
        ids = {e["eventID"] for e in await events(c, transportDocumentReference=BL)}
        assert {"E-depa", "E-arri"} <= ids


async def test_sim_advance_creates_acts_and_moves_clock() -> None:
    store = InMemoryEventStore()
    await store.upsert_shipments([shipment()])
    await store.upsert_equipment([equipment()])
    plan = plan_events([24, 48, 12, 6, 24, 24 * 14, 12, 24])
    await store.upsert_events(plan)
    await store.set_clock(T0)
    app = create_app(store=store, settings=settings(sim_advance=True))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://logistics"
    ) as c:
        to = plan[3].event_datetime
        r = await c.post("/v1/sim/advance", params={"to": to.isoformat()})
        assert r.status_code == 200
        body = r.json()
        assert body["created"] == 4
        assert datetime.fromisoformat(body["now"]) == to
        assert await store.get_clock() == to

        acts = [
            e
            for e in await events(c, transportDocumentReference=BL)
            if e["eventClassifierCode"] == "ACT"
        ]
        assert len(acts) == 4

        again = await c.post("/v1/sim/advance", params={"to": to.isoformat()})
        assert again.status_code == 200
        assert again.json()["created"] == 0

        back = await c.post("/v1/sim/advance", params={"to": T0.isoformat()})
        assert back.status_code in (400, 409, 422)
        assert await store.get_clock() == to


async def test_sim_advance_accepts_z_suffix() -> None:
    store = await make_store(T0)
    app = create_app(store=store, settings=settings(sim_advance=True))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://logistics"
    ) as c:
        r = await c.post("/v1/sim/advance", params={"to": "2026-11-05T00:00:00Z"})
        assert r.status_code == 200
        assert datetime.fromisoformat(r.json()["now"]) == datetime(2026, 11, 5, tzinfo=UTC)


async def _advance_status(cfg: LogisticsSettings) -> tuple[int, datetime | None, datetime]:
    t0 = T0
    store = await make_store(t0)
    app = create_app(store=store, settings=cfg)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://logistics"
    ) as c:
        r = await c.post("/v1/sim/advance", params={"to": "2026-11-05T00:00:00Z"})
    return r.status_code, await store.get_clock(), t0


async def test_sim_advance_is_disabled_by_default() -> None:
    status, clock, t0 = await _advance_status(settings())
    assert status == 404
    assert clock == t0


async def test_sim_advance_is_disabled_by_default_in_every_environment() -> None:
    for env in ("dev", "test", "prod"):
        status, clock, t0 = await _advance_status(settings(env))
        assert (status, clock) == (404, t0), env


async def test_sim_advance_flag_enables_it() -> None:
    status, clock, _ = await _advance_status(settings(sim_advance=True))
    assert status == 200
    assert clock == datetime(2026, 11, 5, tzinfo=UTC)


async def test_sim_advance_flag_alone_decides_even_in_prod() -> None:
    status, clock, _ = await _advance_status(settings("prod", sim_advance=True))
    assert status == 200
    assert clock == datetime(2026, 11, 5, tzinfo=UTC)


def test_sim_advance_flag_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOGISTICS_DATABASE_URL", DB)
    monkeypatch.delenv("LOGISTICS_ENABLE_SIM_ADVANCE", raising=False)
    assert LogisticsSettings().enable_sim_advance is False  # pyright: ignore[reportCallIssue]
    monkeypatch.setenv("LOGISTICS_ENABLE_SIM_ADVANCE", "true")
    assert LogisticsSettings().enable_sim_advance is True  # pyright: ignore[reportCallIssue]
