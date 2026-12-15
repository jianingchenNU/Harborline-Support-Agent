"""Simulation clock: planned milestones (PLN/EST) become ACT events as time passes.

Pure functions only (erp-integration.md §7). A milestone is one (shipment, equipment, event
type, code, location). Its planned time comes from the latest EST if there is one (the delay
case), else from the latest PLN. When the clock reaches that time and the milestone has no ACT
yet, an ACT event is created at that time with `event_created_datetime` equal to it.

Plan-order guard: an EST can push a milestone past later ones that were planned from the
original schedule (e.g. a delayed ARRI and a DISC planned a few hours after the PLN ARRI).
Within a shipment, milestones are taken in the order of their original plan, and a milestone
never happens before the one planned ahead of it, so ACT events always keep the plan order.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from logistics_mock.models import SimEvent

MilestoneKey = tuple[str, str | None, str, str, str]

ACT_REF_SUFFIX = ":ACT"


def milestone_key(e: SimEvent) -> MilestoneKey:
    return (e.shipment_ref, e.equipment_ref, e.event_type, e.code, e.location)


@dataclass
class _Milestone:
    pln: list[SimEvent] = field(default_factory=list[SimEvent])
    est: list[SimEvent] = field(default_factory=list[SimEvent])
    act: list[SimEvent] = field(default_factory=list[SimEvent])

    def _latest(self, events: list[SimEvent]) -> SimEvent | None:
        if not events:
            return None
        return max(events, key=lambda e: (e.event_created_datetime, e.event_datetime, e.ref))

    @property
    def plan(self) -> SimEvent | None:
        """The event that defines when the milestone is expected (latest EST, else PLN)."""
        return self._latest(self.est) or self._latest(self.pln)

    @property
    def base_time(self) -> datetime:
        """Position in the original plan (PLN time; EST/ACT time when there is no PLN)."""
        pln = self._latest(self.pln)
        if pln is not None:
            return pln.event_datetime
        plan = self.plan
        if plan is not None:
            return plan.event_datetime
        return min(e.event_datetime for e in self.act)


def _group(events: Iterable[SimEvent]) -> dict[MilestoneKey, _Milestone]:
    groups: dict[MilestoneKey, _Milestone] = {}
    for e in events:
        m = groups.setdefault(milestone_key(e), _Milestone())
        {"PLN": m.pln, "EST": m.est, "ACT": m.act}[e.classifier].append(e)
    return groups


def _ordered_by_shipment(
    groups: dict[MilestoneKey, _Milestone],
) -> dict[str, list[tuple[MilestoneKey, _Milestone]]]:
    by_shipment: dict[str, list[tuple[MilestoneKey, _Milestone]]] = {}
    for key, m in groups.items():
        by_shipment.setdefault(key[0], []).append((key, m))
    for items in by_shipment.values():
        items.sort(key=lambda kv: (kv[1].base_time, kv[0][1] or "", kv[0][2], kv[0][3]))
    return by_shipment


def advance(events: Sequence[SimEvent], *, now: datetime, to: datetime) -> list[SimEvent]:
    """New ACT events for every milestone due at or before `to` that has no ACT yet.

    `now` is the current simulation clock; `to` < `now` raises ValueError. Idempotent:
    advancing again to the same time (with the returned events added) returns []."""
    if to < now:
        raise ValueError(f"the simulation clock only moves forward ({to} < {now})")
    created: list[SimEvent] = []
    for items in _ordered_by_shipment(_group(events)).values():
        floor: datetime | None = None  # effective time of the milestone planned just before
        for _key, m in items:
            if m.act:
                happened = min(e.event_datetime for e in m.act)
                floor = happened if floor is None else max(floor, happened)
                continue
            plan = m.plan
            if plan is None:  # pragma: no cover - a group always holds at least one event
                continue
            at = plan.event_datetime if floor is None else max(plan.event_datetime, floor)
            floor = at
            if at > to:
                continue
            created.append(
                plan.model_copy(
                    update={
                        "ref": f"{plan.ref}{ACT_REF_SUFFIX}",
                        "classifier": "ACT",
                        "event_datetime": at,
                        "event_created_datetime": at,
                    }
                )
            )
    created.sort(key=lambda e: (e.event_datetime, e.ref))
    return created


__all__ = ["ACT_REF_SUFFIX", "MilestoneKey", "advance", "milestone_key"]
