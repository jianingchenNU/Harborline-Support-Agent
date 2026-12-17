"""The SLA uses the business calendar the graph is given (M3 gate round 1, MINOR): not a
hard-coded default. FR-SLA-01: critical 1 business hour. Same mail, FIXED_NOW = Wed 2026-12-16
12:00 UTC, three calendars."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest

from fakes.classify_env import classification_response
from fakes.eml import build_eml
from fakes.intake_env import IntakeEnv

pytestmark = pytest.mark.integration


async def _critical_due(env: IntakeEnv, mid: str, calendar: Any = None) -> datetime:
    r = await env.deliver(
        build_eml(message_id=f"<{mid}@nordhavn.example>", body="Where is PO NH-4471?\n")
    )
    assert r.status_code == 200, r.text
    ids = r.json()
    await env.process(
        ids["message_id"],
        classify=[classification_response(urgency="critical")],
        calendar=calendar,
    )
    ticket = await env.ticket(ids["ticket_id"])
    assert ticket.priority == "critical"
    assert ticket.sla_due_at is not None
    return ticket.sla_due_at


async def test_the_default_calendar_keeps_the_numbers_of_the_existing_sla_tests(
    intake: IntakeEnv,
) -> None:
    # Wed 20:00 CST is after close: next business hour starts Thu 09:00 CST, due 10:00 CST
    assert await _critical_due(intake, "cal-default") == datetime(2026, 12, 17, 2, 0, tzinfo=UTC)


async def test_another_timezone_gives_another_due_time(intake: IntakeEnv) -> None:
    from common.time import BusinessCalendar

    copenhagen = BusinessCalendar(tz="Europe/Copenhagen")  # 12:00 UTC = 13:00 CET, open
    assert await _critical_due(intake, "cal-cph", copenhagen) == datetime(
        2026, 12, 16, 13, 0, tzinfo=UTC
    )


async def test_a_holiday_on_the_next_business_day_moves_the_due_time(intake: IntakeEnv) -> None:
    from common.time import BusinessCalendar

    cal = BusinessCalendar(holidays=frozenset({date(2026, 12, 17)}))  # Thu is closed
    # Fri 09:00 CST + 1 h = Fri 10:00 CST = 02:00 UTC on the 18th
    assert await _critical_due(intake, "cal-holiday", cal) == datetime(
        2026, 12, 18, 2, 0, tzinfo=UTC
    )


async def test_the_reply_candidate_uses_the_same_calendar(intake: IntakeEnv) -> None:
    from common.time import BusinessCalendar

    cal = BusinessCalendar(tz="Europe/Copenhagen")
    r = await intake.deliver(build_eml(message_id="<cal-first@nordhavn.example>", body="Hi\n"))
    ids = r.json()
    await intake.process(
        ids["message_id"], classify=[classification_response(urgency="low")], calendar=cal
    )
    ticket = await intake.ticket(ids["ticket_id"])
    r2 = await intake.deliver(
        build_eml(
            message_id="<cal-reply@nordhavn.example>",
            subject=f"Re: Question [{ticket.ref}]",
            body="It is urgent now.\n",
        )
    )
    ids2 = r2.json()
    assert ids2["ticket_id"] == ids["ticket_id"]
    await intake.process(
        ids2["message_id"], classify=[classification_response(urgency="critical")], calendar=cal
    )
    after = await intake.ticket(ids["ticket_id"])
    assert after.priority == "critical"
    assert after.sla_due_at == datetime(2026, 12, 16, 13, 0, tzinfo=UTC)
