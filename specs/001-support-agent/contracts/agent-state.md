# Contract — Agent state & structured outputs (Pydantic v2)

```python
class Money(BaseModel):
    amount_minor: int            # e.g. 124000 = 1,240.00
    currency: str                # ISO-4217, upper-case

class Entities(BaseModel):
    so_numbers: list[str] = []   # validated pattern SO-\d{4}-\d{5}
    po_numbers: list[str] = []
    invoice_numbers: list[str] = []
    bl_numbers: list[str] = []
    container_numbers: list[str] = []   # ISO 6346 check digit validated
    skus: list[str] = []
    quantities: list[dict] = []          # {sku?, qty, unit?}
    amounts: list[Money] = []
    dates: list[date] = []

class IntentScore(BaseModel):
    intent: IntentId             # enum from spec §5
    confidence: float            # 0..1
    evidence: str                # short quote from the message (≤ 25 words)

class Classification(BaseModel):
    primary: IntentScore
    secondary: list[IntentScore] = []
    entities: Entities
    urgency: Literal["low", "normal", "high", "critical"]
    sentiment: Literal["negative", "neutral", "positive"]
    language: str                # BCP-47
    injection_suspected: bool
    notes: str = ""              # for humans, ≤ 300 chars

# M3.4 (agent.classification): every classifier model forbids extra keys; there is no field
# about the sender, the buyer or tool metadata (an answer that adds one is a schema error).
# From the MODEL, evidence over 25 words or notes over 300 characters are a schema error
# (repair retry). The deterministic entity validators run after the model: a dropped identifier
# leaves a fixed note in `notes` ("invalid order number", "invalid container check digit",
# "entity not found in message"; each once, joined with "; " after the model's own note); notes
# that would pass 300 characters are cut on a note boundary, never rejected. `IntentScore`
# applies to `secondary` as well; all secondary intents are kept. `messages.classification`
# stores exactly this object as JSON.

class ProposedAction(BaseModel):
    action_type: Literal["send_document","create_claim","request_order_change","cancel_order",
                         "create_rma","update_contact","issue_credit_note","issue_refund"]
    tier: Literal["R1","R2","R3"]
    so_no: str | None
    payload: dict                # validated against the tool schema before gating
    expected_version: str | None # opaque version token from a read (erp-integration §5);
                                 # compared for equality only, never parsed or ordered
    approval_version: str | None # the approval token's claim `ver` (M2.3 review): for order
                                 # tools = expected_version; for update_contact =
                                 # commerce_mcp.writes.contact_version(get_contact(...));
                                 # bound when PROPOSING; a newer ERP state needs a new approval
    payload_hash: str            # the token's claim `ph`: commerce_mcp.writes.payload_hash(
                                 # action_type, acting buyer_id, payload) — that function is
                                 # the contract (canonical {tool, buyer_id, args}; args = the
                                 # tool's declared arguments except expected_version,
                                 # idempotency_key, approval_token; absent optional ones as
                                 # null). Recomputed when an approver edits the payload
    idempotency_key: str         # fixed by the worker when it PROPOSES the action (1–200
                                 # chars) and kept through approval, edits and retries: the
                                 # approval token carries it as claim `idk` (M2.3), so the
                                 # tool call must use exactly this key
    rationale: str
    sop_ordinal: int             # M5.2 part 2b: index into `sop_results` of the SOP that
                                 # proposed it (the risk gate reads that SOP's verdict and
                                 # default autonomy); also the key's subtask ordinal
    version_source: dict         # M5.4e (m5b-plan §5.1): the read that produced the version,
                                 # {"tool": "get_order", "args": {"ref": so_no}}; code-built,
                                 # never model-visible; `revalidate` re-reads exactly it
    follow_up: Literal["money"] | None = None  # M5.4e D-CLAIM-1: on a `create_claim` whose
                                 # money action follows once the claim exists (after it
                                 # executes, `revalidate` rebuilds the round with the claim_id)
    # M5.2 part 2b: built by code in `sop_propose` from the SOP's declared `actions` and typed
    # tool results, never by a model; `tier` = policy.actions.TIERS (= commerce_mcp.writes.TIERS,
    # one table); payload_hash = policy.actions.payload_hash (= commerce_mcp.writes.payload_hash).
    # A verdict `reject`/`escalate` still yields the action; the risk gate blocks/escalates it.
    # In M5a nothing is executed.
    # The tool call's _meta (not part of the payload): acting_buyer_id, ticket_id and
    # sender_verified (bool, from the inbound message's email authentication; M2 gate G14 —
    # absent/false makes every policy escalate). Autonomy is never sent: commerce-mcp runs an
    # auto_approve verdict token-free only for tools in its own MCP_AUTO_EXECUTE_ACTIONS.

class PolicyVerdict(BaseModel):
    policy_id: str
    policy_version: str
    decision: Literal["auto_approve","needs_approval","needs_info","reject","escalate"]
    ask_for: list[str] = []      # filled when decision == "needs_info"
    approval_level: Literal["supervisor","finance","finance+supervisor","compliance"] | None
    rule_ids: list[str]
    computed: dict               # e.g. {"eligible_amount": Money, "fee": Money, "window_days_left": 3}
    reasons: list[str]

class ApprovalPayload(BaseModel):
    approval_id: UUID
    ticket_id: UUID
    actions: list[ProposedAction]
    verdicts: list[PolicyVerdict]
    evidence: list[EvidenceItem] # tool results, kb citations, attachment summaries
    customer_excerpt: str
    risk_reasons: list[str]
    draft_reply: str

# M5.4c (m5b-plan §4.3): the interrupt value of `await_approval` is `{"approval_id": str}` and
# the resume value is the approval id only (ruling C: never a token, never a decision). The
# decision is read from the database after the resume (`approval_requests.status`); `Decision`
# below is the API's request body, not a resume value.
class Decision(BaseModel):
    decision: Literal["approve","edit","reject","takeover"]
    approver_ids: list[UUID]
    edited_actions: list[ProposedAction] | None = None
    reply_text: str | None = None
    comment: str = ""

class GuardReport(BaseModel):
    guard: Literal["grounding","commitments","pii","internal_data","tone","language","injection"]
    passed: bool
    findings: list[str]
```

