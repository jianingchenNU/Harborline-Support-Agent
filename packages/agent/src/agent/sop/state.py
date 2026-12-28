"""State of one SOP run (the `run_sop` subgraph, plan §4.3; M5.2).

Every field is replaced by the node that changes it (no reducer), so a node's recorded effect
(`app.graph_node_effects`) is its whole update and a replayed node returns exactly what it
returned the first time. The state is checkpointed with the ticket graph's checkpointer (its own
namespace under the `run_sop` task): ids, the model's proposals, typed tool results, no bytes,
no session, never an approval token.

`run_identity_from_state` reads `ticket_id`, `message_id` and `sender` from this state exactly
as from the ticket graph's: the `_meta` of a call is built from the message being processed.
"""

from __future__ import annotations

from typing import Any, Required, TypedDict

# Effect rows of the subgraph's nodes are keyed (message_id, node, seq) with
# seq = subtask ordinal * SEQ_STRIDE + the node's index within that SOP run (gather turn, call).
SEQ_STRIDE = 1000


class SopState(TypedDict, total=False):
    ticket_id: Required[str]
    message_id: Required[str]
    sender: dict[str, Any] | None  # the SenderIdentity of THIS message (identify_sender)
    ordinal: Required[int]  # index of the subtask in the ticket state's `subtasks`
    intent: Required[str]
    sop_id: Required[str]
    sop_version: Required[str]
    path: list[str]  # subgraph node names in the order they ran
    # The gather conversation: {"kind": "call" | "finish", "id", "name", "arguments"} proposals
    # and {"kind": "result", "id", "content"} answers (content as the model saw it).
    transcript: list[dict[str, Any]]
    pending: dict[str, Any] | None  # the proposal of the last gather turn
    turns: int  # gather turns so far
    # One per proposed call, sent or refused: {"call_id", "name", "tool" (= name), "outcome",
    # "error_type", "result" (M6.1: the typed result of an OK call, else None)}.
    calls: list[dict[str, Any]]
    digests: list[str]  # hashes of the successful results so far ("new facts")
    facts: dict[str, Any]  # fact name -> typed tool result, or a statement of the buyer
    budget: Required[dict[str, int]]  # `agent.sop.budget.Budget.as_dict()`
    tool_not_allowed: bool  # a write call outside the allowlist was refused in this run
    review_reason: str | None
    verdict: dict[str, Any] | None  # `PolicyVerdict` as JSON; None without a policy
    # The typed policy input facts the verdict was evaluated on, as JSON (M5.4c: the request
    # row's `policy_facts`, re-evaluated by the API on an edit); None without a verdict.
    policy_facts: dict[str, Any] | None
    ask_for: list[str]  # what is missing when the reason is `needs_info`
    # M6.5b (owner ruling 4): more than one open order and an email that names none; the
    # drafter then gets no tool result of this run
    order_ambiguous: bool
    # M6.5b: every reference the buyer named was not found; no order data reaches the drafter
    order_withheld: bool
    # M6.2a: the destination screen of the order read by this SOP run ({hit, matched,
    # list_version}, `policy.sanctions.screen_destination`), set by `sop_decide` on a hit only.
    destination_screen: dict[str, Any] | None
    proposed_actions: list[dict[str, Any]]


def seq_of(state: SopState, index: int = 0) -> int:
    return int(state.get("ordinal", 0)) * SEQ_STRIDE + index


__all__ = ["SEQ_STRIDE", "SopState", "seq_of"]
