"""logistics_mock.store.SqlEventStore against the dev Postgres (role/schema `logistics`).

Needs `make up` (+ the logistics-mock migration applied: `alembic -c services/logistics-mock/
alembic.ini upgrade head`) and LOGISTICS_DATABASE_URL in the environment. Assumed:
SqlEventStore(session_factory: async_sessionmaker[AsyncSession]) with the same async methods
as InMemoryEventStore."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
from logistics_mock.config import LogisticsSettings
from logistics_mock.store import SqlEventStore
from sqlalchemy.ext.asyncio import async_sessionmaker

from common.db import create_engine, make_session_factory
from fakes import deployed
from fakes.logistics_builders import T0, equipment, shipment, sim_event

pytestmark = pytest.mark.integration


@pytest.fixture
async def store() -> AsyncIterator[SqlEventStore]:
    settings = LogisticsSettings()  # pyright: ignore[reportCallIssue]
    engine = create_engine(
        deployed.checked_url(settings.database_url, "logistics-mock", "LOGISTICS_DATABASE_URL")
    )
    factory: async_sessionmaker = make_session_factory(engine)  # pyright: ignore[reportMissingTypeArgument]
    s = SqlEventStore(factory)
    prior = await s.get_clock()
    try:
        yield s
    finally:
        if prior is not None:
            await s.set_clock(prior)
        await engine.dispose()


async def test_sql_store_roundtrip_and_upsert(store: SqlEventStore) -> None:
    n = uuid.uuid4().hex[:10]
    shp, eq = f"T-SHP-{n}", f"T-EQ-{n}"
    bl = f"T-BL-{n}"
    await store.upsert_shipments([shipment(ref=shp, bl_number=bl, carrier_booking_ref=f"T-BK-{n}")])
    await store.upsert_equipment(
        [equipment(ref=eq, shipment_ref=shp, container_number=f"TEST{n[:7]}")]
    )
    ev = sim_event(
        f"T-EV-{n}",
        "EQUIPMENT",
        "PLN",
        "LOAD",
        T0,
        empty="LADEN",
        equipment_ref=eq,
        shipment_ref=shp,
    )
    await store.upsert_events([ev])
    await store.upsert_events(
        [ev, ev.model_copy(update={"event_datetime": T0 + timedelta(days=1)})]
    )

    got = await store.get_shipment_by_bl(bl)
    assert got is not None
    assert got.ref == shp
    assert await store.get_shipment_by_bl("T-NOPE") is None
    assert [e.ref for e in await store.list_equipment(shp)] == [eq]
    mine = [e for e in await store.list_events() if e.shipment_ref == shp]
    assert len(mine) == 1
    assert mine[0].event_datetime == T0 + timedelta(days=1)
    assert mine[0].event_datetime.utcoffset() == timedelta(0)
    assert mine[0].equipment_ref == eq
    assert mine[0].empty_indicator == "LADEN"

    await store.upsert_shipments([got.model_copy(update={"vessel": "EVER ACE"})])
    again = await store.get_shipment_by_bl(bl)
    assert again is not None
    assert again.vessel == "EVER ACE"


async def test_sql_store_clock(store: SqlEventStore) -> None:
    await store.set_clock(T0)
    assert await store.get_clock() == T0
    await store.set_clock(T0 + timedelta(days=2))
    assert await store.get_clock() == T0 + timedelta(days=2)


async def test_sql_store_bulk_upsert_exceeds_bind_parameter_limit(store: SqlEventStore) -> None:
    """Real seed size (5,309 shipments, 35,867 events) must stay under asyncpg's 32,767 args."""
    n = uuid.uuid4().hex[:8]
    n_shipments, n_events = 4_000, 10_000
    shipments = [
        shipment(
            ref=f"B-SHP-{n}-{i}",
            order_ref=f"B-ORD-{n}-{i}",
            bl_number=f"B-BL-{n}-{i}",
            carrier_booking_ref=f"B-BK-{n}-{i}",
        )
        for i in range(n_shipments)
    ]
    equipments = [
        equipment(
            ref=f"B-EQ-{n}-{i}",
            shipment_ref=f"B-SHP-{n}-{i}",
            container_number=f"B{n[:6]}{i:04d}"[:11],
        )
        for i in range(n_shipments)
    ]
    events = [
        sim_event(
            f"B-EV-{n}-{i}",
            "EQUIPMENT",
            "ACT",
            "LOAD",
            T0 + timedelta(minutes=i),
            empty="LADEN",
            equipment_ref=f"B-EQ-{n}-{i % n_shipments}",
            shipment_ref=f"B-SHP-{n}-{i % n_shipments}",
        )
        for i in range(n_events)
    ]
    prefix = f"B-SHP-{n}-"

    async def counts() -> tuple[int, int]:
        ships = [s for s in await store.list_shipments() if s.ref.startswith(prefix)]
        evs = [e for e in await store.list_events() if e.shipment_ref.startswith(prefix)]
        return len(ships), len(evs)

    for _ in range(2):  # the second pass must be an idempotent no-growth upsert
        await store.upsert_shipments(shipments)
        await store.upsert_equipment(equipments)
        await store.upsert_events(events)
        assert await counts() == (n_shipments, n_events)
    assert len(await store.list_equipment(f"B-SHP-{n}-0")) == 1
    assert len(await store.list_equipment(f"B-SHP-{n}-{n_shipments - 1}")) == 1
