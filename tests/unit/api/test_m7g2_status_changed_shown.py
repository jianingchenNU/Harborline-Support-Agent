"""M7 gate round 2: the event trail shows the `message_id` of a `ticket.status_changed`."""

from __future__ import annotations

from api.console.events import shown_payload


def test_a_status_change_shows_its_message() -> None:
    stored = {"from": "in_progress", "to": "human_review", "reason": "x", "message_id": "m-1"}
    assert shown_payload("ticket.status_changed", stored) == stored
