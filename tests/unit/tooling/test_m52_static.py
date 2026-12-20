"""M5.2 part 2a static checks: the contracts list the new review reasons, ticket flags and events.

Owner rulings quoted: "Unverified sender gets its own reason and flag" (2026-12-19); tasks.md
M5.2 notes: a contact-lookup outage is "flagged `lookup_unavailable`, not `unverified_reply`"; a
verified buyer contact is never closed silently (`buyer_message_needs_reply`); an address change
goes to a human (`unsupported_change`).

AGENTS.md: the contracts are part of the specification; a reason or flag that exists in code and
not in `contracts/rest-api.md` / `contracts/agent-state.md` / `plan.md` is a spec gap.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SPEC = REPO / "specs" / "001-support-agent"
REST_API = (SPEC / "contracts" / "rest-api.md").read_text(encoding="utf-8")
AGENT_STATE = (SPEC / "contracts" / "agent-state.md").read_text(encoding="utf-8")
PLAN = (SPEC / "plan.md").read_text(encoding="utf-8")

NEW_REASONS = ["buyer_message_needs_reply", "unsupported_change", "unverified_sender"]
NEW_FLAGS = ["lookup_unavailable", "unverified_sender"]
NEW_EVENTS = ["ticket.unverified_sender", "ticket.lookup_unavailable"]


@pytest.mark.parametrize("event", NEW_EVENTS)
def test_the_events_table_of_rest_api_lists_the_event_with_actor_system(event: str) -> None:
    rows = [line for line in REST_API.splitlines() if line.lstrip().startswith(f"| `{event}`")]
    assert len(rows) == 1, f"{event} must have exactly one row in a rest-api.md events table"
    assert "message_id" in rows[0]
    head = REST_API[: REST_API.index(rows[0])]
    assert "actor `system`" in head[-2500:], "the table of this event must say: actor `system`"


def stop_paragraph() -> str:
    start = REST_API.index("A ticket whose SOP run stops goes to `human_review`")
    end = REST_API.index("Priority and SLA on inbound buyer messages")
    return REST_API[start:end]


@pytest.mark.parametrize("reason", NEW_REASONS)
def test_rest_api_lists_the_review_reason_with_the_other_sop_reasons(reason: str) -> None:
    paragraph = stop_paragraph()
    assert f"`{reason}`" in paragraph
    assert "`needs_info`" in paragraph  # the paragraph that lists the reasons of an SOP stop


@pytest.mark.parametrize("flag", NEW_FLAGS)
def test_agent_state_lists_the_ticket_flag(flag: str) -> None:
    match = re.search(r"ticket flags\s*\(([^)]*)\)\s*live in\s*`tickets\.flags`", AGENT_STATE)
    assert match is not None, "agent-state.md must list the ticket flags next to `tickets.flags`"
    assert f"`{flag}`" in match.group(1)


@pytest.mark.parametrize("name", [*NEW_REASONS, "lookup_unavailable"])
def test_the_plan_names_the_reason_or_flag(name: str) -> None:
    assert f"`{name}`" in PLAN


def test_the_applies_list_of_the_plan_names_the_three_new_reasons() -> None:
    start = PLAN.index("`update_ticket.applies_classification`")
    window = PLAN[start : start + 700]
    for reason in NEW_REASONS:
        assert f"`{reason}`" in window
