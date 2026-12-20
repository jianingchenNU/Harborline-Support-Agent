"""M5.2a verification finding 1: a filtered GET /v2/events reads only the selected shipments.

`list_events` used to load every shipment (`list_shipments()`) and filter in Python, which took
8 s on the 5,309-shipment seed. Assumed store interface (new methods on EventStore and both
stores): `get_shipments_by_booking_ref(booking_ref) -> list[Shipment]` and
`get_shipments_by_refs(refs: Iterable[str]) -> list[Shipment]`; `get_shipment_by_bl` exists."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta
from typing import Any

import httpx
import pytest
from logistics_mock.app import create_app
from logistics_mock.config import LogisticsSettings
from logistics_mock.store import InMemoryEventStore

from fakes.logistics_builders import T0, equipment, shipment, sim_event

DB = "postgresql+asyncpg://logistics:x@localhost:5432/harborline"


class RecordingStore(InMemoryEventStore):
    """In-memory store that records every read and counts full scans."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, Any]] = []

    async def list_shipments(self) -> Any:
        self.calls.append(("list_shipments", None))
        return await super().list_shipments()

    async def list_equipment(self, shipment_ref: str) -> Any:
        self.calls.append(("list_equipment", shipment_ref))
        return await super().list_equipment(shipment_ref)

    async def list_events(self, shipment_refs: Iterable[str] | None = None) -> Any:
        refs = None if shipment_refs is None else frozenset(shipment_refs)
        self.calls.append(("list_events", refs))
        return await super().list_events(refs)

    async def get_shipment_by_bl(self, bl_number: str) -> Any:
        self.calls.append(("get_shipment_by_bl", bl_number))
        return await super().get_shipment_by_bl(bl_number)

    async def find_equipment(self, container_number: str) -> Any:
        self.calls.append(("find_equipment", container_number))
        return await super().find_equipment(container_number)

    def names(self) -> list[str]:
        return [n for n, _ in self.calls]

    def arg(self, name: str) -> list[Any]:
        return [a for n, a in self.calls if n == name]


async def make_store() -> RecordingStore:
    store = RecordingStore()
    ships = [
        shipment(ref="SHP-1", bl_number="BL-1", carrier_booking_ref="BK-1"),
        shipment(ref="SHP-2", bl_number="BL-2", carrier_booking_ref="BK-2"),
        shipment(ref="SHP-3", bl_number="BL-3", carrier_booking_ref="BK-2"),  # shared booking
        shipment(ref="SHP-4", bl_number="BL-4", carrier_booking_ref="BK-4"),
    ]
    await store.upsert_shipments(ships)
    await store.upsert_equipment(
        [
            equipment(ref=f"EQ-{i}", shipment_ref=f"SHP-{i}", container_number=f"MSKU000000{i}")
            for i in (1, 2, 3, 4)
        ]
    )
    events = []
    for i in (1, 2, 3, 4):
        events.append(
            sim_event(
                f"E-{i}-load",
                "EQUIPMENT",
                "ACT",
                "LOAD",
                T0 + timedelta(days=i),
                empty="LADEN",
                equipment_ref=f"EQ-{i}",
                shipment_ref=f"SHP-{i}",
            )
        )
        events.append(
            sim_event(
                f"E-{i}-depa",
                "TRANSPORT",
                "ACT",
                "DEPA",
                T0 + timedelta(days=i, hours=1),
                shipment_ref=f"SHP-{i}",
            )
        )
    await store.upsert_events(events)
    store.calls.clear()
    return store


