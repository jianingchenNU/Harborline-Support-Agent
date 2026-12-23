"""Graph 1.3 (M6.1): whether a run drafts, and the effect seq of the drafting nodes.

A run whose state says a graph version below 1.3 keeps the 1.2 routes (plan §4.6): nothing is
drafted and no drafting node is entered. A run without a version is a 1.3 run.

The drafting nodes (`draft_reply`, `guard_output`, `send_gate`, `send_reply`) can run more than
once per message run: before an approval request, after the actions ran, after a rejection,
and again in a later approval round. Their effect seq is `round * 10 + phase` (phase 0: the
first draft of the round, 1: after an execution, 2: after a rejection), so a later pass never
replays the effect of an earlier one.

M6.2b: the one redraft after a failing `guard_output` pass is another pass of `draft_reply` and
`guard_output` in the same round and phase; their effect seq is `pass_seq` = `draft_seq` +
`REDRAFT_SEQ` * `guard_attempts` (0 for the first pass, so every earlier seq is unchanged).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from agent.nodes.risk_gate import version_tuple

DRAFT_GRAPH = (1, 3)  # the first graph version with the drafting nodes
PHASE_FIRST, PHASE_EXECUTED, PHASE_REJECTED = 0, 1, 2


def drafts(state: Mapping[str, Any]) -> bool:
    """The run enters the drafter: a 1.3 (or later) run (a state without a version is treated
    as before 1.3; every fresh run is stamped with `GRAPH_VERSION`) whose ticket was
    agent-actionable when the run started. An escalated or taken-over ticket keeps the 1.2
    routes exactly: no node of the drafter runs (lead ruling 2026-12-20)."""
    version = version_tuple(state.get("graph_version"))
    if version is None or version < DRAFT_GRAPH:
        return False
    return state.get("ticket_actionable") is not False


def executed_ok(state: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    entries: object = state.get("executed_actions")
    if not isinstance(entries, list):
        return []
    found = [
        cast(Mapping[str, Any], e) for e in cast(list[object], entries) if isinstance(e, Mapping)
    ]
    return [e for e in found if e.get("outcome") == "ok"]


def phase_of(state: Mapping[str, Any]) -> int:
    if state.get("approval_outcome") == "rejected":
        return PHASE_REJECTED
    if state.get("review_reason") == "reply_required":  # every action of the round ran
        return PHASE_EXECUTED
    return PHASE_FIRST


def draft_seq(state: Mapping[str, Any]) -> int:
    return int(state.get("approval_round") or 0) * 10 + phase_of(state)


REDRAFT_SEQ = 1000


def pass_seq(state: Mapping[str, Any]) -> int:
    """The seq of `draft_reply` and `guard_output`: the redraft never replays the first pass."""
    return draft_seq(state) + REDRAFT_SEQ * int(state.get("guard_attempts") or 0)


__all__ = [
    "DRAFT_GRAPH",
    "PHASE_EXECUTED",
    "PHASE_FIRST",
    "PHASE_REJECTED",
    "REDRAFT_SEQ",
    "draft_seq",
    "drafts",
    "executed_ok",
    "pass_seq",
    "phase_of",
]
