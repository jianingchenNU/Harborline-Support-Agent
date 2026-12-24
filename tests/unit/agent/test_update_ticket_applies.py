"""Orchestrator ruling (M5.2 part 1, to be reported to the owner): when classification succeeded
and the run goes to human_review for an SOP reason, `update_ticket` APPLIES the classification
(intent, priority, SLA due time) and the ticket is `human_review` with that reason: a human must
see the ticket prioritised and on its SLA clock. Reasons where classification itself failed or
is unreliable keep today's behaviour (nothing applied).

Interface: `agent.nodes.update_ticket.applies_classification(reason: str | None) -> bool`,
pure; an unknown reason is False (fail closed).
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest

SOP_REASONS = [
    "step_budget_exceeded",
    "erp_unavailable",
    "needs_info",
    "action_proposed",
    "escalation_required",
    "action_blocked",
    # M5.2 part 2a (owner notes of M5.2 and the ruling of 2026-12-19, "unverified sender gets its
    # own reason and flag"; orchestrator: classification succeeded, the ticket keeps its intent,
    # priority and SLA): a verified buyer's noise, an address change, an unverified sender
    "buyer_message_needs_reply",
    "unsupported_change",
    "unverified_sender",
    "budget_exceeded",  # M8.1: no money left after the classification
]
NOT_APPLIED = [
    "model_unavailable",
    "classification_schema_error",
    "low_confidence",
    "cross_buyer_sender",
    "graph_version_incompatible",
    "lookup_unavailable",  # a ticket flag and an event, never a review reason
    "unverified_reply",  # likewise a ticket flag
]


def applies(reason: str | None) -> bool:
    mod: Any = importlib.import_module("agent.nodes.update_ticket")
    return bool(mod.applies_classification(reason))


def test_no_review_reason_applies_the_classification() -> None:
    assert applies(None) is True


@pytest.mark.parametrize("reason", SOP_REASONS)
def test_an_sop_review_reason_applies_the_classification(reason: str) -> None:
    assert applies(reason) is True


@pytest.mark.parametrize("reason", NOT_APPLIED)
def test_a_reason_about_the_classification_or_the_sender_applies_nothing(reason: str) -> None:
    assert applies(reason) is False


@pytest.mark.parametrize("reason", ["", "something_new", "ERP_UNAVAILABLE"])
def test_an_unknown_reason_applies_nothing(reason: str) -> None:
    assert applies(reason) is False
