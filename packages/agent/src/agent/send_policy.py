"""The send policy of `send_gate` (M6.3, m6-plan "M6.3"): pure, no I/O, no model.

Owner rulings: change E "a ticket with injection_suspected never sends automatically at any
autonomy level. The draft is held for a human"; change A "an unverified sender's ... draft is
never sent automatically"; "replies go to the verified address only".

`decide_send(facts)` holds a reply with the FIRST reason of `HOLD_PRECEDENCE` that applies:
taken over, escalated, the HUMAN latch, injection suspected, an unverified sender, an
unverified recipient, the reply rate limit (`RATE_LIMIT` automatic replies to the recipient in
`RATE_WINDOW` already: features/01 "Reply rate limit"), a decline after a human rejected the
action (`decline_review`), then the autonomy table (`autonomy_review`):

| autonomy | no action | auto-executed action | approved action, executed |
| L0       | hold      | hold                 | hold                      |
| L1       | send      | hold                 | send                      |
| L2, L3   | send      | send                 | send                      |

An unknown autonomy, draft kind or action fails closed (`autonomy_review`).

The SLA job's holding reply (kind `holding_reply`; M6 gate 4, owner ruling 2026-12-22: "the same
send decision as every other sender") has no autonomy row: it is a fixed template without data,
wanted on L0 tickets (features/06). Every other reason holds it like any reply. No run drafts it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

RATE_LIMIT = 3
RATE_WINDOW = timedelta(hours=24)
HOLD_PRECEDENCE: tuple[str, ...] = (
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
DRAFT_KINDS: frozenset[str] = frozenset({"reply", "clarifying_question", "decline"})
HOLDING_REPLY = "holding_reply"  # not a drafted kind: the one kind without an autonomy row
ACTIONS: frozenset[str] = frozenset({"none", "auto_executed", "approved_executed"})
# The autonomy levels at which a reply sends, per what executed in the run before it.
SENDS_AT: dict[str, frozenset[str]] = {
    "none": frozenset({"L1", "L2", "L3"}),
    "auto_executed": frozenset({"L2", "L3"}),
    "approved_executed": frozenset({"L1", "L2", "L3"}),
}


@dataclass(frozen=True, slots=True)
class SendFacts:
    """What `send_gate` read by code. `recent_replies`: automatic replies to the recipient in the
    last `RATE_WINDOW`; `human_rejected`: the draft is the decline after a human's rejection."""

    autonomy: str
    draft_kind: str
    action: str = "none"
    injection_suspected: bool = False
    sender_verified: bool = True
    recipient_verified: bool = True
    escalated: bool = False
    taken_over: bool = False
    human_latch: bool = False
    recent_replies: int = 0
    human_rejected: bool = False


@dataclass(frozen=True, slots=True)
class SendDecision:
    send: bool
    reason: str | None  # None iff `send`


def _hold_conditions(facts: SendFacts) -> dict[str, bool]:
    return {
        "taken_over": facts.taken_over,
        "escalated": facts.escalated,
        "human_requested": facts.human_latch,
        "injection_suspected": facts.injection_suspected,
        "unverified_sender": not facts.sender_verified,
        "unverified_recipient": not facts.recipient_verified,
        "reply_rate_limited": facts.recent_replies >= RATE_LIMIT,
        "decline_review": facts.human_rejected,
        "autonomy_review": not _autonomy_sends(facts),
    }


def _autonomy_sends(facts: SendFacts) -> bool:
    if facts.draft_kind == HOLDING_REPLY:
        return True
    if facts.draft_kind not in DRAFT_KINDS or facts.action not in ACTIONS:
        return False
    return facts.autonomy in SENDS_AT[facts.action]


def decide_send(facts: SendFacts) -> SendDecision:
    conditions = _hold_conditions(facts)
    for reason in HOLD_PRECEDENCE:
        if conditions[reason]:
            return SendDecision(send=False, reason=reason)
    return SendDecision(send=True, reason=None)


__all__ = [
    "ACTIONS",
    "DRAFT_KINDS",
    "HOLDING_REPLY",
    "HOLD_PRECEDENCE",
    "RATE_LIMIT",
    "RATE_WINDOW",
    "SendDecision",
    "SendFacts",
    "decide_send",
]
