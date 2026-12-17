import importlib
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from common.time import BusinessCalendar, ensure_utc, utcnow

SH = ZoneInfo("Asia/Shanghai")


def sh(y: int, m: int, d: int, hh: int = 0, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=SH)


# 2026-01-05 is a Monday.
MON = (2026, 1, 5)
FRI = (2026, 1, 9)
SAT = (2026, 1, 10)
NEXT_MON = (2026, 1, 12)


def test_utcnow_aware_utc() -> None:
    now = utcnow()
    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(0)
    assert abs(datetime.now(UTC) - now) < timedelta(seconds=5)


def test_ensure_utc_naive() -> None:
    with pytest.raises(ValueError, match=r".*"):
        ensure_utc(datetime(2026, 1, 1))  # noqa: DTZ001


def test_ensure_utc_converts() -> None:
    out = ensure_utc(sh(2026, 1, 5, 9))
    assert out == datetime(2026, 1, 5, 1, tzinfo=UTC)
    assert out.utcoffset() == timedelta(0)


def test_ensure_utc_idempotent() -> None:
    d = datetime(2026, 1, 5, 1, tzinfo=UTC)
    assert ensure_utc(d) == d


def test_default_calendar() -> None:
    cal = BusinessCalendar()
    assert cal.tz == "Asia/Shanghai"
    assert cal.start == time(9)
    assert cal.end == time(18)
    assert cal.workdays == frozenset({0, 1, 2, 3, 4})
    assert cal.holidays == frozenset()


@pytest.mark.parametrize(
    ("dt", "expected"),
    [
        (sh(*MON, 9, 0), True),
        (sh(*MON, 12, 30), True),
        (sh(*MON, 17, 59), True),
        (sh(*MON, 18, 0), False),
        (sh(*MON, 8, 59), False),
        (sh(*SAT, 10), False),
        (sh(2026, 1, 11, 10), False),
    ],
)
def test_is_business_time(dt: datetime, expected: bool) -> None:
    assert BusinessCalendar().is_business_time(dt) is expected


def test_is_business_time_other_tz_input() -> None:
    # 01:00 UTC == 09:00 Shanghai
    assert BusinessCalendar().is_business_time(datetime(2026, 1, 5, 1, tzinfo=UTC))
    assert not BusinessCalendar().is_business_time(datetime(2026, 1, 5, 0, tzinfo=UTC))


def test_is_business_time_naive_rejected() -> None:
    with pytest.raises(ValueError, match=r".*"):
        BusinessCalendar().is_business_time(datetime(2026, 1, 5, 10))  # noqa: DTZ001


def test_holiday_not_business() -> None:
    cal = BusinessCalendar(holidays=frozenset({date(*MON)}))
    assert not cal.is_business_time(sh(*MON, 10))


def test_add_fri_to_mon() -> None:
    res = BusinessCalendar().add_business_hours(sh(*FRI, 17), timedelta(hours=2))
    assert res.utcoffset() == timedelta(0)
    assert res == sh(*NEXT_MON, 10)
    assert res.astimezone(SH).hour == 10


def test_add_within_day() -> None:
    res = BusinessCalendar().add_business_hours(sh(*MON, 10), timedelta(hours=3))
    assert res == sh(*MON, 13)


def test_add_zero_in_hours() -> None:
    start = sh(*MON, 10)
    assert BusinessCalendar().add_business_hours(start, timedelta(0)) == start


def test_add_ends_exactly_at_close() -> None:
    res = BusinessCalendar().add_business_hours(sh(*MON, 10), timedelta(hours=8))
    assert res == sh(*MON, 18)


def test_add_saturday_start() -> None:
    res = BusinessCalendar().add_business_hours(sh(*SAT, 12), timedelta(hours=1))
    assert res == sh(*NEXT_MON, 10)


def test_add_before_open_rolls_to_open() -> None:
    res = BusinessCalendar().add_business_hours(sh(*MON, 7), timedelta(hours=1))
    assert res == sh(*MON, 10)


def test_add_after_close_rolls_to_next_day() -> None:
    res = BusinessCalendar().add_business_hours(sh(*MON, 20), timedelta(hours=1))
    assert res == sh(2026, 1, 6, 10)


def test_add_holiday_monday_skipped() -> None:
    cal = BusinessCalendar(holidays=frozenset({date(*NEXT_MON)}))
    res = cal.add_business_hours(sh(*FRI, 17), timedelta(hours=2))
    assert res == sh(2026, 1, 13, 10)


def test_add_multi_day() -> None:
    # 9 h Monday + 9 h Tuesday; ending exactly at close stays at close (see test above).
    res = BusinessCalendar().add_business_hours(sh(*MON, 9), timedelta(hours=18))
    assert res == sh(2026, 1, 6, 18)


def test_add_negative_delta() -> None:
    with pytest.raises(ValueError, match=r".*"):
        BusinessCalendar().add_business_hours(sh(*MON, 10), timedelta(hours=-1))


def test_add_naive_start() -> None:
    with pytest.raises(ValueError, match=r".*"):
        BusinessCalendar().add_business_hours(
            datetime(2026, 1, 5, 10),  # noqa: DTZ001
            timedelta(hours=1),
        )


