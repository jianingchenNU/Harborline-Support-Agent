"""M6 gate 4, gap 5: the draft kind `holding_reply` in the one send decision (pure).

Owner ruling 2026-12-22 (quoted): "the SLA job sends nothing on a ticket that may not get
automatic email. It uses the same send decision as every other sender, so injection_suspected, an
unverified sender or recipient, escalated, taken over and human_requested hold the holding reply
too."
Lead ruling A1: the autonomy row does not apply to `holding_reply` (a fixed template without data,
wanted on L0 tickets by features/06); every other reason of HOLD_PRECEDENCE applies unchanged; no
other kind changes (the table of the other kinds stays in `test_m63_send_policy.py`).
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.m63_env import Late

sp = Late("agent.send_policy")

HOLDING = "holding_reply"
LEVELS = ("L0", "L1", "L2", "L3")
# (SendFacts field, value that holds, reason) in the order of HOLD_PRECEDENCE
CONDITIONS: tuple[tuple[str, Any, str], ...] = (
    ("taken_over", True, "taken_over"),
    ("escalated", True, "escalated"),
    ("human_latch", True, "human_requested"),
    ("injection_suspected", True, "injection_suspected"),
    ("sender_verified", False, "unverified_sender"),
    ("recipient_verified", False, "unverified_recipient"),
    ("recent_replies", 3, "reply_rate_limited"),
    ("human_rejected", True, "decline_review"),
)


def facts(**kw: Any) -> Any:
    return sp.SendFacts(**{"autonomy": "L0", "draft_kind": HOLDING, **kw})


@pytest.mark.parametrize("level", LEVELS)
def test_a_holding_reply_sends_at_every_level_l0_too(level: str) -> None:
    got = sp.decide_send(facts(autonomy=level))
    assert (got.send, got.reason) == (True, None)


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize(("field", "value", "reason"), CONDITIONS, ids=[c[2] for c in CONDITIONS])
def test_every_other_hold_reason_holds_a_holding_reply(
    level: str, field: str, value: Any, reason: str
) -> None:
    got = sp.decide_send(facts(autonomy=level, **{field: value}))
    assert (got.send, got.reason) == (False, reason)


def test_the_precedence_is_the_same_for_a_holding_reply() -> None:
    remaining = {field: value for field, value, _ in CONDITIONS}
    for field, _value, reason in CONDITIONS:
        assert sp.decide_send(facts(**remaining)).reason == reason
        del remaining[field]
    assert sp.decide_send(facts(**remaining)).send is True


@settings(max_examples=300, deadline=None)
@given(
    level=st.sampled_from(LEVELS),
    taken_over=st.booleans(),
    escalated=st.booleans(),
    human_latch=st.booleans(),
    injection_suspected=st.booleans(),
    sender_verified=st.booleans(),
    recipient_verified=st.booleans(),
    recent_replies=st.integers(min_value=0, max_value=8),
)
def test_a_holding_reply_sends_exactly_when_nothing_holds_it(level: str, **kw: Any) -> None:
    got = sp.decide_send(facts(autonomy=level, **kw))
    held = [r for f, _v, r in CONDITIONS if f in kw and _holds(f, kw[f])]
    assert got.send is (not held)
    assert got.reason == (held[0] if held else None)


def _holds(field: str, value: Any) -> bool:
    if field == "recent_replies":
        return value >= 3
    if field in ("sender_verified", "recipient_verified"):
        return value is False
    return value is True


@pytest.mark.parametrize("kind", ["reply", "clarifying_question", "decline"])
def test_the_autonomy_row_still_applies_to_every_other_kind(kind: str) -> None:
    got = sp.decide_send(facts(autonomy="L0", draft_kind=kind))
    assert (got.send, got.reason) == (False, "autonomy_review")


@pytest.mark.parametrize("kind", ["holding", "HOLDING_REPLY", "holding_reply ", ""])
def test_only_the_exact_kind_is_exempt(kind: str) -> None:
    got = sp.decide_send(facts(draft_kind=kind))
    assert (got.send, got.reason) == (False, "autonomy_review")
