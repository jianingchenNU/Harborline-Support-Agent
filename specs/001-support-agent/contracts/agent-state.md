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

`TicketState.sender` is the `SenderIdentity` (as a plain dict) of the message being processed
in this run: set by `identify_sender`, never read from an earlier message of the thread or from
the ticket. `TicketState.flags` are per-run flags (e.g. `unverified_sender`); ticket flags
(`cross_account_reference`, `unverified_reply`, `attachment_quarantined`) live in
`tickets.flags`. `TicketState.may_change_ticket` (bool, set by `identify_sender`; owner ruling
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

`TicketState` (LangGraph `TypedDict` with reducers) — fields listed in plan §4.2.
`graph_version: str` is stored at run start; resumes check compatibility. M5.1b: it is
`agent.pipeline.GRAPH_VERSION` ("MAJOR.MINOR"); a pending run is resumed only under the same
MAJOR, otherwise it goes to `human_review` with reason `graph_version_incompatible` (plan §4.6).
Every fresh run sets every per-run field (`agent.pipeline.initial_state`: `path` and `flags`
are overwritten, `may_change_ticket` starts as `None`, i.e. undecided like absent). The state
is checkpointed (schema `lg_checkpoints`); it never holds an approval token, a session or an
ORM object.
