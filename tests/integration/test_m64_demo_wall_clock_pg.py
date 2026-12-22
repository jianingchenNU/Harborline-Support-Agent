"""M6.4 demo: the reply rate window is judged on the wall clock (owner ruling, first live demo).

Under the fixed demo clock every reply claimed at the run clock stays inside the 24 h window for
ever. `GraphDeps.wall_clock` (None = the run clock) is what `send_gate.recent_replies` counts
against and what `send_reply` stamps into `outbound_messages.claimed_at`; the SQL text of the
count is unchanged. Run clock: `env.now`; the wall clock of these tests is a later, own instant.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from fakes.contacts import FakeContactLookup, contacts_for, fresh_address
from fakes.intake_env import IntakeEnv
from fakes.m61_env import drive
from fakes.m63_env import events_of_type, rows, seed_automatic_replies, sent_mail, ticket_row

pytestmark = pytest.mark.integration
BODY = "Hello,\n\nWhere is our order with PO NH-4471?\n"


def as_contact(address: str) -> dict[str, Any]:
    return {"sender": address, "contacts": FakeContactLookup(contacts_for(address))}


async def run(intake: IntakeEnv, own: str, mid: str, **deps: Any) -> Any:
    return await drive(
        intake, BODY, mid=mid, autonomy="L1", deps_extra=deps or None, **as_contact(own)
    )


@pytest.mark.parametrize(
    ("count", "hours_ago", "sends"),
    [(3, 25, True), (3, 24.5, True), (2, 1, True), (3, 1, False), (4, 23.5, False)],
)
async def test_three_replies_inside_24_wall_clock_hours_hold_the_next_and_older_ones_do_not(
    intake: IntakeEnv, count: int, hours_ago: float, sends: bool
) -> None:
    wall = intake.now + timedelta(days=30)  # "real" time, long after the fixed run clock
    own = fresh_address()
    await seed_automatic_replies(intake, own, count, hours_ago=hours_ago, base=wall)
    d: Any = await run(intake, own, f"wall-{count}-{hours_ago}", wall_clock=lambda: wall)
    assert (len(sent_mail(intake)) == 1) is sends
    if not sends:
        ticket = await ticket_row(intake, d.ids["ticket_id"])
        assert (ticket["status"], ticket["status_reason"]) == ("human_review", "reply_rate_limited")
        (held,) = await events_of_type(intake, d.ids["ticket_id"], "draft.held")
        assert held["payload"]["reason"] == "reply_rate_limited"


async def test_replies_claimed_on_the_run_clock_do_not_count_against_the_wall_window(
    intake: IntakeEnv,
) -> None:
    """The demo's earlier runs were claimed at the fixed clock: with a wall clock a month later
    they are outside the window, the next run is answered."""
    wall = intake.now + timedelta(days=30)
    own = fresh_address()
    await seed_automatic_replies(intake, own, 3, hours_ago=1)  # at env.now - 1 h
    await run(intake, own, "wall-old-run-clock", wall_clock=lambda: wall)
    assert len(sent_mail(intake)) == 1


async def test_a_sent_reply_is_claimed_at_the_wall_clock(intake: IntakeEnv) -> None:
    wall = intake.now + timedelta(days=30)
    own = fresh_address()
    d: Any = await run(intake, own, "wall-claim", wall_clock=lambda: wall)
    assert len(sent_mail(intake)) == 1
    (row,) = await rows(
        intake,
        "SELECT claimed_at FROM app.outbound_messages WHERE ticket_id = :t",
        t=d.ids["ticket_id"],
    )
    assert row["claimed_at"] == wall


@pytest.mark.parametrize("deps", [{}, {"wall_clock": None}], ids=["unset", "none"])
async def test_without_a_wall_clock_the_run_clock_decides(
    intake: IntakeEnv, deps: dict[str, Any]
) -> None:
    own = fresh_address()
    await seed_automatic_replies(intake, own, 3, hours_ago=1)
    d: Any = await run(intake, own, "run-clock-hold", **deps)
    assert sent_mail(intake) == []
    ticket = await ticket_row(intake, d.ids["ticket_id"])
    assert ticket["status_reason"] == "reply_rate_limited"


async def test_without_a_wall_clock_a_sent_reply_is_claimed_at_the_run_clock(
    intake: IntakeEnv,
) -> None:
    own = fresh_address()
    d: Any = await run(intake, own, "run-clock-claim")
    assert len(sent_mail(intake)) == 1
    (row,) = await rows(
        intake,
        "SELECT claimed_at FROM app.outbound_messages WHERE ticket_id = :t",
        t=d.ids["ticket_id"],
    )
    assert row["claimed_at"] == intake.now
