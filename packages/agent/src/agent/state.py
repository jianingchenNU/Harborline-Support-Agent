"""State of the ticket graph (plan §4.2; full schema in contracts/agent-state.md).

M3.4 carries only what its nodes need. The state is checkpointed (M5.1b, schema
`lg_checkpoints`): ids, flags and routes only; no bytes, no ORM objects, no sessions, never an
approval token (an interrupt and its resume value carry only the approval id, ruling C).
Every field is per run: a fresh run on the ticket's thread sets all of them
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
    # M6.2a: the code-only input guards of THIS message, set by guard_input for every message
    # that is not automatic mail: {injection: rule ids of `guards.injection` over the working
    # text and the attachment texts, bec: `guards.bec.detect_bec` of the working text, r4: reason
    # codes of `guards.r4.detect_r4` of the working text}. None before guard_input ran.
    input_guards: dict[str, Any] | None
    # M6.1: the ticket was agent-actionable when the run started (identify_sender); False
    # keeps the drafter out of the run (an escalated or taken-over ticket: 1.2 routes)
    ticket_actionable: bool | None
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
    # M5.4c (m5b-plan §4.2): the gate's decision per proposed action of the current round
    # ({outcome, approvers (sorted), reasons}), in `proposed_actions` order (set by risk_gate).
    gate_decisions: list[dict[str, Any]]
    # The approval round of this message run: 0, 1, 2 (m5b-plan §4.6). Incremented only by the
    # recorded effect of `revalidate` when it emits new proposals.
    approval_round: int
    # `check` (after an approval) | `rebuild` (after an execution outcome) | None: set by the
    # node that routes to `revalidate`; its effect seq is round * 10 + (0 | 1).
    revalidate_mode: str | None
    approval_id: str | None  # the request of the current round (set by request_approval)
    # `approved` | `rejected` | `taken_over` (set by await_approval from the DB after resume)
    approval_outcome: str | None
    # One entry per executed action of this run: {round, action_index, action_type, entity_id,
    # idempotency_key, outcome, result_ids}. Ids and codes only, never a token.
    executed_actions: list[dict[str, Any]]
    # M5.5 (m5b-plan §6.2): the sanctions screen of THIS message's working text by name
    # ({hit, matched, list_version}), set by identify_sender's recorded effect for every
    # message that is not automatic mail; None before it ran. M6.2a: replaced by the
    # destination screen of the order (`policy.sanctions.screen_destination`, same shape) when
    # an SOP's `sop_decide` finds the order's ship-to country or consignee on the list.
    sanctions_screen: dict[str, Any] | None
    # M5.5 (m5b-plan §6.3): what `escalate` recorded ({reasons, status_reason, case_file_id,
    # ticket_changed}); None when the run did not escalate.
    escalation: dict[str, Any] | None
    # M6.1 (graph 1.3): the reply draft `draft_reply` stored for THIS message in this run
    # ({draft_id, version, kind, language, status}); None when nothing was drafted.
    draft: dict[str, Any] | None
    # M6.1/M6.3: why the draft was held ({reason}: a reason of `agent.send_policy.HOLD_PRECEDENCE`
    # from `send_gate`, or `send_failed` / `reply_uncertain` from `send_reply`); None when the
    # gate sent it or did not run.
    reply_hold: dict[str, Any] | None
    # M6.3: the reply `send_reply` sent in this run ({outbound_id}); None when none was sent.
    reply_sent: dict[str, Any] | None
    # M6.2b: the findings of the last `guard_output` pass ([{check, detail, source}], source
    # `code` | `guard`); [] after a clean pass. A pass with findings and no redraft yet sends the
    # run back to `draft_reply` with these findings as feedback (details only: no text).
    guard_findings: list[dict[str, Any]]
    # M6.2b: the `guard_output` passes of this drafting round (0 before the first pass and after a
    # clean one; 1 after a first failing pass; 2 after the redraft failed too). It also offsets
    # the effect seq of the redraft (`agent.drafting.version.pass_seq`).
    guard_attempts: int
    # M6.2b: why `guard_output` held the draft (`guard_failed` | `guard_unavailable`); None when
    # it did not. The run's own review reason is kept when it has one.
    guard_hold: str | None
    # True once request_approval applied the run's classification (update_ticket skips it).
    classification_applied: bool
    flags: Annotated[list[str], operator.add]  # per-run flags (not `tickets.flags`)
    review_reason: str | None  # set by a node that needs a human; read by human_review
    path: Annotated[list[str], operator.add]  # node names in the order they ran


__all__ = ["TicketState"]
