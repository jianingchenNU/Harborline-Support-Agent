"""M7.B6: `held_again_reason` names a hold exactly when `release_check` blocks, and a hold it
newly gives is never releasable unless the fact itself is the rate limit."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from agent.release_policy import RELEASABLE, HeldState, held_again_reason, release_check
from agent.send_policy import HOLD_PRECEDENCE, RATE_LIMIT, SendFacts

REASONS = ("", *HOLD_PRECEDENCE, "send_failed", "reply_uncertain", "missing_data", "brand_new")
flags = st.booleans()
facts = st.builds(
    SendFacts,
    autonomy=st.just("L0"),
    draft_kind=st.just("reply"),
    injection_suspected=flags,
    sender_verified=flags,
    recipient_verified=flags,
    escalated=flags,
    taken_over=flags,
    human_latch=flags,
    recent_replies=st.integers(0, RATE_LIMIT + 1),
    human_rejected=flags,
)
states = st.builds(
    HeldState,
    ticket_status=st.sampled_from(("human_review", "human_review", "in_progress", "resolved")),
    ticket_reason=st.sampled_from((None, *REASONS, "approval_rejected")),
    assigned=flags,
    hold_reason=st.sampled_from(REASONS),
    mail_status=st.none(),
    newer_message=flags,
    facts=facts,
)


@given(state=states)
def test_a_reason_exactly_when_the_rule_blocks(state: HeldState) -> None:
    reason = held_again_reason(state)
    assert (reason is None) == (release_check(state).code is None)
    if reason is None:
        return
    assert reason
    if state.hold_reason not in RELEASABLE:
        assert reason in (state.hold_reason, "ticket_changed")
    else:
        assert reason not in RELEASABLE - {"reply_rate_limited"}
