"""State of the ticket graph (plan §4.2; full schema in contracts/agent-state.md).

M3.4 carries only what its nodes need. The state is checkpointed (M5.1b, schema
`lg_checkpoints`): ids, flags and routes only; no bytes, no ORM objects, no sessions, never an
approval token. Every field is per run: a fresh run on the ticket's thread sets all of them
(`agent.pipeline.initial_state`), so nothing of an earlier message's run leaks into it.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, Required, TypedDict


class TicketState(TypedDict, total=False):
    ticket_id: Required[str]
    message_id: Required[str]
    # "MAJOR.MINOR" of the graph that started this run (`agent.pipeline.GRAPH_VERSION`, plan
    # §4.6); a resume under another MAJOR goes to human_review (`graph_version_incompatible`).
    graph_version: str
    language: str | None
    auto_reply: bool  # FR-INT-04 headers (set by guard_input)
    # `guards.sender.SenderIdentity` (as a plain dict) of the message processed in THIS run; set
    # by identify_sender, never read from an earlier message or from the ticket (owner item A).
    sender: dict[str, Any] | None
    # False when THIS message threads onto an existing ticket and its sender is not a verified
    # contact of the ticket's buyer (owner ruling 2, 2026-12-17): the run may then change neither
    # the ticket's status nor its priority, due time or intent. Set by identify_sender; absent
    # (= allowed) for the message that created the ticket and for automatic mail.
    may_change_ticket: bool | None  # None (= absent): not decided, e.g. automatic mail
    # The validated `agent.classification.Classification` of THIS message as JSON (set by
    # classify; absent when the model failed or answered outside the schema twice). It holds
    # nothing about the sender (owner item A).
    classification: dict[str, Any] | None
    # `agent.plan.Subtask` records in risk-descending order (set by plan_subtasks).
    subtasks: list[dict[str, Any]]
    # One result per subtask whose SOP ran (set by run_sop, M5.2): {sop_id, sop_version, intent,
    # ordinal, path (subgraph nodes), calls ({call_id, name, outcome, error_type}), facts
    # (typed tool results and buyer statements), verdict, ask_for, review_reason}.
    sop_results: list[dict[str, Any]]
    # `ProposedAction`s (contracts/agent-state.md, as JSON, with `sop_ordinal`) of the SOP runs,
    # gated by risk_gate; none in M5.2 part 1.
    proposed_actions: list[dict[str, Any]]
    flags: Annotated[list[str], operator.add]  # per-run flags (not `tickets.flags`)
    review_reason: str | None  # set by a node that needs a human; read by human_review
    path: Annotated[list[str], operator.add]  # node names in the order they ran


__all__ = ["TicketState"]
