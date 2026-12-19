"""EventStore: the repository port of the logistics mock, in memory (tests) and in Postgres.

Upserts are keyed by `ref` (idempotent seed loading). The clock is unset (None) until set."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Protocol

from logistics_mock.db import EquipmentRow, EventRow, ShipmentRow, SimClockRow
from logistics_mock.models import Equipment, Shipment, SimEvent
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# asyncpg allows at most 32,767 bind parameters per statement; 1,000 rows x ≤11 columns.
_CHUNK = 1000


class UnknownReferenceError(ValueError):
    """An equipment/event row points at a shipment or equipment ref that is not loaded."""


class EventStore(Protocol):
    async def upsert_shipments(self, shipments: Sequence[Shipment]) -> None: ...
    async def upsert_equipment(self, equipment: Sequence[Equipment]) -> None: ...
    async def upsert_events(self, events: Sequence[SimEvent]) -> None: ...
    async def list_shipments(self) -> list[Shipment]: ...
    async def get_shipment_by_bl(self, bl_number: str) -> Shipment | None: ...
    async def get_shipments_by_booking_ref(self, booking_ref: str) -> list[Shipment]: ...
    async def get_shipments_by_refs(self, refs: Iterable[str]) -> list[Shipment]: ...
    async def list_equipment(self, shipment_ref: str) -> list[Equipment]: ...
    async def find_equipment(self, container_number: str) -> list[Equipment]: ...
    async def list_events(self, shipment_refs: Iterable[str] | None = None) -> list[SimEvent]: ...
    async def get_clock(self) -> datetime | None: ...
    async def set_clock(self, now: datetime) -> None: ...


class InMemoryEventStore:
    """Dict-backed EventStore (unit tests, ASGI round trips)."""

    def __init__(self) -> None:
        self._shipments: dict[str, Shipment] = {}
        self._equipment: dict[str, Equipment] = {}
        self._events: dict[str, SimEvent] = {}
        self._clock: datetime | None = None

    async def upsert_shipments(self, shipments: Sequence[Shipment]) -> None:
        for s in shipments:
            self._shipments[s.ref] = s

    async def upsert_equipment(self, equipment: Sequence[Equipment]) -> None:
        for e in equipment:
            self._equipment[e.ref] = e

    async def upsert_events(self, events: Sequence[SimEvent]) -> None:
        for e in events:
            self._events[e.ref] = e

    async def list_shipments(self) -> list[Shipment]:
        return sorted(self._shipments.values(), key=lambda s: s.ref)

    async def get_shipment_by_bl(self, bl_number: str) -> Shipment | None:
        return next((s for s in self._shipments.values() if s.bl_number == bl_number), None)

    async def get_shipments_by_booking_ref(self, booking_ref: str) -> list[Shipment]:
        found = [s for s in self._shipments.values() if s.carrier_booking_ref == booking_ref]
        return sorted(found, key=lambda s: s.ref)

    async def get_shipments_by_refs(self, refs: Iterable[str]) -> list[Shipment]:
        found = [self._shipments[r] for r in set(refs) if r in self._shipments]
        return sorted(found, key=lambda s: s.ref)

    async def list_equipment(self, shipment_ref: str) -> list[Equipment]:
        found = [e for e in self._equipment.values() if e.shipment_ref == shipment_ref]
        return sorted(found, key=lambda e: e.ref)

    async def find_equipment(self, container_number: str) -> list[Equipment]:
        found = [e for e in self._equipment.values() if e.container_number == container_number]
        return sorted(found, key=lambda e: e.ref)

    async def list_events(self, shipment_refs: Iterable[str] | None = None) -> list[SimEvent]:
        events = list(self._events.values())
        if shipment_refs is not None:
            wanted = set(shipment_refs)
            events = [e for e in events if e.shipment_ref in wanted]
        return sorted(events, key=lambda e: (e.event_datetime, e.event_created_datetime, e.ref))

    async def get_clock(self) -> datetime | None:
        return self._clock

    async def set_clock(self, now: datetime) -> None:
        self._clock = now


def _shipment(row: ShipmentRow) -> Shipment:
    return Shipment(
        ref=row.ref,
        order_ref=row.order_ref,
        bl_number=row.bl_number,
        carrier_booking_ref=row.carrier_booking_ref,
        carrier=row.carrier,
        mode=row.mode,  # pyright: ignore[reportArgumentType]  # validated by the model
        pol=row.pol,
        pod=row.pod,
        vessel=row.vessel,
        voyage=row.voyage,
        delayed=row.delayed,
    )


def _equipment(row: EquipmentRow, shipment_ref: str) -> Equipment:
    return Equipment(
        ref=row.ref,
        shipment_ref=shipment_ref,
        container_number=row.container_number,
        iso_equipment_code=row.iso_equipment_code,  # pyright: ignore[reportArgumentType]
    )


class SqlEventStore:
    """EventStore over schema `logistics` (SQLAlchemy async, Postgres upserts)."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    async def _ids(
        self, session: AsyncSession, row: type[ShipmentRow] | type[EquipmentRow], refs: set[str]
    ) -> dict[str, int]:
        if not refs:
            return {}
        result = await session.execute(select(row.ref, row.id).where(row.ref.in_(refs)))
        ids = {ref: id_ for ref, id_ in result.tuples()}
        missing = refs - ids.keys()
        if missing:
            raise UnknownReferenceError(f"unknown {row.__tablename__} refs: {sorted(missing)}")
        return ids

    async def upsert_shipments(self, shipments: Sequence[Shipment]) -> None:
        if not shipments:
            return
        rows = [s.model_dump() for s in {s.ref: s for s in shipments}.values()]
        async with self._sessions.begin() as session:
            for start in range(0, len(rows), _CHUNK):  # stay below the bind-parameter limit
                chunk = rows[start : start + _CHUNK]
                stmt = insert(ShipmentRow).values(chunk)
                cols = [c for c in chunk[0] if c != "ref"]
                stmt = stmt.on_conflict_do_update(
                    index_elements=[ShipmentRow.ref], set_={c: stmt.excluded[c] for c in cols}
                )
                await session.execute(stmt)

    async def upsert_equipment(self, equipment: Sequence[Equipment]) -> None:
        if not equipment:
            return
        async with self._sessions.begin() as session:
            ship_ids = await self._ids(session, ShipmentRow, {e.shipment_ref for e in equipment})
            rows = [
                {
                    "ref": e.ref,
                    "shipment_id": ship_ids[e.shipment_ref],
                    "container_number": e.container_number,
                    "iso_equipment_code": e.iso_equipment_code,
                }
                for e in {e.ref: e for e in equipment}.values()
            ]
            for start in range(0, len(rows), _CHUNK):
                chunk = rows[start : start + _CHUNK]
                stmt = insert(EquipmentRow).values(chunk)
                cols = [c for c in chunk[0] if c != "ref"]
                stmt = stmt.on_conflict_do_update(
                    index_elements=[EquipmentRow.ref], set_={c: stmt.excluded[c] for c in cols}
                )
                await session.execute(stmt)

    async def upsert_events(self, events: Sequence[SimEvent]) -> None:
        if not events:
            return
        # Last write wins for duplicate refs within one batch (ON CONFLICT cannot hit a row twice).
        latest = list({e.ref: e for e in events}.values())
        async with self._sessions.begin() as session:
            ship_ids = await self._ids(session, ShipmentRow, {e.shipment_ref for e in latest})
            eq_ids = await self._ids(
                session, EquipmentRow, {e.equipment_ref for e in latest if e.equipment_ref}
            )
            rows = [
                {
                    "ref": e.ref,
                    "shipment_id": ship_ids[e.shipment_ref],
                    "equipment_id": eq_ids[e.equipment_ref] if e.equipment_ref else None,
                    "event_type": e.event_type,
                    "classifier": e.classifier,
                    "code": e.code,
                    "event_datetime": e.event_datetime,
                    "event_created_datetime": e.event_created_datetime,
                    "location": e.location,
                    "empty_indicator": e.empty_indicator,
                }
                for e in latest
            ]
            for start in range(0, len(rows), _CHUNK):  # stay below the bind-parameter limit
                chunk = rows[start : start + _CHUNK]
                stmt = insert(EventRow).values(chunk)
                cols = [c for c in chunk[0] if c != "ref"]
                stmt = stmt.on_conflict_do_update(
                    index_elements=[EventRow.ref], set_={c: stmt.excluded[c] for c in cols}
                )
                await session.execute(stmt)

    async def list_shipments(self) -> list[Shipment]:
        async with self._sessions() as session:
            rows = await session.scalars(select(ShipmentRow).order_by(ShipmentRow.ref))
            return [_shipment(r) for r in rows]

    async def get_shipment_by_bl(self, bl_number: str) -> Shipment | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(ShipmentRow).where(ShipmentRow.bl_number == bl_number)
            )
            return None if row is None else _shipment(row)

    async def get_shipments_by_booking_ref(self, booking_ref: str) -> list[Shipment]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(ShipmentRow)
                .where(ShipmentRow.carrier_booking_ref == booking_ref)
                .order_by(ShipmentRow.ref)
            )
            return [_shipment(r) for r in rows]

    async def get_shipments_by_refs(self, refs: Iterable[str]) -> list[Shipment]:
        wanted = set(refs)
        if not wanted:
            return []
        async with self._sessions() as session:
            rows = await session.scalars(
                select(ShipmentRow).where(ShipmentRow.ref.in_(wanted)).order_by(ShipmentRow.ref)
            )
            return [_shipment(r) for r in rows]

    async def list_equipment(self, shipment_ref: str) -> list[Equipment]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(EquipmentRow)
                .join(ShipmentRow, EquipmentRow.shipment_id == ShipmentRow.id)
                .where(ShipmentRow.ref == shipment_ref)
                .order_by(EquipmentRow.ref)
            )
            return [_equipment(r, shipment_ref) for r in rows]

    async def find_equipment(self, container_number: str) -> list[Equipment]:
        async with self._sessions() as session:
            result = await session.execute(
                select(EquipmentRow, ShipmentRow.ref)
                .join(ShipmentRow, EquipmentRow.shipment_id == ShipmentRow.id)
                .where(EquipmentRow.container_number == container_number)
                .order_by(EquipmentRow.ref)
            )
            return [_equipment(row, ship_ref) for row, ship_ref in result.tuples()]

    async def list_events(self, shipment_refs: Iterable[str] | None = None) -> list[SimEvent]:
        stmt = (
            select(EventRow, ShipmentRow.ref, EquipmentRow.ref)
            .join(ShipmentRow, EventRow.shipment_id == ShipmentRow.id)
            .outerjoin(EquipmentRow, EventRow.equipment_id == EquipmentRow.id)
            .order_by(EventRow.event_datetime, EventRow.event_created_datetime, EventRow.ref)
        )
        if shipment_refs is not None:
            stmt = stmt.where(ShipmentRow.ref.in_(set(shipment_refs)))
        async with self._sessions() as session:
            result = await session.execute(stmt)
            return [
                SimEvent(
                    ref=row.ref,
                    shipment_ref=ship_ref,
                    equipment_ref=eq_ref,
                    event_type=row.event_type,  # pyright: ignore[reportArgumentType]
                    classifier=row.classifier,  # pyright: ignore[reportArgumentType]
                    code=row.code,
                    event_datetime=row.event_datetime,
                    event_created_datetime=row.event_created_datetime,
                    location=row.location,
                    empty_indicator=row.empty_indicator,  # pyright: ignore[reportArgumentType]
                )
                for row, ship_ref, eq_ref in result.tuples()
            ]

    async def get_clock(self) -> datetime | None:
        async with self._sessions() as session:
            return await session.scalar(select(SimClockRow.now).where(SimClockRow.id == 1))

    async def set_clock(self, now: datetime) -> None:
        stmt = insert(SimClockRow).values(id=1, now=now)
        stmt = stmt.on_conflict_do_update(index_elements=[SimClockRow.id], set_={"now": now})
        async with self._sessions.begin() as session:
            await session.execute(stmt)


__all__ = ["EventStore", "InMemoryEventStore", "SqlEventStore", "UnknownReferenceError"]
