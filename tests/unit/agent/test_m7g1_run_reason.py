"""M7 gate round 1, B1: the reason of the run that wrote the held draft (`HeldState.run_reason`,
the reason of the newest `ticket.review_requested` event of the draft's message) forbids a release
as the ticket's own reason does (plan.md, the ticket reason of a held reply). Pure."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agent.drafting.models import HANDOFF_REASONS
from agent.release_policy import (
    RELEASABLE,
    RELEASABLE_TICKET_REASONS,
    HeldState,
    ReleaseCheck,
    held_again_reason,
    release_check,
)
from agent.send_policy import HOLD_PRECEDENCE, RATE_LIMIT, SendFacts

REASONS = (
    *HOLD_PRECEDENCE,
    *HANDOFF_REASONS,
    *sorted(RELEASABLE_TICKET_REASONS - set(HOLD_PRECEDENCE)),
    "guard_failed",
    "guard_unavailable",
    "model_unavailable",
    "send_failed",
    "reply_uncertain",
    "brand_new",
    "",
)


def state(run_reason: str | None, **kw: Any) -> HeldState:
    values: dict[str, Any] = {
        "ticket_status": "human_review",
        "ticket_reason": "autonomy_review",
        "assigned": False,
        "hold_reason": "autonomy_review",
        "mail_status": None,
        "newer_message": False,
        "facts": SendFacts(autonomy="L0", draft_kind="reply"),
    }
    return HeldState(**{**values, **kw}, run_reason=run_reason)


@pytest.mark.parametrize("ticket_reason", [*REASONS, None])
@pytest.mark.parametrize("run_reason", [*REASONS, None])
def test_releasable_only_when_both_reasons_are(
    run_reason: str | None, ticket_reason: str | None
) -> None:
    check = release_check(state(run_reason, ticket_reason=ticket_reason))
    if run_reason is not None and run_reason not in RELEASABLE_TICKET_REASONS:
        # the run's reason is named before the ticket's own
        assert check == ReleaseCheck("not_releasable", run_reason, can_discard=True)
    elif ticket_reason not in RELEASABLE_TICKET_REASONS:
        assert check == ReleaseCheck("not_releasable", ticket_reason, can_discard=True)
    else:
        assert check == ReleaseCheck(None, None, can_discard=True)


@pytest.mark.parametrize("reason", HANDOFF_REASONS)
def test_the_hold_reason_and_a_mail_row_are_named_first(reason: str) -> None:
    held = release_check(state(reason, hold_reason="guard_failed"))
    assert (held.code, held.reason) == ("not_releasable", "guard_failed")
    mailed = release_check(state(reason, mail_status="sending"))
    assert (mailed.code, mailed.reason, mailed.can_discard) == (
        "not_releasable",
        "reply_uncertain",
        False,
    )


@pytest.mark.parametrize("reason", HANDOFF_REASONS)
def test_the_run_reason_is_named_before_a_newer_message(reason: str) -> None:
    check = release_check(state(reason, newer_message=True))
    assert (check.code, check.reason) == ("not_releasable", reason)


@pytest.mark.parametrize("reason", HANDOFF_REASONS)
def test_a_released_reply_is_held_again_as_ticket_changed(reason: str) -> None:
    assert held_again_reason(state(reason)) == "ticket_changed"
    assert held_again_reason(state(reason, newer_message=True)) == "ticket_changed"
    assert held_again_reason(state("autonomy_review")) is None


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
    ticket_reason=st.sampled_from((None, *REASONS)),
    assigned=flags,
    hold_reason=st.sampled_from((*RELEASABLE, *REASONS)),
    mail_status=st.sampled_from((None, None, None, "sending", "failed")),
    newer_message=flags,
    facts=facts,
)


@given(held=states, run_reason=st.sampled_from(REASONS))
def test_adding_a_run_reason_never_allows_more(held: HeldState, run_reason: str) -> None:
    without = release_check(replace(held, run_reason=None))
    with_it = release_check(replace(held, run_reason=run_reason))
    if with_it.code is None:
        assert without.code is None
        assert run_reason in RELEASABLE_TICKET_REASONS
    assert with_it.can_discard == without.can_discard
    assert (with_it.code == "not_held") == (without.code == "not_held")
