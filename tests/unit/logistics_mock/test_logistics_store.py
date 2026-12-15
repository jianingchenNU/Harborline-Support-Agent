"""logistics_mock.store.InMemoryEventStore: the EventStore contract (shared with the SQL store).

EventStore (async): upsert_shipments / upsert_equipment / upsert_events (upsert by ref),
list_shipments, get_shipment_by_bl, list_equipment(shipment_ref), list_events,
get_clock / set_clock (None until set)."""

from __future__ import annotations

from datetime import timedelta

from logistics_mock.store import InMemoryEventStore

from fakes.logistics_builders import BL, SHP, T0, equipment, shipment, sim_event


async def test_clock_starts_unset_and_moves() -> None:
    store = InMemoryEventStore()
    assert await store.get_clock() is None
    await store.set_clock(T0)
    assert await store.get_clock() == T0


async def test_shipment_lookup_by_bl_and_upsert_by_ref() -> None:
    store = InMemoryEventStore()
    await store.upsert_shipments([shipment()])
    got = await store.get_shipment_by_bl(BL)
    assert got is not None
    assert got.vessel == "MAERSK EDINBURGH"
    assert await store.get_shipment_by_bl("NOPE") is None

    await store.upsert_shipments([shipment(vessel="EVER ACE")])
    assert len(await store.list_shipments()) == 1
    got = await store.get_shipment_by_bl(BL)
    assert got is not None
    assert got.vessel == "EVER ACE"


async def test_equipment_by_shipment() -> None:
    store = InMemoryEventStore()
    await store.upsert_shipments([shipment()])
    await store.upsert_equipment(
        [equipment(), equipment(ref="EQ-2", container_number="MSKU7654321")]
    )
    assert {e.container_number for e in await store.list_equipment(SHP)} == {
        "MSKU1234567",
        "MSKU7654321",
    }
    assert await store.list_equipment("SHP-OTHER") == []


async def test_events_upsert_by_ref_is_idempotent() -> None:
    store = InMemoryEventStore()
    ev = sim_event("EV-1", "TRANSPORT", "PLN", "ARRI", T0, location="DKAAR")
    await store.upsert_events([ev])
    await store.upsert_events(
        [ev, ev.model_copy(update={"event_datetime": T0 + timedelta(days=1)})]
    )
    events = await store.list_events()
    assert len(events) == 1
    assert events[0].event_datetime == T0 + timedelta(days=1)
