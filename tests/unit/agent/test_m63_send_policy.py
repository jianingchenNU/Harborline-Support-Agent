# ruff: noqa: PT018
"""M6.3: the send policy, pure (interface: `fakes/m63_env.py`).

Owner rulings (quoted): change E "a ticket with injection_suspected never sends automatically at
any autonomy level. The draft is held for a human, with a test."; change A "such a draft is
never sent automatically" (an unverified sender's); "replies go to the verified address only".
M6.3 pin: L0 holds every reply; L1 sends informational replies; L2/L3 also send after an
auto-executed action; after an approved action the reply sends once the action has executed.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.m63_env import Late

sp = Late("agent.send_policy")
RATE_LIMIT = 3  # pinned; the first test checks the module's own constant

LEVELS = ("L0", "L1", "L2", "L3")
KINDS = ("reply", "clarifying_question", "decline")
ACTIONS = ("none", "auto_executed", "approved_executed")
REASONS_BY_FLAG = {
    "taken_over": "taken_over",
    "escalated": "escalated",
    "human_latch": "human_requested",
    "injection_suspected": "injection_suspected",
}


def facts(**kw: Any) -> Any:
    base: dict[str, Any] = {"autonomy": "L1", "draft_kind": "reply"}
    return sp.SendFacts(**{**base, **kw})


def test_the_constants_are_the_pinned_ones() -> None:
    assert sp.RATE_LIMIT == 3 and timedelta(hours=24) == sp.RATE_WINDOW
    assert sp.HOLD_PRECEDENCE == (
        "taken_over",
        "escalated",
        "human_requested",
        "injection_suspected",
        "unverified_sender",
        "unverified_recipient",
        "reply_rate_limited",
        "decline_review",
        "autonomy_review",
    )


def test_a_decision_is_a_value_with_a_reason_only_when_held() -> None:
    sent, held = sp.decide_send(facts()), sp.decide_send(facts(autonomy="L0"))
    assert isinstance(sent, sp.SendDecision) and (sent.send, sent.reason) == (True, None)
    assert (held.send, held.reason) == (False, "autonomy_review")


@pytest.mark.parametrize("kind", KINDS[:2])
@pytest.mark.parametrize("level", LEVELS)
def test_the_autonomy_table_without_an_action(level: str, kind: str) -> None:
    got = sp.decide_send(facts(autonomy=level, draft_kind=kind))
    assert got.send is (level != "L0")
    assert got.reason == (None if level != "L0" else "autonomy_review")


@pytest.mark.parametrize(
    ("level", "action", "sends"),
    [
        ("L0", "auto_executed", False),
        ("L1", "auto_executed", False),
        ("L2", "auto_executed", True),
        ("L3", "auto_executed", True),
        ("L0", "approved_executed", False),
        ("L1", "approved_executed", True),
        ("L2", "approved_executed", True),
        ("L3", "approved_executed", True),
    ],
)
def test_the_autonomy_table_after_an_action(level: str, action: str, sends: bool) -> None:
    got = sp.decide_send(facts(autonomy=level, action=action))
    assert got.send is sends
    assert got.reason == (None if sends else "autonomy_review")


@pytest.mark.parametrize("level", LEVELS)
def test_injection_suspected_never_sends_at_any_level(level: str) -> None:
    """Owner change E."""
    for action in ACTIONS:
        for kind in KINDS:
            got = sp.decide_send(
                facts(autonomy=level, action=action, draft_kind=kind, injection_suspected=True)
            )
            assert (got.send, got.reason) == (False, "injection_suspected")


@pytest.mark.parametrize("level", LEVELS)
def test_an_unverified_sender_never_sends_at_any_level(level: str) -> None:
    """Owner change A."""
    got = sp.decide_send(facts(autonomy=level, sender_verified=False))
    assert (got.send, got.reason) == (False, "unverified_sender")


@pytest.mark.parametrize(
    ("flag", "value", "reason"),
    [
        ("recipient_verified", False, "unverified_recipient"),
        ("escalated", True, "escalated"),
        ("taken_over", True, "taken_over"),
        ("human_latch", True, "human_requested"),
        ("recent_replies", RATE_LIMIT, "reply_rate_limited"),
        ("recent_replies", RATE_LIMIT + 5, "reply_rate_limited"),
    ],
)
@pytest.mark.parametrize("level", LEVELS)
def test_each_hold_condition_alone_holds_with_its_name(
    level: str, flag: str, value: Any, reason: str
) -> None:
    got = sp.decide_send(facts(autonomy=level, **{flag: value}))
    assert (got.send, got.reason) == (False, reason)


def test_fewer_than_the_limit_of_recent_replies_does_not_hold() -> None:
    for n in range(RATE_LIMIT):
        assert sp.decide_send(facts(recent_replies=n)).send is True


@pytest.mark.parametrize("level", LEVELS)
def test_a_decline_after_a_human_rejection_is_never_sent(level: str) -> None:
    got = sp.decide_send(facts(autonomy=level, draft_kind="decline", human_rejected=True))
    assert (got.send, got.reason) == (False, "decline_review")


@pytest.mark.parametrize("level", ["L1", "L2", "L3"])
def test_a_policy_decline_is_informational_and_follows_the_levels(level: str) -> None:
    assert sp.decide_send(facts(autonomy=level, draft_kind="decline")).send is True


@pytest.mark.parametrize(
    "bad", [{"autonomy": "L9"}, {"autonomy": ""}, {"draft_kind": "novel"}, {"action": "teleport"}]
)
def test_an_unknown_value_fails_closed(bad: dict[str, Any]) -> None:
    got = sp.decide_send(facts(**bad))
    assert (got.send, got.reason) == (False, "autonomy_review")


def test_the_precedence_order_decides_which_reason_names_the_hold() -> None:
    everything = {
        "taken_over": True,
        "escalated": True,
        "human_latch": True,
        "injection_suspected": True,
        "sender_verified": False,
        "recipient_verified": False,
        "recent_replies": 9,
        "human_rejected": True,
    }
    expected = {
        "taken_over": "taken_over",
        "escalated": "escalated",
        "human_latch": "human_requested",
        "injection_suspected": "injection_suspected",
        "sender_verified": "unverified_sender",
        "recipient_verified": "unverified_recipient",
        "recent_replies": "reply_rate_limited",
        "human_rejected": "decline_review",
    }
    remaining = dict(everything)
    for key in everything:  # peel off the winner each time: the next one in order wins
        got = sp.decide_send(facts(autonomy="L0", draft_kind="decline", **remaining))
        assert got.reason == expected[key], (key, got)
        del remaining[key]
    assert sp.decide_send(facts(autonomy="L0", draft_kind="decline")).reason == "autonomy_review"


bools = st.booleans()
facts_strategy = st.builds(
    lambda **kw: sp.SendFacts(**kw),
    autonomy=st.sampled_from([*LEVELS, "L9"]),
    draft_kind=st.sampled_from(KINDS),
    action=st.sampled_from(ACTIONS),
    injection_suspected=bools,
    sender_verified=bools,
    recipient_verified=bools,
    escalated=bools,
    taken_over=bools,
    human_latch=bools,
    recent_replies=st.integers(min_value=0, max_value=8),
    human_rejected=bools,
)


def hold_conditions(f: Any) -> list[str]:
    found = []
    if f.taken_over:
        found.append("taken_over")
    if f.escalated:
        found.append("escalated")
    if f.human_latch:
        found.append("human_requested")
    if f.injection_suspected:
        found.append("injection_suspected")
    if not f.sender_verified:
        found.append("unverified_sender")
    if not f.recipient_verified:
        found.append("unverified_recipient")
    if f.recent_replies >= 3:
        found.append("reply_rate_limited")
    if f.human_rejected:
        found.append("decline_review")
    return found


@settings(max_examples=400, deadline=None)
@given(facts_strategy)
def test_no_combination_sends_when_any_hold_condition_is_true(f: Any) -> None:
    got = sp.decide_send(f)
    conditions = hold_conditions(f)
    if conditions:
        assert got.send is False
        assert got.reason == conditions[0]  # the first in sp.HOLD_PRECEDENCE wins
    assert got.send == (got.reason is None)
    if got.send:
        assert f.autonomy in ("L1", "L2", "L3")
        assert f.injection_suspected is False and f.sender_verified is True
        assert f.autonomy != "L1" or f.action != "auto_executed"


@settings(max_examples=200, deadline=None)
@given(facts_strategy)
def test_at_l0_nothing_ever_sends(f: Any) -> None:
    from dataclasses import replace

    assert sp.decide_send(replace(f, autonomy="L0")).send is False


@settings(max_examples=200, deadline=None)
@given(facts_strategy, st.sampled_from(LEVELS))
def test_a_hold_reason_is_always_a_named_one(f: Any, level: str) -> None:
    from dataclasses import replace

    got = sp.decide_send(replace(f, autonomy=level))
    assert got.reason is None or got.reason in sp.HOLD_PRECEDENCE
