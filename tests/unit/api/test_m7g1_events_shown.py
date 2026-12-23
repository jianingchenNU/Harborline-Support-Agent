"""M7 gate round 1: the event trail of `ticket.sanctions_hit` does not show `matched` (case files
are restricted, the trail is not)."""

from __future__ import annotations

from api.console.events import shown_payload


def test_a_sanctions_hit_shows_no_match() -> None:
    stored = {"message_id": "m-1", "matched": ["Blocked Trading FZE"], "list_version": "2026-12"}
    assert shown_payload("ticket.sanctions_hit", stored) == {
        "message_id": "m-1",
        "list_version": "2026-12",
    }
