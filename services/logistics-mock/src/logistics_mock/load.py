"""Seed loader: `python -m logistics_mock.load <dir>` (shipments/equipment/events JSONL).

Idempotent (upsert by ref). Seed events (`erp_gateway.seed.Event`) have no creation time, so
`event_created_datetime` is derived:
- ACT: the event time;
- PLN: when the plan was made, i.e. the shipment's earliest event time;
- EST: when the delay became known, i.e. the shipment's departure (DEPA) time, but never before
  the plan nor after the estimate itself.
The clock is set only if it is unset: to the latest ACT event time, else to `start` (CLI:
`LOGISTICS_SIM_START`), else it stays unset."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from logistics_mock.config import get_settings
from logistics_mock.models import SimEvent
from logistics_mock.store import EventStore, SqlEventStore
from pydantic import BaseModel

from common.db import create_engine, make_session_factory
from erp_gateway.seed import Equipment, Event, Shipment


def _read[M: BaseModel](path: Path, model: type[M]) -> list[M]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as fh:
        return [model.model_validate_json(line) for line in fh if line.strip()]


def to_sim_events(events: Sequence[Event]) -> list[SimEvent]:
    planned_at: dict[str, datetime] = {}
    departure: dict[str, datetime] = {}
    for e in events:
        first = planned_at.get(e.shipment_ref)
        planned_at[e.shipment_ref] = (
            e.event_datetime if first is None else min(first, e.event_datetime)
        )
        if e.code == "DEPA" and e.classifier in ("PLN", "ACT"):
            dep = departure.get(e.shipment_ref)
            departure[e.shipment_ref] = (
                e.event_datetime if dep is None else min(dep, e.event_datetime)
            )

    out: list[SimEvent] = []
    for e in events:
        plan = planned_at[e.shipment_ref]
        if e.classifier == "ACT":
            created = e.event_datetime
        elif e.classifier == "PLN":
            created = plan
        else:
            known = departure.get(e.shipment_ref, plan)
            created = max(plan, min(known, e.event_datetime))
        out.append(
            SimEvent(
                ref=e.ref,
                shipment_ref=e.shipment_ref,
                equipment_ref=e.equipment_ref,
                event_type=e.event_type,
                classifier=e.classifier,
                code=e.code,
                event_datetime=e.event_datetime,
                event_created_datetime=created,
                location=e.location,
                empty_indicator=e.empty_indicator,
            )
        )
    return out


async def load_dir(
    store: EventStore, path: Path, *, start: datetime | None = None
) -> dict[str, int]:
    shipments = _read(path / "shipments.jsonl", Shipment)
    equipment = _read(path / "equipment.jsonl", Equipment)
    events = to_sim_events(_read(path / "events.jsonl", Event))
    await store.upsert_shipments(shipments)
    await store.upsert_equipment(equipment)
    await store.upsert_events(events)
    if await store.get_clock() is None:
        acts = [e.event_datetime for e in events if e.classifier == "ACT"]
        clock = max(acts) if acts else start
        if clock is not None:
            await store.set_clock(clock)
    return {"shipments": len(shipments), "equipment": len(equipment), "events": len(events)}


async def _main(path: Path) -> None:
    settings = get_settings()
    engine = create_engine(settings.database_url.get_secret_value())
    try:
        store = SqlEventStore(make_session_factory(engine))
        counts = await load_dir(store, path, start=settings.sim_start)
        clock = await store.get_clock()
    finally:
        await engine.dispose()
    print(json.dumps({**counts, "clock": clock.isoformat() if clock else None}))


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1 or not Path(args[0]).is_dir():
        print("usage: python -m logistics_mock.load <dir>", file=sys.stderr)
        return 2
    asyncio.run(_main(Path(args[0])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["load_dir", "main", "to_sim_events"]
