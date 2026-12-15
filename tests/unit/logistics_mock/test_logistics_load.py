"""logistics_mock.load: seed JSONL loader (idempotent upsert; sets the clock once).

Assumed: `await load_dir(store, path)`; CLI is `python -m logistics_mock.load <dir>`."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from logistics_mock.app import create_app
from logistics_mock.config import LogisticsSettings
from logistics_mock.load import load_dir
from logistics_mock.store import InMemoryEventStore

from fakes.logistics_builders import BL, SHP

FILES = ("shipments.jsonl", "equipment.jsonl", "events.jsonl")
LAST_ACT = datetime(2026, 11, 20, 8, tzinfo=UTC)


@pytest.fixture
def seed(erp_seed_dir: Path, tmp_path: Path) -> Path:
    for f in FILES:
        shutil.copy(erp_seed_dir / f, tmp_path / f)
    return tmp_path


async def test_load_populates_store_and_sets_clock(seed: Path) -> None:
    store = InMemoryEventStore()
    await load_dir(store, seed)
    ship = await store.get_shipment_by_bl(BL)
    assert ship is not None
    assert ship.ref == SHP
    assert [e.container_number for e in await store.list_equipment(SHP)] == ["MSKU1234567"]
    events = await store.list_events()
    assert len(events) == 2
    assert await store.get_clock() == LAST_ACT
    for e in events:
        assert e.shipment_ref == SHP
        if e.classifier == "ACT":
            assert e.event_created_datetime == e.event_datetime
        else:
            assert e.event_created_datetime <= e.event_datetime
    load = next(e for e in events if e.code == "LOAD")
    assert load.equipment_ref == "EQ-1"
    assert load.empty_indicator == "LADEN"


async def test_load_twice_changes_nothing(seed: Path) -> None:
    store = InMemoryEventStore()
    await load_dir(store, seed)
    before = (
        await store.list_shipments(),
        await store.list_equipment(SHP),
        await store.list_events(),
        await store.get_clock(),
    )
    await load_dir(store, seed)
    after = (
        await store.list_shipments(),
        await store.list_equipment(SHP),
        await store.list_events(),
        await store.get_clock(),
    )
    assert sorted(map(repr, before[2])) == sorted(map(repr, after[2]))
    assert len(before[0]) == len(after[0]) == 1
    assert len(before[1]) == len(after[1]) == 1
    assert before[3] == after[3]


async def test_reload_updates_changed_rows_by_ref(seed: Path) -> None:
    store = InMemoryEventStore()
    await load_dir(store, seed)
    p = seed / "shipments.jsonl"
    p.write_text(p.read_text().replace("MAERSK EDINBURGH", "EVER ACE"))
    await load_dir(store, seed)
    got = await store.get_shipment_by_bl(BL)
    assert got is not None
    assert got.vessel == "EVER ACE"
    assert len(await store.list_shipments()) == 1


async def test_existing_clock_is_kept(seed: Path) -> None:
    store = InMemoryEventStore()
    early = datetime(2026, 11, 19, tzinfo=UTC)
    await store.set_clock(early)
    await load_dir(store, seed)
    assert await store.get_clock() == early


async def test_loaded_data_is_served_by_the_api(seed: Path) -> None:
    store = InMemoryEventStore()
    await load_dir(store, seed)
    app = create_app(
        store=store,
        settings=LogisticsSettings(  # pyright: ignore[reportCallIssue]
            database_url="postgresql+asyncpg://logistics:x@localhost/harborline",  # pyright: ignore[reportArgumentType]
            environment="dev",
        ),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://logistics"
    ) as c:
        r = await c.get("/v2/events", params={"transportDocumentReference": BL})
        codes = [
            e.get("equipmentEventTypeCode") or e.get("transportEventTypeCode") for e in r.json()
        ]
        assert codes == ["LOAD", "DEPA"]
        assert datetime.fromisoformat(r.json()[0]["eventDateTime"]) == datetime(
            2026, 11, 19, 10, tzinfo=UTC
        )