def test_between_same_day() -> None:
    d = BusinessCalendar().business_time_between(sh(*MON, 10), sh(*MON, 15))
    assert d == timedelta(hours=5)


def test_between_over_weekend() -> None:
    d = BusinessCalendar().business_time_between(sh(*FRI, 17), sh(*NEXT_MON, 10))
    assert d == timedelta(hours=2)


def test_between_skips_holiday() -> None:
    cal = BusinessCalendar(holidays=frozenset({date(*NEXT_MON)}))
    assert cal.business_time_between(sh(*FRI, 17), sh(2026, 1, 13, 10)) == timedelta(hours=2)


def test_between_weekend_only_zero() -> None:
    d = BusinessCalendar().business_time_between(sh(*SAT, 9), sh(2026, 1, 11, 18))
    assert d == timedelta(0)


def test_between_equal() -> None:
    t = sh(*MON, 10)
    assert BusinessCalendar().business_time_between(t, t) == timedelta(0)


def test_between_reversed() -> None:
    with pytest.raises(ValueError, match=r".*"):
        BusinessCalendar().business_time_between(sh(*MON, 15), sh(*MON, 10))


def test_between_mixed_tz() -> None:
    a = datetime(2026, 1, 5, 2, tzinfo=UTC)  # 10:00 SH
    b = sh(*MON, 12)
    assert BusinessCalendar().business_time_between(a, b) == timedelta(hours=2)


# Property tests: starts within business time (whole minutes over a few weeks).
business_starts = st.builds(
    lambda day, minute: datetime(2026, 1, 5, 9, tzinfo=SH) + timedelta(days=day, minutes=minute),
    st.integers(0, 27),
    st.integers(0, 9 * 60 - 1),
)
deltas = st.integers(0, 60 * 100).map(lambda m: timedelta(minutes=m))


@given(business_starts, deltas)
def test_prop_between_add_roundtrip(s: datetime, d: timedelta) -> None:
    cal = BusinessCalendar()
    assume(cal.is_business_time(s))
    assert cal.business_time_between(s, cal.add_business_hours(s, d)) == d


@given(business_starts, deltas, deltas)
def test_prop_add_monotone(s: datetime, d1: timedelta, d2: timedelta) -> None:
    cal = BusinessCalendar()
    assume(cal.is_business_time(s))
    lo, hi = sorted((d1, d2))
    assert cal.add_business_hours(s, lo) <= cal.add_business_hours(s, hi)


@given(business_starts, deltas)
def test_prop_add_result_utc_and_after(s: datetime, d: timedelta) -> None:
    res = BusinessCalendar().add_business_hours(s, d)
    assert res.utcoffset() == timedelta(0)
    assert res >= s


# --- M0.7: start normalisation rules -------------------------------------------------------
@pytest.mark.parametrize(
    ("start", "expected"),
    [
        (sh(*MON, 18), sh(2026, 1, 6, 9)),
        (sh(*MON, 20), sh(2026, 1, 6, 9)),
        (sh(*MON, 10), sh(*MON, 10)),
        (sh(*SAT, 12), sh(*NEXT_MON, 9)),
        (sh(*FRI, 18), sh(*NEXT_MON, 9)),
        (sh(*MON, 8), sh(*MON, 9)),
    ],
)
def test_add_zero_returns_normalized_start(start: datetime, expected: datetime) -> None:
    assert BusinessCalendar().add_business_hours(start, timedelta(0)) == expected


def test_start_on_holiday_rolls_to_next_business_day_open() -> None:
    cal = BusinessCalendar(holidays=frozenset({date(*MON)}))
    assert cal.add_business_hours(sh(*MON, 10), timedelta(0)) == sh(2026, 1, 6, 9)


def test_end_exactly_at_close_stays_at_close() -> None:
    res = BusinessCalendar().add_business_hours(sh(*MON, 9), timedelta(hours=9))
    assert res == sh(*MON, 18)


@given(st.integers(0, 60 * 24 * 40).map(lambda m: sh(2026, 1, 5) + timedelta(minutes=m)))
def test_prop_add_zero_idempotent(s: datetime) -> None:
    cal = BusinessCalendar()
    once = cal.add_business_hours(s, timedelta(0))
    assert cal.add_business_hours(once, timedelta(0)) == once


# --- M3 gate round 1: the calendar comes from the settings ---------------------------------------
def _settings(**over: object) -> Any:
    from common.config import Settings

    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
        **over,  # pyright: ignore[reportArgumentType]
    )


def test_calendar_from_settings_honours_business_tz() -> None:
    common_time: Any = importlib.import_module("common.time")

    cal = common_time.calendar_from_settings(_settings(business_tz="Europe/Copenhagen"))
    assert isinstance(cal, BusinessCalendar)
    assert cal.tz == "Europe/Copenhagen"
    noon_utc = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)  # 13:00 in Copenhagen
    assert cal.is_business_time(noon_utc)
    assert not common_time.calendar_from_settings(_settings()).is_business_time(
        datetime(2026, 12, 16, 12, 0, tzinfo=UTC)  # 20:00 in the default Asia/Shanghai
    )


def test_calendar_from_settings_default_is_the_default_calendar() -> None:
    common_time: Any = importlib.import_module("common.time")

    assert common_time.calendar_from_settings(_settings()) == BusinessCalendar()