def client(store: InMemoryEventStore) -> httpx.AsyncClient:
    app = create_app(
        store=store,
        settings=LogisticsSettings(database_url=DB, environment="dev"),  # pyright: ignore[reportCallIssue,reportArgumentType]
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://logistics")


async def get(store: InMemoryEventStore, **params: str) -> list[dict[str, Any]]:
    async with client(store) as c:
        r = await c.get("/v2/events", params=params)
    assert r.status_code == 200, r.text
    return r.json()


async def test_by_bl_never_scans_all_shipments() -> None:
    store = await make_store()
    body = await get(store, transportDocumentReference="BL-1")
    assert {e["eventID"] for e in body} == {"E-1-load", "E-1-depa"}
    assert "list_shipments" not in store.names()
    assert store.arg("get_shipment_by_bl") == ["BL-1"]
    assert store.arg("list_events") == [frozenset({"SHP-1"})]
    assert store.arg("list_equipment") == ["SHP-1"]


async def test_by_booking_reference_never_scans_all_shipments() -> None:
    store = await make_store()
    body = await get(store, carrierBookingReference="BK-2")
    assert {e["eventID"] for e in body} == {"E-2-load", "E-2-depa", "E-3-load", "E-3-depa"}
    assert "list_shipments" not in store.names()
    assert store.arg("list_events") == [frozenset({"SHP-2", "SHP-3"})]
    assert sorted(store.arg("list_equipment")) == ["SHP-2", "SHP-3"]


async def test_by_equipment_reference_never_scans_all_shipments() -> None:
    store = await make_store()
    body = await get(store, equipmentReference="MSKU0000004")
    assert {e["eventID"] for e in body} == {"E-4-load"}
    assert "list_shipments" not in store.names()
    assert store.arg("list_events") == [frozenset({"SHP-4"})]
    assert store.arg("list_equipment") == ["SHP-4"]


async def test_combined_filters_intersect_without_a_scan() -> None:
    store = await make_store()
    body = await get(store, transportDocumentReference="BL-2", carrierBookingReference="BK-2")
    assert {e["eventID"] for e in body} == {"E-2-load", "E-2-depa"}
    none = await get(store, transportDocumentReference="BL-1", carrierBookingReference="BK-2")
    assert none == []
    assert "list_shipments" not in store.names()


async def test_unknown_reference_returns_empty_and_reads_no_events() -> None:
    store = await make_store()
    for params in (
        {"transportDocumentReference": "NOPE"},
        {"carrierBookingReference": "NOPE"},
        {"equipmentReference": "NOPE"},
    ):
        store.calls.clear()
        assert await get(store, **params) == []
        assert "list_shipments" not in store.names()
        assert "list_events" not in store.names()


async def test_unfiltered_request_keeps_todays_behaviour() -> None:
    store = await make_store()
    body = await get(store)
    assert len(body) == 8
    assert store.arg("list_events") == [frozenset({"SHP-1", "SHP-2", "SHP-3", "SHP-4"})]


@pytest.mark.parametrize(
    ("params", "belongs"),
    [
        ({"transportDocumentReference": "BL-3"}, lambda e, p: _doc(e, "TRD") == "BL-3"),
        ({"carrierBookingReference": "BK-2"}, lambda e, p: _doc(e, "BKG") == "BK-2"),
        (
            {"equipmentReference": "MSKU0000001"},
            lambda e, p: e.get("equipmentReference") == "MSKU0000001",
        ),
        (
            {"transportDocumentReference": "BL-2", "eventType": "TRANSPORT"},
            lambda e, p: _doc(e, "TRD") == "BL-2" and e["eventType"] == "TRANSPORT",
        ),
        (
            {"carrierBookingReference": "BK-2", "limit": "3"},
            lambda e, p: _doc(e, "BKG") == "BK-2",
        ),
    ],
)
async def test_filtered_response_equals_the_filtered_full_listing(
    params: dict[str, str], belongs: Any
) -> None:
    """Oracle: the old behaviour is the unfiltered listing narrowed by the same predicate."""
    store = await make_store()
    everything = await get(store, limit="1000")
    expected = [e for e in everything if belongs(e, params)][: int(params.get("limit", "100"))]
    assert await get(store, **params) == expected


def _doc(event: dict[str, Any], kind: str) -> str:
    return next(
        d["documentReferenceValue"]
        for d in event["documentReferences"]
        if d["documentReferenceType"] == kind
    )


async def test_store_lookup_methods_in_memory() -> None:
    store = await make_store()
    by_booking = await store.get_shipments_by_booking_ref("BK-2")  # pyright: ignore[reportAttributeAccessIssue]
    assert [s.ref for s in by_booking] == ["SHP-2", "SHP-3"]
    assert await store.get_shipments_by_booking_ref("NOPE") == []  # pyright: ignore[reportAttributeAccessIssue]
    by_refs = await store.get_shipments_by_refs(["SHP-4", "SHP-1", "SHP-X"])  # pyright: ignore[reportAttributeAccessIssue]
    assert [s.ref for s in by_refs] == ["SHP-1", "SHP-4"]
    assert await store.get_shipments_by_refs([]) == []  # pyright: ignore[reportAttributeAccessIssue]
