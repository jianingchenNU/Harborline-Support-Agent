"""`common.tickets.service.routes_to_new_ticket(ticket, now) -> bool`: the one predicate of the
webhook and the worker (owner note 3 of M5.1: the webhook's linking moves into the service).

A message is routed to a NEW linked ticket when its target is `closed`, or `resolved` and
`now - updated_at` is more than 14 days (rest-api.md "Threading"). Any other status, and a
resolved ticket at most 14 days old (boundary included), keeps the message.
"""

from __future__ import annotations

import importlib
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from common.tickets.models import Ticket
from common.tickets.status import TicketStatus

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
WINDOW = timedelta(days=14)


def routes(status: str, age: timedelta) -> bool:
    routes_to_new_ticket: Any = importlib.import_module(
        "common.tickets.service"
    ).routes_to_new_ticket

    ticket = Ticket(status=status, created_at=NOW - age, updated_at=NOW - age)
    return routes_to_new_ticket(ticket, NOW)


@pytest.mark.parametrize("status", [s.value for s in TicketStatus])
def test_every_status_at_the_window_edges(status: str) -> None:
    expected_old = status in ("closed", "resolved")
    assert routes(status, WINDOW + timedelta(seconds=1)) is expected_old
    assert routes(status, WINDOW) is (status == "closed")  # exactly 14 days: still inside
    assert routes(status, timedelta(0)) is (status == "closed")


@given(
    status=st.sampled_from([s.value for s in TicketStatus]),
    age=st.timedeltas(min_value=timedelta(0), max_value=timedelta(days=400)),
)
def test_the_rule_for_any_status_and_age(status: str, age: timedelta) -> None:
    expected = status == "closed" or (status == "resolved" and age > WINDOW)
    assert routes(status, age) is expected
