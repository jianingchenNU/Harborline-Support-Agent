"""UTC helpers and the business-hours calendar used for SLAs (spec A3, risks B6)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from common.config import Settings


def utcnow() -> datetime:
    return datetime.now(UTC)


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("naive datetime; timestamps must be timezone-aware")
    return dt.astimezone(UTC)


@dataclass(frozen=True)
class BusinessCalendar:
    """Business-hours calendar for SLAs (spec A3, FR-SLA-01, FR-HITL-06).

    Rules:
    - Business time is [start, end) on workdays that are not holidays; `end` itself is not
      business time.
    - A start at or after `end` (or on a non-business day/holiday) rolls to the next business
      day's `start`.
    - A deadline landing exactly at `end` stays at `end` (it does not roll to the next day).
    - Adding 0 hours returns the normalized start (so `add(t, 0)` is idempotent).

    Consequence: a deadline that landed exactly at `end` is NOT a fixed point of
    `add(x, 0)` (that rolls it to the next day's `start`). Never re-normalize a stored
    deadline with `add_business_hours(deadline, 0)`.
    """

    tz: str = "Asia/Shanghai"
    start: dtime = dtime(9)
    end: dtime = dtime(18)
    workdays: frozenset[int] = frozenset({0, 1, 2, 3, 4})
    holidays: frozenset[date] = field(default_factory=frozenset[date])

    @property
    def _zone(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    def _is_workday(self, d: date) -> bool:
        return d.weekday() in self.workdays and d not in self.holidays

    def _open(self, d: date) -> datetime:
        return datetime.combine(d, self.start, tzinfo=self._zone)

    def _close(self, d: date) -> datetime:
        return datetime.combine(d, self.end, tzinfo=self._zone)

    def _next_workday(self, d: date) -> date:
        d += timedelta(days=1)
        for _ in range(3660):
            if self._is_workday(d):
                return d
            d += timedelta(days=1)
        raise ValueError("no business day within 10 years; check workdays/holidays")

    def is_business_time(self, dt: datetime) -> bool:
        """True if `dt` (aware) falls in [start, end) on a business day."""
        local = ensure_utc(dt).astimezone(self._zone)
        d = local.date()
        return self._is_workday(d) and self._open(d) <= local < self._close(d)

    def _roll_forward(self, local: datetime) -> datetime:
        """Earliest business instant >= local (the close instant itself is not business)."""
        d = local.date()
        if self._is_workday(d):
            if local < self._open(d):
                return self._open(d)
            if local < self._close(d):
                return local
        return self._open(self._next_workday(d))

    def add_business_hours(self, start: datetime, delta: timedelta) -> datetime:
        """Deadline `delta` business time after `start` (aware UTC result; see class rules)."""
        if delta < timedelta(0):
            raise ValueError("delta must be >= 0")
        cur = self._roll_forward(ensure_utc(start).astimezone(self._zone))
        remaining = delta
        while True:
            available = self._close(cur.date()) - cur
            if remaining <= available:
                return (cur + remaining).astimezone(UTC)
            remaining -= available
            cur = self._open(self._next_workday(cur.date()))

    def business_time_between(self, a: datetime, b: datetime) -> timedelta:
        """Business time elapsed in [a, b]; requires a <= b."""
        a_l = ensure_utc(a).astimezone(self._zone)
        b_l = ensure_utc(b).astimezone(self._zone)
        if a_l > b_l:
            raise ValueError("a must be <= b")
        total = timedelta(0)
        d = a_l.date()
        while d <= b_l.date():
            if self._is_workday(d):
                lo = max(a_l, self._open(d))
                hi = min(b_l, self._close(d))
                if hi > lo:
                    total += hi - lo
            d += timedelta(days=1)
        return total


def calendar_from_settings(settings: Settings) -> BusinessCalendar:
    """The SLA calendar of this deployment: `BUSINESS_TZ` with the default hours and workdays.
    With the default settings it equals `BusinessCalendar()`."""
    return BusinessCalendar(tz=settings.business_tz)


__all__ = ["BusinessCalendar", "calendar_from_settings", "ensure_utc", "utcnow"]
