"""May a person release or discard a held reply? (M7.B5, m7-plan §3.1): pure, no I/O, no model.

One function for the console's `held_reply`, the release and discard decisions of the API and the
worker's check before the send, so that they cannot disagree. `release_check` gives the FIRST
block that applies:

1. `not_held`: the ticket is not in `human_review`, or somebody owns it;
2. `not_releasable`: a mail row exists for the draft (it may have gone out: `reply_uncertain`, or
   `send_failed` when the row failed); then the reason of the hold; then the reason of
   the run that wrote the draft; then the ticket's own reason;
3. `newer_message`: the buyer wrote again, or the run of the answered message has not ended;
4. `not_releasable`: a present fact forbids it (`agent.send_policy.decide_send` without its
   autonomy, decline and rate limit rows: the person's decision replaces exactly those three; the
   limit of replies per day is for automatic sending, M10.3).

Fail closed: only the reasons named here can be released, an unknown one never. A discard sends
nothing, so it needs only a held reply that certainly did not go out.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

from agent.send_policy import HOLDING_REPLY, SendDecision, SendFacts, decide_send
from common.tickets.status import TicketStatus

ReleaseBlockCode = Literal["not_held", "not_releasable", "newer_message"]

RELEASABLE: frozenset[str] = frozenset({"autonomy_review", "decline_review", "reply_rate_limited"})
# A ticket keeps the run's own reason when that needs a human (`human_review.effective_reason`).
# With these two a reply to the same ticket may be released: `approval_rejected` comes with a
# drafted decline, `action_blocked` may come without one. Any other one (a handoff, an outage, ...)
# is no reply. Both still need a person for their own message (`held_reply.other_open_need`).
RELEASABLE_TICKET_REASONS: frozenset[str] = RELEASABLE | {"approval_rejected", "action_blocked"}
SEND_FAILED = "send_failed"
REPLY_UNCERTAIN = "reply_uncertain"
MAY_HAVE_GONE_OUT: frozenset[str] = frozenset({SEND_FAILED, REPLY_UNCERTAIN})
MAIL_FAILED = "failed"
# Hold reasons that only the worker gives, to a released reply (M7.B6); not releasable
NEWER_MESSAGE = "newer_message"
TICKET_CHANGED = "ticket_changed"


@dataclass(frozen=True, slots=True)
class HeldState:
    """`mail_status`: of the draft's `outbound_messages` row, None without one. `facts`: read
    now; their autonomy, draft kind, `human_rejected` and `recent_replies` do not matter.
    `run_reason`: why the run that wrote the draft needs a person, when the ticket does not show
    it (it had a reason already); None without one."""

    ticket_status: str
    ticket_reason: str | None
    assigned: bool
    hold_reason: str
    mail_status: str | None
    newer_message: bool
    facts: SendFacts
    run_reason: str | None = None


@dataclass(frozen=True, slots=True)
class ReleaseCheck:
    code: ReleaseBlockCode | None  # None: it may be released
    reason: str | None  # of `not_releasable`
    can_discard: bool


def release_check(state: HeldState) -> ReleaseCheck:
    if state.ticket_status != TicketStatus.HUMAN_REVIEW.value or state.assigned:
        return ReleaseCheck("not_held", None, can_discard=False)
    if state.mail_status is not None:
        reason = SEND_FAILED if state.mail_status == MAIL_FAILED else REPLY_UNCERTAIN
        return ReleaseCheck("not_releasable", reason, can_discard=False)
    can_discard = state.hold_reason not in MAY_HAVE_GONE_OUT
    if state.hold_reason not in RELEASABLE:
        return ReleaseCheck("not_releasable", state.hold_reason, can_discard)
    if state.run_reason is not None and state.run_reason not in RELEASABLE_TICKET_REASONS:
        return ReleaseCheck("not_releasable", state.run_reason, can_discard)
    if state.ticket_reason not in RELEASABLE_TICKET_REASONS:
        return ReleaseCheck("not_releasable", state.ticket_reason, can_discard)
    if state.newer_message:
        return ReleaseCheck("newer_message", None, can_discard)
    decision = _present_facts(state)
    if not decision.send:
        return ReleaseCheck("not_releasable", decision.reason, can_discard)
    return ReleaseCheck(None, None, can_discard)


def _present_facts(state: HeldState) -> SendDecision:
    # A holding reply is the one kind without an autonomy row. Without a count the rate limit
    # neither blocks nor hides a reason after it.
    return decide_send(
        replace(state.facts, draft_kind=HOLDING_REPLY, human_rejected=False, recent_replies=0)
    )


def held_again_reason(state: HeldState) -> str | None:
    """Why the worker may not send a RELEASED reply without a mail row and holds it again (M7.B6),
    None when it may. `release_check` decides, this only names the new hold: a reason that was never
    releasable stays as it is; then `newer_message`, the send policy's own reasons, and
    `ticket_changed` for the rest."""
    check = release_check(state)
    if check.code is None:
        return None
    if state.hold_reason not in RELEASABLE:
        return state.hold_reason or TICKET_CHANGED
    if check.code == NEWER_MESSAGE:
        return NEWER_MESSAGE
    return _present_facts(state).reason or TICKET_CHANGED


__all__ = [
    "MAY_HAVE_GONE_OUT",
    "NEWER_MESSAGE",
    "RELEASABLE",
    "RELEASABLE_TICKET_REASONS",
    "TICKET_CHANGED",
    "HeldState",
    "ReleaseBlockCode",
    "ReleaseCheck",
    "held_again_reason",
    "release_check",
]
