"""M5.2a verification finding 1: the SQL work of a filtered /v2/events does not grow with the
number of shipments, and the new store lookups match filtering `list_shipments()`.

Needs `make up` + the logistics migration + LOGISTICS_DATABASE_URL. Rows use a unique `T-BND-`
prefix and are deleted afterwards. Assumed new SqlEventStore methods:
`get_shipments_by_booking_ref(booking_ref) -> list[Shipment]` and
`get_shipments_by_refs(refs) -> list[Shipment]`."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
import pytest
from logistics_mock.app import create_app
from logistics_mock.config import LogisticsSettings
from logistics_mock.store import SqlEventStore
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine

from common.db import create_engine, make_session_factory
from fakes import deployed
from fakes.logistics_builders import T0, equipment, shipment, sim_event

pytestmark = pytest.mark.integration

N = 3000
MAX_STATEMENTS = 8  # lookup + equipment + events + clock, with headroom; constant in N


class Seeded:
    def __init__(self, engine: AsyncEngine, store: SqlEventStore, prefix: str) -> None:
        self.engine, self.store, self.prefix = engine, store, prefix
        self.statements = 0
        self.sql: list[str] = []


@pytest.fixture
async def seeded() -> AsyncIterator[Seeded]:
    settings = LogisticsSettings()  # pyright: ignore[reportCallIssue]
    engine = create_engine(
        deployed.checked_url(settings.database_url, "logistics-mock", "LOGISTICS_DATABASE_URL")
    )
    store = SqlEventStore(make_session_factory(engine))
    prefix = f"T-BND-{uuid.uuid4().hex[:8]}"
    ships = [
        shipment(
            ref=f"{prefix}-S{i}",
            bl_number=f"{prefix}-BL{i}",
            carrier_booking_ref=f"{prefix}-BK{i // 2}",  # pairs share a booking
        )
        for i in range(N)
    ]
    try:
        await store.upsert_shipments(ships)
        await store.upsert_equipment(
            [
                equipment(
                    ref=f"{prefix}-Q{i}",
                    shipment_ref=f"{prefix}-S{i}",
                    container_number=f"TB{i:05d}{prefix[-2:].upper()}"[:11],
                )
                for i in range(N)
            ]
        )
        await store.upsert_events(
            [
                sim_event(
                    f"{prefix}-E{i}",
                    "EQUIPMENT",
                    "ACT",
                    "LOAD",
                    T0 + timedelta(minutes=i),
                    empty="LADEN",
                    equipment_ref=f"{prefix}-Q{i}",
                    shipment_ref=f"{prefix}-S{i}",
                )
                for i in range(N)
            ]
        )
        s = Seeded(engine, store, prefix)

        @event.listens_for(engine.sync_engine, "before_cursor_execute")
        def _count(_c: Any, _cur: Any, statement: str, *_a: Any) -> None:  # pyright: ignore[reportUnusedFunction]
            s.statements += 1
            s.sql.append(statement)

        yield s
    finally:
        like = f"{prefix}%"
        async with engine.begin() as conn:
            for stmt in (
                "DELETE FROM logistics.event WHERE ref LIKE :p",
                "DELETE FROM logistics.equipment WHERE ref LIKE :p",
                "DELETE FROM logistics.shipment WHERE ref LIKE :p",
            ):
                await conn.execute(text(stmt), {"p": like})
        await engine.dispose()


async def _get(s: Seeded, **params: str) -> list[dict[str, Any]]:
    app = create_app(
        store=s.store,
        settings=LogisticsSettings(),  # pyright: ignore[reportCallIssue]
    )
    s.statements = 0
    s.sql.clear()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://logistics"
    ) as c:
        r = await c.get("/v2/events", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _assert_no_unbounded_shipment_read(s: Seeded) -> None:
    """One statement can still read every row: no SELECT may touch shipment without a WHERE."""
    for sql in s.sql:
        flat = " ".join(sql.split()).upper()
        if "FROM LOGISTICS.SHIPMENT" in flat and "SELECT" in flat:
            assert " WHERE " in flat, sql


async def test_filtered_by_bl_issues_a_constant_number_of_statements(seeded: Seeded) -> None:
    body = await _get(seeded, transportDocumentReference=f"{seeded.prefix}-BL7")
    assert [e["eventID"] for e in body] == [f"{seeded.prefix}-E7"]
    assert 0 < seeded.statements <= MAX_STATEMENTS, seeded.statements
    _assert_no_unbounded_shipment_read(seeded)


async def test_filtered_by_booking_issues_a_constant_number_of_statements(
    seeded: Seeded,
) -> None:
    body = await _get(seeded, carrierBookingReference=f"{seeded.prefix}-BK3")
    assert {e["eventID"] for e in body} == {f"{seeded.prefix}-E6", f"{seeded.prefix}-E7"}
    assert 0 < seeded.statements <= MAX_STATEMENTS, seeded.statements
    _assert_no_unbounded_shipment_read(seeded)


async def test_filtered_by_equipment_issues_a_constant_number_of_statements(
    seeded: Seeded,
) -> None:
    container = (await seeded.store.list_equipment(f"{seeded.prefix}-S9"))[0].container_number
    body = await _get(seeded, equipmentReference=container)
    assert f"{seeded.prefix}-E9" in {e["eventID"] for e in body}
    assert 0 < seeded.statements <= MAX_STATEMENTS, seeded.statements
    _assert_no_unbounded_shipment_read(seeded)


async def test_new_lookups_match_filtering_list_shipments(seeded: Seeded) -> None:
    store = seeded.store
    everything = await store.list_shipments()
    booking = f"{seeded.prefix}-BK5"
    expect = [s for s in everything if s.carrier_booking_ref == booking]
    assert len(expect) == 2
    assert await store.get_shipments_by_booking_ref(booking) == expect  # pyright: ignore[reportAttributeAccessIssue]
    assert await store.get_shipments_by_booking_ref("T-BND-NOPE") == []  # pyright: ignore[reportAttributeAccessIssue]
    refs = {f"{seeded.prefix}-S1", f"{seeded.prefix}-S2", "T-BND-MISSING"}
    expect_refs = [s for s in everything if s.ref in refs]
    assert await store.get_shipments_by_refs(refs) == expect_refs  # pyright: ignore[reportAttributeAccessIssue]
    assert await store.get_shipments_by_refs([]) == []  # pyright: ignore[reportAttributeAccessIssue]