class SenderIdentity(BaseModel):  # guards.sender (M3.3); frozen, extra="forbid"
    address: str                   # lower-cased From address; "" when From is ambiguous
    verified: bool                 # set only by deterministic code (plan §8), never by a model
    reasons: tuple[str, ...]       # why not verified, in rule order (plan §8); () when verified
    spf_aligned: bool
    dkim_aligned: bool
    contact_id: str | None         # only when verified
    buyer_id: str | None           # only when verified: the acting buyer of THIS message
    matched_contact_id: str | None # the contact found for the address, verified or not
    authserv_id: str               # the authserv-id that was trusted for the decision

M5.4c approval fields of `TicketState` (graph 1.2; per run, reset by `initial_state`; none ever
holds a token): `gate_decisions` (the gate's `{outcome, approvers, reasons}` per proposed action,
for the router), `approval_round` (0, 1, 2; incremented only by `revalidate`'s recorded effect),
`revalidate_mode` (`check` | `rebuild` | None), `approval_id` (the request of the current round),
`approval_outcome` (`approved` | `rejected` | `taken_over`), `executed_actions` (`{round,
action_index, action_type, entity_id, idempotency_key, outcome, result_ids}` per executed action),
`classification_applied` (set by `request_approval`, so `update_ticket` does not apply it twice).
M5.5 (graph 1.2, fields added; m5b-plan §6): `sanctions_screen` (`{hit, matched, list_version}`
of THIS message's working text, set by `identify_sender`'s recorded effect for every message
that is not automatic mail; `matched` = the listed names as written in
`policy/policies/sanctions.yaml`, in file order) and `escalation` (`{reasons, status_reason,
case_file_id, ticket_changed}`, set by `escalate`); both None in a fresh run.
M6.2a (graph 1.2, field added, edges `classify → escalate` and `run_sop → escalate`):
`input_guards` (`{injection: [rule ids], bec: bool, r4: [reason codes]}`, set by `guard_input`
from the working text and the attachment texts for every message that is not automatic mail;
None in a fresh run). Per-run flags added: `injection_suspected` (classify: heuristic OR
classifier; review reason `injection_suspected` → `human_review`), `bec_suspected` (guard_input:
BEC content only, never Reply-To; → `escalate`), `lookalike_domain` (identify_sender; the
identity gets the reason `lookalike_domain` and is unverified), `sanctions_hit` (run_sop on a
destination screen hit; `sanctions_screen` then holds that screen). Review reasons added:
`injection_suspected`, `sanctions_hit` (an SOP run, → `escalate`). Escalation reasons from the
input guards: `payment_details_change`, `legal_or_chargeback` (R4 wording backstop),
`bec_suspected`. Gate reason added: `amount_mismatch_with_verdict` (outcome `block`). The case
file's `payload.signals` lists non-trigger signals: `reply_to_differs` (owner clarification 2),
[] when none. `SopState.destination_screen` (`{hit, matched, list_version}`, set by
`sop_decide` on a hit only).
M6.1 (graph 1.3, fields added; plan §4.1a, §4.6): `draft` (`{draft_id, kind, version}` of the
reply draft `draft_reply` stored, `kind` = `reply` | `clarifying_question` | `decline`) and
`reply_hold` (why `send_gate` held the draft: `unverified_sender` | `send_not_enabled`; every
draft is held in M6.1), and `ticket_actionable` (bool, set by `identify_sender`: the ticket
was agent-actionable when the run started; false keeps the drafter out of the run); all None in
a fresh run. Review reasons added: `unverified_recipient`
(a document asked to be sent to an address that is no verified contact of the buyer; nothing is
proposed), `no_grounding`, `kb_unavailable`, `draft_failed` (`draft_reply`, nothing stored),
`needs_info` with a clarifying question ends `awaiting_customer` / `needs_info`, not
`human_review`. Each SOP call record in `sop_results[i].calls` carries `tool` and `result` (the
tool's content when it answered ok, else null; read by `draft_reply` for `[tool:sN-cM]`
blocks). A `get_order` NotFound for a reference that is another buyer's order (code-only read
`get_reference_scope`) sets the ticket flag `cross_account_reference` once with event
`ticket.cross_account_reference`; the run answers it as not found.
M6.2b (graph 1.3, fields added; plan §4.1a, §4.6, §8): `guard_findings` ([{check, detail,
source}] of the last `guard_output` pass, source `code` | `guard`; [] after a clean pass; the
feedback of the one redraft, details only), `guard_attempts` (int: passes of the drafting round,
0 after a clean pass, 1 after a first failing pass, 2 when the redraft failed too) and
`guard_hold` (`guard_failed` | `guard_unavailable` | `budget_exceeded` | None); [] / 0 / None in a fresh run.
`draft` also carries `status` and `kb_ids` (the chunk ids of the drafter's context). Review
reasons added: `guard_failed` (a second failing pass) and `guard_unavailable` (the Haiku check
failed, timed out or answered outside its schema) and, in live mode, `budget_exceeded` (no
money left for the check); an earlier review reason of the run is kept
instead. Since M8: while actions wait for their approval a hold sets `guard_hold` but no review
reason, and `request_approval` resets the three fields. Event added: `draft.held` {draft_id, reason} also with these reasons.
M6.3 (graph 1.3, field added; plan §4.1b, §4.6): `reply_hold` now holds a reason of
`agent.send_policy.HOLD_PRECEDENCE` (`taken_over`, `escalated`, `human_requested`,
`injection_suspected`, `unverified_sender`, `unverified_recipient`, `reply_rate_limited`,
`decline_review`, `autonomy_review`) from `send_gate`, or `send_failed` / `reply_uncertain` from
`send_reply`; None when the draft was sent. `reply_sent` (`{outbound_id}` of the reply
`send_reply` sent in this run; None otherwise; reset by every fresh run). Every hold goes to
`human_review`: the ticket's reason is the run's own when it names a human-needed condition
(anything but none, `needs_info`, `reply_required`), else the hold reason; the state's
`review_reason` is not changed by a hold. A SENT clarifying
question ends `awaiting_customer` / `needs_info`; a sent reply or decline resolves the ticket
where the status machine allows. Review reasons added: the hold reasons above, `send_failed`,
`reply_uncertain` (+ ticket flag `reply_uncertain`), `human_requested` (the HUMAN latch in
`identify_sender`: ticket flag `human_requested`, in `NOT_ACTIONABLE_FLAGS`). `send_not_enabled`
is no longer written.

```python
class Paragraph(BaseModel):          # agent.drafting.models, extra keys forbidden
    subtask: str                     # an intent of the run's subtasks
    text: str
    citations: list[str] = []        # ids of [tool:...] / [kb:...] blocks of the context

class Commitment(BaseModel):
    kind: str
    amount_minor: StrictInt | None = None
    currency: str | None = None      # ISO-4217

class DraftOutput(BaseModel):        # the drafter's structured output (json_schema)
    language: str                    # ISO 639-1, the reply language
    paragraphs: list[Paragraph]      # 1..12
    commitments: list[Commitment] = []

# M6.5 (owner rulings 2026-12-21): Paragraph.decline: Literal["internal_data"] | None (required;
# code writes the sentence, agent.drafting.decline); DraftOutput.handoff:
# Literal["conflicting_records", "missing_data", "needs_specialist"] | None (required).

class KbDraftOutput(DraftOutput):    # M6.4: a KB-only draft (extra="forbid")
    coverage: Literal["answered", "partly", "not_covered"]   # required
```
A draft is KB-only (M6.4, KB end-to-end dev round 2) when `needs_kb` holds and the run has no
tool result, no verdict and no executed action: the drafter is asked `KbDraftOutput`, and its
system message is the `draft_reply` prompt followed by the addendum `draft_reply_kb_only`. Every
other draft is asked `DraftOutput` (schema unchanged) with the plain system message.
`not_covered`: no `reply_drafts` row, no output guard, no outbound; `review_reason`
`no_grounding` (→ `human_review` / `no_grounding`) and event `draft.not_covered`
{message_id, coverage} (actor `agent`). `answered` and `partly` take the normal path, and
`draft.created` then carries `coverage` too.

M6.5 (owner rulings 2026-12-21). Review reasons `conflicting_records`, `missing_data`,
`needs_specialist` (a draft's handoff; the ticket ends `human_review` with it); event
`ticket.handoff` {message_id, reason, pool: "specialist"} (actor `system`) and notification
`pool:specialist` / kind `handoff` (migration 0011), once per message; code finding
`follow_up_without_handoff`. Citable ids besides `tool:` and `kb:`: `verdict:<intent>`,
`derived:open_balance:<invoice>`, `not_found:<reference>` (code-built JSON lines in the context;
the draft record in `TicketState.draft` carries `handoff`, `pre_handoff_reason` and `facts`
[{tag, content}] for `guard_output`). An SOP call record of `get_order` carries `reference` (a
plain id); an SOP result may carry `order_ambiguous` or `order_withheld` (true: no tool block of
that run reaches the drafter).
Idempotency keys of round r >= 1 are `sha256(json([ns, ticket, message, ordinal, action_type,
entity_id, r]))`; round 0 keeps the M5a formula (`agent.sop.keys.idempotency_key`). One
LangGraph thread per message run: `thread_id = f"{ticket_id}:{message_id}"`.

`TicketState.sender` is the `SenderIdentity` (as a plain dict) of the message being processed
in this run: set by `identify_sender`, never read from an earlier message of the thread or from
the ticket. `TicketState.flags` are per-run flags (e.g. `unverified_sender`); ticket flags
(`cross_account_reference`, `unverified_reply`, `attachment_quarantined`, `tool_not_allowed`,
`lookup_unavailable`, `unverified_sender`, M5b: `review_requested`, `write_unconfirmed`,
`sanctions_hit`, `escalation_signal`, `holding_reply_uncertain`, `processing_stuck`; M6.2a:
`injection_suspected`, `bec_suspected`, `lookalike_domain`) live in `tickets.flags`. `sanctions_hit`, `bec_suspected` and `escalation_signal` make a ticket not
agent-actionable (`common.tickets.actionable.NOT_ACTIONABLE_FLAGS`). `TicketState.may_change_ticket` (bool, set by `identify_sender`; owner ruling
2026-12-17) is false when the message threads onto an existing ticket and its sender is not a
verified contact of the ticket's buyer: no node of that run changes the ticket's status,
priority, due time, intent or `updated_at`. The creating message is exempt only while the
ticket has no buyer; `true` does not by itself open `human_review → triaged`, which needs a
verified contact of the ticket's buyer. Absent means automatic mail (never identified), which
changes a ticket only by closing the one it created.

```python
class RunIdentity(BaseModel):  # agent.tools.mcp_caller (M3.6); frozen, extra="forbid"
    ticket_id: str
    message_id: str               # the message processed in THIS run
    sender_verified: bool         # strict bool
    acting_buyer_id: str | None   # set exactly when sender_verified (else a validation error)

class ProposedToolCall(BaseModel):  # what a model may propose; frozen, extra="forbid"
    name: str
    arguments: dict[str, Any]     # no identity, `_meta`, approval token or idempotency key
```
`RunIdentity` is not stored in the state: `run_identity_from_state(state)` derives it from
`ticket_id`, `message_id` and `sender` only (`sender["verified"] is True` with a buyer id, else
unverified without a buyer). It is the only source of a tool call's `_meta` (plan §7): `ticket_id`,
`sender_verified`, and `acting_buyer_id` only when verified. `RunResult.state` is the final
graph state as a read-only mapping.

`TicketState.sop_results` (M5.2, set by `run_sop`; reset by every fresh run): one entry per
subtask whose SOP ran, in plan order — `{sop_id, sop_version, intent, ordinal, path (the
subgraph's node names in order), calls, facts, verdict, ask_for, review_reason}`. `calls` holds
one `{call_id, name, outcome, error_type}` per model-proposed call, sent or refused: `outcome`
`ok | error | refused`; `error_type` is the MCP error type for `error` (`Unavailable` also for a
timeout, a transport failure or no transport) and the refusal reason for `refused`
(`tool_not_allowed` — the caller's `not_allowed` —, `reserved_key`, `unknown_tool`,
`invalid_arguments`). The ticket and run flag `tool_not_allowed` is set only when the refused tool
is not a known read tool; a refused read tool leaves only the event (M10.6). `facts` maps a fact name to the typed result of the read tool that
yields it (`policy.sops.registry.TOOL_FACTS`, e.g. `get_order` → `order`) or to a short
statement of the buyer for a fact only the buyer can state (`BUYER_FACTS`, read by
`sop_extract`); an ERP fact never comes from a model. `verdict` is the `PolicyVerdict` as JSON
(None for `policy_id: none`); `ask_for` lists what is missing when the reason is `needs_info`.
`TicketState.proposed_actions` (M5.2, reset per run): the `ProposedAction`s of the SOP runs as
JSON, each with `sop_ordinal` (index into `sop_results`), gated by `risk_gate`; empty in M5.2
part 1 (no SOP declares an action yet).

`SopState` (`agent.sop.state`, the `run_sop` subgraph): the run's `ticket_id`, `message_id`,
`sender` (identity of the message being processed: `run_identity_from_state` reads it as from
`TicketState`), the subtask (`ordinal`, `intent`, `sop_id`, `sop_version`), the gather
transcript (proposals and results as the model saw them, results inside
`<untrusted_tool_result>` blocks), `pending`, `turns`, `calls`, `digests` (hashes of the
successful results: "new facts"), `facts`, `budget` (`tool_calls`, `idle_turns` and the SOP's
limits), `tool_not_allowed` (a refused write tool, M10.6), `review_reason`, `verdict`, `ask_for`, `proposed_actions`. Every
field is replaced by the node that changes it (no reducer), so a node's recorded effect is its
whole update.

`TicketState` (LangGraph `TypedDict` with reducers) — fields listed in plan §4.2.
`graph_version: str` is stored at run start; resumes check compatibility. M5.1b: it is
`agent.pipeline.GRAPH_VERSION` ("MAJOR.MINOR"); a pending run is resumed only under the same
MAJOR, otherwise it goes to `human_review` with reason `graph_version_incompatible` (plan §4.6).
Every fresh run sets every per-run field (`agent.pipeline.initial_state`: `path` and `flags`
are overwritten, `may_change_ticket` starts as `None`, i.e. undecided like absent). The state
is checkpointed (schema `lg_checkpoints`); it never holds an approval token, a session or an
ORM object.
