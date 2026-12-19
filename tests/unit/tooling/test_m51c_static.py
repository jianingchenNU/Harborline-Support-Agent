"""M5.1c static checks: the events table of contracts/rest-api.md lists the two new events, and
the webhook and the worker use ONE linking function from `common.tickets.service`.

Owner note 2 (M5.1, ruling 2026-12-17): "a threaded automatic mail gets its own event
`message.auto_ignored` on the ticket." (rest-api.md events table: actor `system`, payload
`message_id` and the FR-INT-04 header reason.)

Owner note 3 (M5.1/M7, M3 gate round 4), approved plan: "the webhook's linking moves into
`common.tickets.service` so both use ONE function": `open_linked_ticket(session, previous, now)
-> Ticket` and `routes_to_new_ticket(ticket, now) -> bool`; event `message.moved` on the old
ticket (payload `message_id`, `to_ticket_id`; actor `system`).
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
REST_API = REPO / "specs" / "001-support-agent" / "contracts" / "rest-api.md"
SOURCES = [*REPO.glob("apps/*/src/**/*.py"), *REPO.glob("packages/*/src/**/*.py")]
LINKED_LITERAL = re.compile(r"""["']ticket\.linked["']""")


@pytest.mark.parametrize("event", ["message.auto_ignored", "message.moved"])
def test_the_events_table_of_rest_api_lists_the_event_with_actor_system(event: str) -> None:
    rows = [
        line
        for line in REST_API.read_text(encoding="utf-8").splitlines()
        if line.lstrip().startswith(f"| `{event}`")
    ]
    assert len(rows) == 1, f"{event} must have exactly one row in a rest-api.md events table"
    assert "message_id" in rows[0]
    if event == "message.moved":
        assert "to_ticket_id" in rows[0]
    text = REST_API.read_text(encoding="utf-8")
    # the table sits under a heading/sentence that says the actor is `system`
    head = text[: text.index(rows[0])]
    assert "actor `system`" in head[-1500:], "the table of this event must say: actor `system`"


def test_the_service_owns_the_linking_and_nobody_else_writes_ticket_linked() -> None:
    service: Any = importlib.import_module("common.tickets.service")

    assert callable(service.open_linked_ticket)
    assert callable(service.routes_to_new_ticket)
    writers = [p for p in SOURCES if LINKED_LITERAL.search(p.read_text(encoding="utf-8"))]
    assert [p.relative_to(REPO).as_posix() for p in writers] == [
        "packages/common/src/common/tickets/service.py"
    ]


def test_the_webhook_uses_the_services_functions() -> None:
    inbound: Any = importlib.import_module("api.inbound")
    service: Any = importlib.import_module("common.tickets.service")

    assert inbound.open_linked_ticket is service.open_linked_ticket
    assert inbound.routes_to_new_ticket is service.routes_to_new_ticket


def test_the_worker_side_uses_the_same_functions() -> None:
    """Some module of the worker or the agent package calls both service functions (by name),
    and none of them re-implements the 14-day rule."""
    side = [
        p
        for p in SOURCES
        if p.relative_to(REPO).parts[:2] in (("apps", "worker"), ("packages", "agent"))
    ]
    text = "\n".join(p.read_text(encoding="utf-8") for p in side)
    assert "open_linked_ticket" in text
    assert "routes_to_new_ticket" in text
    assert "timedelta(days=14)" not in text
