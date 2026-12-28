"""M7.B5: `release_check` over every hold reason and every block (m7-plan §3.1)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from agent.drafting.models import HANDOFF_REASONS
from agent.release_policy import RELEASABLE, HeldState, ReleaseCheck, release_check
from agent.send_policy import HOLD_PRECEDENCE, RATE_LIMIT, SendFacts
from common.tickets.status import TicketStatus

# as `send_gate` finds an L0 ticket after a rejection: the two rows a person's decision replaces
FACTS = SendFacts(autonomy="L0", draft_kind="reply", human_rejected=True)
OPEN = HeldState(
    ticket_status="human_review",
    ticket_reason="autonomy_review",
    assigned=False,
    hold_reason="autonomy_review",
    mail_status=None,
    newer_message=False,
    facts=FACTS,
)
FREE = ReleaseCheck(None, None, can_discard=True)
OTHER_REASONS = (
    "guard_failed", "guard_unavailable", *HANDOFF_REASONS, "model_unavailable", "erp_unavailable",
    "execution_unconfirmed", "taken_over", "something_new", "",
)  # fmt: skip


def test_the_plain_case_is_free() -> None:
    assert release_check(OPEN) == FREE


@pytest.mark.parametrize("reason", sorted({*HOLD_PRECEDENCE, *OTHER_REASONS}))
def test_only_three_hold_reasons_can_be_released(reason: str) -> None:
    released = reason in {"autonomy_review", "decline_review", "reply_rate_limited"}
    wanted = FREE if released else ReleaseCheck("not_releasable", reason, can_discard=True)
    assert release_check(replace(OPEN, hold_reason=reason)) == wanted


@pytest.mark.parametrize("reason", ["send_failed", "reply_uncertain"])
def test_a_reply_that_may_have_gone_out_is_neither_released_nor_discarded(reason: str) -> None:
    wanted = ReleaseCheck("not_releasable", reason, can_discard=False)
    assert release_check(replace(OPEN, hold_reason=reason)) == wanted


@pytest.mark.parametrize(
    ("mail", "reason"),
    [
        ("pending", "reply_uncertain"),
        ("sending", "reply_uncertain"),
        ("sent", "reply_uncertain"),
        ("failed", "send_failed"),
        ("something_new", "reply_uncertain"),
    ],
)
@pytest.mark.parametrize("hold", ["autonomy_review", "guard_failed"])
def test_a_mail_row_forbids_both(mail: str, reason: str, hold: str) -> None:
    wanted = ReleaseCheck("not_releasable", reason, can_discard=False)
    assert release_check(replace(OPEN, mail_status=mail, hold_reason=hold)) == wanted


@pytest.mark.parametrize("reason", [*sorted(RELEASABLE), "approval_rejected", "action_blocked"])
def test_the_ticket_reasons_of_a_drafted_reply_do_not_block(reason: str) -> None:
    assert release_check(replace(OPEN, ticket_reason=reason)) == FREE


@pytest.mark.parametrize("reason", [None, *OTHER_REASONS, "send_failed", "injection_suspected"])
def test_any_other_ticket_reason_blocks(reason: str | None) -> None:
    wanted = ReleaseCheck("not_releasable", reason, can_discard=True)
    assert release_check(replace(OPEN, ticket_reason=reason)) == wanted


@pytest.mark.parametrize("status", [s.value for s in TicketStatus if s != "human_review"])
def test_another_ticket_status_is_not_held(status: str) -> None:
    wanted = ReleaseCheck("not_held", None, can_discard=False)
    assert release_check(replace(OPEN, ticket_status=status)) == wanted


def test_a_ticket_with_an_owner_is_not_held() -> None:
    assert release_check(replace(OPEN, assigned=True)) == ReleaseCheck("not_held", None, False)


def test_a_newer_message_blocks_the_release_only() -> None:
    assert release_check(replace(OPEN, newer_message=True)) == ReleaseCheck(
        "newer_message", None, can_discard=True
    )


@pytest.mark.parametrize(
    ("fact", "reason"),
    [
        ({"escalated": True}, "escalated"),
        ({"taken_over": True}, "taken_over"),
        ({"human_latch": True}, "human_requested"),
        ({"injection_suspected": True}, "injection_suspected"),
        ({"sender_verified": False}, "unverified_sender"),
        ({"recipient_verified": False}, "unverified_recipient"),
    ],
)
def test_a_present_fact_blocks(fact: dict[str, Any], reason: str) -> None:
    wanted = ReleaseCheck("not_releasable", reason, can_discard=True)
    assert release_check(replace(OPEN, facts=replace(FACTS, **fact))) == wanted
    # also over the limit of automatic replies, and when that was the reason of the hold (M10.3)
    over = replace(FACTS, **fact, recent_replies=RATE_LIMIT)
    limited = {"hold_reason": "reply_rate_limited", "ticket_reason": "reply_rate_limited"}
    assert release_check(replace(OPEN, **limited, facts=over)) == wanted


def test_the_limit_of_automatic_replies_does_not_block_a_person() -> None:
    over = replace(FACTS, recent_replies=RATE_LIMIT)
    assert release_check(replace(OPEN, facts=over)) == FREE


def test_the_first_block_is_the_one_reported() -> None:
    state = replace(
        OPEN,
        assigned=True,
        mail_status="failed",
        hold_reason="guard_failed",
        ticket_reason="missing_data",
        newer_message=True,
        facts=replace(FACTS, human_latch=True),
    )
    found: list[tuple[str | None, str | None]] = []
    for fixed in (
        {},
        {"assigned": False},
        {"mail_status": None},
        {"hold_reason": "autonomy_review"},
        {"ticket_reason": "autonomy_review"},
        {"newer_message": False},
        {"facts": FACTS},
    ):
        state = replace(state, **fixed)
        check = release_check(state)
        found.append((check.code, check.reason))
    assert found == [
        ("not_held", None),
        ("not_releasable", "send_failed"),
        ("not_releasable", "guard_failed"),
        ("not_releasable", "missing_data"),
        ("newer_message", None),
        ("not_releasable", "human_requested"),
        (None, None),
    ]
