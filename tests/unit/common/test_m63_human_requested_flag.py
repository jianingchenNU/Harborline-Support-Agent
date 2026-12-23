"""M6.3: the HUMAN latch's flag makes a ticket not agent-actionable (so no later automatic
reply), and the worker still never writes `assignee_id`."""

from __future__ import annotations

import pytest

from common.tickets.actionable import NOT_ACTIONABLE_FLAGS, agent_actionable


def test_the_flag_is_one_of_the_not_actionable_ones() -> None:
    assert "human_requested" in NOT_ACTIONABLE_FLAGS
    assert {"sanctions_hit", "bec_suspected", "escalation_signal"} <= NOT_ACTIONABLE_FLAGS


@pytest.mark.parametrize("status", ["human_review", "triaged", "reopened", "in_progress"])
def test_a_ticket_with_the_flag_is_not_actionable(status: str) -> None:
    assert agent_actionable(status, None, ["human_requested"]) is False
    assert agent_actionable(status, None, ["other", "human_requested"]) is False
    assert agent_actionable(status, None, []) is True


def test_injection_suspected_alone_stays_actionable_so_the_gate_not_the_drafter_holds_it() -> None:
    """Owner change E is enforced at the send gate: the draft is created and held for a human."""
    assert agent_actionable("triaged", None, ["injection_suspected"]) is True
