"""Request and response models of the console API (M7.B2; contracts/openapi-console.json).

Every model forbids extra keys, so a response that carries a field the contract does not name
fails its test. A key with a default may be absent; every other key is always sent, also when its
value is null. FastAPI documents these models but does not check a returned `JSONResponse`
against them: `tests/fakes/console_contract.py` does that for every console response of the
API tests.

A `Literal` is used only where the database has a CHECK constraint or the code a closed set;
`status_reason`, `flags` and event types are open sets (a screen shows an unknown value as it is).

Text of an email, a draft or a photo description is untrusted: plain text, never markup.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    SecretStr,
    StrictBool,
    StrictInt,
    model_validator,
)

from agent.classification import Classification
from agent.normalize.enrich import VisionSummary
from common.money import Money

Role = Literal["specialist", "supervisor", "finance", "compliance", "admin"]
KeyRole = Literal["supervisor", "finance"]
DemoPersonId = Literal["sam", "fei"]
Tier = Literal["R1", "R2", "R3"]
RequestStatus = Literal[
    "awaiting_approval", "approved", "rejected", "taken_over", "voided", "expired", "consumed"
]
ClosureReason = Literal[
    "version_changed",
    "verdict_changed",
    "approvers_changed",
    "policy_rejects",
    "amount_above_eligible",
    "ticket_not_actionable",
    "erp_unavailable",
    "token_expired",
    "token_spent",
    "execution_conflict",
    "all_actions_executed",
    "execution_refused",
    "execution_unconfirmed",
]
PolicyDecision = Literal["auto_approve", "needs_approval", "reject", "needs_info", "escalate"]
DecisionKind = Literal["approve", "edit", "reject", "takeover"]
ActionType = Literal[
    "send_document",
    "create_claim",
    "request_order_change",
    "cancel_order",
    "create_rma",
    "update_contact",
    "issue_credit_note",
    "issue_refund",
]
TicketStatusName = Literal[
    "new",
    "triaged",
    "in_progress",
    "awaiting_approval",
    "awaiting_customer",
    "resolved",
    "closed",
    "escalated",
    "human_review",
    "reopened",
]
Priority = Literal["low", "normal", "high", "critical"]
DraftKind = Literal["reply", "clarifying_question", "decline"]
CitationKind = Literal["kb", "tool", "verdict", "derived", "not_found", "executed"]
DraftStatus = Literal["ready", "held", "superseded", "approved", "released", "discarded"]
DeliveryStatus = Literal["pending", "sending", "sent", "failed"]
TicketQueue = Literal["to_do", "review", "specialist", "awaiting_approval", "escalated", "mine"]
WaitsFor = Literal["compliance", "approval", "specialist", "held_reply", "review"]
ActorType = Literal["user", "agent", "system"]

ErrorCode = Literal[
    "unauthenticated",
    "validation_error",
    "origin_not_allowed",
    "role_not_permitted",
    "requester_cannot_approve",
    "no_missing_key_for_role",
    "distinct_approvers_required",
    "not_found",
    "not_pending",
    "stale_revision",
    "ticket_not_actionable",
    "stale_draft",
    "not_held",
    "not_releasable",
    "not_discardable",
    "newer_message",
    "ticket_closed",
    "reply_in_progress",
    "new_message",
    "no_verified_address",
    "reply_exists",
    "draft_in_progress",
    "too_many_drafts",
    "draft_not_usable",
    "not_ticket_owner",
    "already_decided",
    "edit_not_allowed",
    "edit_currency_mismatch",
    "invalid_amount",
    "edit_exceeds_proposed_amount",
    "edit_rejected_by_policy",
    "reply_text_rejected",
    "mint_failed",
    "mint_refused",
    "not_in_public_demo",
    "too_many_requests",
    "demo_not_ready",
]

MAX_COMMENT_CHARS = 1000
MAX_REPLY_TEXT_CHARS = 20_000
MAX_CONFIRMED = 20
MAX_INSTRUCTION_CHARS = 500
MAX_PHOTO_BASE64 = 7_000_000  # 5 MB


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- shared -----------------------------------------------------------------------------------
class Finding(_Model):
    """One finding of a check of a reply text: the name of the check and what it found."""

    check: str
    detail: str
    source: Literal["code", "guard"] | None = Field(
        default=None, description="Who found it; absent in the findings of an error."
    )


class TextFinding(_Model):
    """What a code check says about a text a person wrote for the buyer."""

    check: str
    detail: str = Field(description="In plain words: what is wrong and what to change.")
    effect: Literal["block", "warning"] = Field(
        description="`block`: the text is not accepted like this. `warning`: check it; it may go."
    )
    passage: str | None = Field(description="The place as written in the text, when it has one.")
    confirmable: Money | None = Field(
        default=None,
        description="The promised amount, when this person may confirm it (`confirmed_amounts`).",
    )


class ErrorBody(_Model):
    """The body of every error. `error` is the code; the other keys belong to single codes and
    are absent otherwise. Only `reply_text_rejected` repeats parts of what the client sent: the
    passages of the text that a person has to change."""

    error: ErrorCode
    status: str | None = Field(
        default=None,
        description="`not_pending`: the request's effective status."
        " `already_decided`: `released` or `discarded`.",
    )
    revision: StrictInt | None = Field(
        default=None, description="`stale_revision`: the current revision."
    )
    reason: str | None = Field(
        default=None,
        description="`not_releasable`, `not_discardable`: the hold reason that forbids it.",
    )
    findings: list[TextFinding] | None = Field(
        default=None,
        description="`reply_text_rejected`: everything the checks found, the blocks first.",
    )
    decision: PolicyDecision | None = Field(
        default=None, description="`edit_rejected_by_policy`: the verdict on the edited amount."
    )
    rule_ids: list[str] | None = Field(
        default=None, description="`edit_rejected_by_policy`: the rules of that verdict."
    )


class KbSource(_Model):
    """The passage of our own documents behind a `kb` citation, as stored now."""

    doc_id: str = Field(description="Stable name of the document, from the citation's id.")
    version: str = Field(description="The cited version, from the citation's id.")
    title: str | None = Field(description="Null when this version is no longer stored.")
    section: list[str] | None = Field(
        description="Headings from the outermost to the innermost, without the title; empty for"
        " the introduction. Null when the passage is no longer stored."
    )


class Citation(_Model):
    """One source the drafter named for the text. Nothing here says that the source supports the
    text: that is for the approver to judge."""

    id: str = Field(
        description="As stored, `<kind>:<rest>`; unique in the draft. The rest of a `not_found`"
        " id is as the buyer wrote it (untrusted text)."
    )
    kind: CitationKind = Field(
        description="`kb`: a passage of our documents. `tool`: the result of a tool call."
        " `verdict`: the policy verdict of an intent. `derived`: an open balance computed by code."
        " `not_found`: a reference with no record. `executed`: an action that was carried out."
    )
    kb: KbSource | None = Field(description="Only for `kb`; null for every other kind.")


class PhotoSummary(VisionSummary):
    """What the vision model saw in a photo (model output, untrusted text)."""


# --- sign-in ----------------------------------------------------------------------------------
class LoginBody(_Model):
    access_token: SecretStr = Field(
        description="The personal access token. A malformed, unknown, expired or revoked token and"
        " an inactive user all give the same 401."
    )


class SessionUser(_Model):
    """The signed-in person. Never a token or a session id."""

    user_id: UUID
    name: str
    roles: list[Role]


class DemoPerson(_Model):
    person: DemoPersonId
    name: str
    role: KeyRole


class PublicDemo(_Model):
    """The public demo: recorded answers, a fictional company, a new start every hour."""

    on: bool
    people: list[DemoPerson] = Field(description="Who a visitor can sign in as; empty when off.")
    next_reset_at: datetime | None


class DemoSignInBody(_Model):
    person: DemoPersonId


# --- approvals --------------------------------------------------------------------------------
class ApprovalQueueItem(_Model):
    id: UUID
    ticket_id: UUID
    ticket_no: StrictInt
    round: StrictInt = Field(description="0, 1 or 2.")
    tier: Tier
    revision: StrictInt
    approvers_required: list[KeyRole]
    keys_given: list[KeyRole] = Field(description="Roles whose key counts now.")
    keys_missing: list[KeyRole]
    assigned_to: str = Field(description="`pool:<role>`.")
    due_at: datetime
    overdue: StrictBool = Field(
        description="Set by the server: due and still waiting for a decision."
    )
    status: RequestStatus
    ticket_flags: list[str] = Field(
        description="The ticket's flags now, for the risk reasons; `example` marks demo data."
    )


class ApprovalQueue(_Model):
    items: list[ApprovalQueueItem] = Field(description="At most 500, the earliest `due_at` first.")


class ActionPayload(BaseModel):
    """The arguments of the tool call; the keys depend on `action_type`."""

    model_config = ConfigDict(extra="allow")

    amount: Money | None = Field(
        default=None, description="Only on `issue_credit_note` and `issue_refund`."
    )


class VersionSource(_Model):
    tool: str
    args: dict[str, Any]


class ApprovalAction(_Model):
    """A proposed action (contracts/agent-state.md `ProposedAction`)."""

    action_type: ActionType
    tier: Tier
    so_no: str | None = Field(description="The sales order; null for a contact change.")
    sop_ordinal: StrictInt
    payload: ActionPayload
    expected_version: str | None
    approval_version: str | None
    payload_hash: str
    idempotency_key: str
    rationale: str
    version_source: VersionSource | None = None
    follow_up: Literal["money"] | None = Field(
        default=None, description="`money`: a money action follows once this claim exists."
    )


class Verdict(_Model):
    """The policy engine's verdict on the action at the same index."""

    policy_id: str
    policy_version: str
    decision: PolicyDecision
    approvers: list[str]
    approval_level: str | None
    rule_ids: list[str]
    computed: dict[str, Money | StrictBool | StrictInt | str] = Field(
        description="The facts the rules computed (amounts, days, rates); a decimal or a date is"
        " a string."
    )
    reasons: list[str]
    resolution: str | None
    ask_for: list[str]


class DecidedAmount(_Model):
    amount_minor: StrictInt
    currency: str


class DecidedEdit(_Model):
    action_index: StrictInt
    amount: DecidedAmount


class ApprovalDecisionRow(_Model):
    id: UUID
    revision: StrictInt = Field(
        description="A key counts for this revision only; an edit starts a new one."
    )
    user_id: UUID
    user_name: str
    decision: DecisionKind
    role_key: KeyRole | None = Field(description="The key given; null for reject and takeover.")
    edited_action: DecidedEdit | None
    policy_version: str | None
    comment: str
    at: datetime
    replaces_decision_id: UUID | None


class DraftReply(_Model):
    """The latest draft of the request's message that is not superseded."""

    draft_id: UUID
    version: StrictInt
    kind: DraftKind
    language: str
    subject: str
    body_text: str
    status: DraftStatus
    findings: list[Finding]
    citations: list[Citation] = Field(
        description="In the order of the text; empty for a text an approver wrote."
    )


class ApprovalPhoto(_Model):
    attachment_id: UUID
    filename: str
    summary: PhotoSummary | None


class ApprovalDetail(_Model):
    id: UUID
    ticket_id: UUID
    ticket_no: StrictInt
    message_id: UUID = Field(
        description="The buyer message the request belongs to; its text is in `messages` of"
        " `GET /v1/tickets/{ticket_id}`."
    )
    round: StrictInt
    tier: Tier
    status: RequestStatus
    closure_reason: ClosureReason | None
    revision: StrictInt = Field(description="Send it back with the decision.")
    approvers_required: list[KeyRole]
    keys_given: list[KeyRole]
    keys_missing: list[KeyRole]
    assigned_to: str
    requested_at: datetime
    due_at: datetime
    overdue: StrictBool
    decided_at: datetime | None
    ticket_flags: list[str] = Field(
        description="The ticket's flags now. With `verdicts[].reasons` they are the risk reasons;"
        " `example` marks demo data."
    )
    effect: str = Field(
        description="One English sentence: what the approval does and whether money moves. `Step x"
        " of 2` when a claim is registered first and its money action is a request of its own."
    )
    actions: list[ApprovalAction] = Field(description="As approved once edited, else proposed.")
    proposed_actions: list[ApprovalAction] = Field(
        description="As the agent proposed them: the upper limit of an edited amount."
    )
    verdicts: list[Verdict | None] = Field(
        description="By action index; null for an action without a policy. The verdict on the"
        " proposed amount: an edit does not change it."
    )
    decisions: list[ApprovalDecisionRow] = Field(description="Of every revision, oldest first.")
    draft_reply: DraftReply | None
    photos: list[ApprovalPhoto]


class DecisionPending(_Model):
    """A key was given; another role's key is missing."""

    approval_id: UUID
    status: Literal["awaiting_approval"]
    revision: StrictInt
    keys_missing: list[KeyRole]


class DecisionApproved(_Model):
    approval_id: UUID
    status: Literal["approved"]
    revision: StrictInt
    keys_missing: list[KeyRole] = Field(description="Always empty.")
    resume_enqueued: StrictBool = Field(
        description="False: the decision stands, the worker picks it up later."
    )


class DecisionEnded(_Model):
    approval_id: UUID
    status: Literal["rejected", "taken_over"]
    resume_enqueued: StrictBool


class DecisionResult(
    RootModel[
        Annotated[DecisionPending | DecisionApproved | DecisionEnded, Field(discriminator="status")]
    ]
):
    """By `status`."""


# --- tickets ----------------------------------------------------------------------------------
class Assignee(_Model):
    user_id: str
    name: str | None = Field(description="Null when no user has this id.")


class TicketSummary(_Model):
    id: UUID
    ticket_no: StrictInt = Field(description="Shown as `HL-#<ticket_no>`.")
    status: TicketStatusName
    status_reason: str | None
    flags: list[str]
    priority: Priority | None
    primary_intent: str | None
    assignee: Assignee | None
    sla_due_at: datetime | None
    overdue: StrictBool = Field(
        description="Set by the server: `sla_due_at` has passed and the ticket is neither"
        " `resolved` nor `closed`."
    )
    has_held_reply: StrictBool = Field(description="`held_reply` of the ticket is not null.")
    new_message: StrictBool = Field(
        description="A message came after a person took the ticket and after the last reply."
        " False without an assignee."
    )
    waits_for: WaitsFor | None = Field(
        description="What a ticket of the queue `to_do` waits for; null for every other ticket."
    )
    created_at: datetime
    updated_at: datetime


class TicketCounts(_Model):
    to_do: StrictInt
    mine: StrictInt


class TicketList(_Model):
    items: list[TicketSummary] = Field(
        description="Highest `ticket_no` first, 50 per page. In the queue `mine` those with a new"
        " message come first."
    )
    next_cursor: str | None = Field(description="Null on the last page.")
    counts: TicketCounts = Field(description="All tickets of the two queues, without a filter.")


class MessageAttachment(_Model):
    """A name and a summary. A photo that is not quarantined is served by `tickets_image`; there
    is no other download."""

    id: UUID
    filename: str
    mime: str
    size: StrictInt
    quarantined: StrictBool
    quarantine_reason: str | None
    summary: PhotoSummary | None = Field(description="Only for a photo the vision model read.")


class TicketMessage(_Model):
    id: UUID
    direction: Literal["inbound", "outbound"]
    channel: str
    from_addr: str
    to_addrs: list[str]
    subject: str | None
    body_text: str | None
    body_en: str | None = Field(description="The English working text of the newest part.")
    translated: StrictBool = Field(
        description="`body_en` was made by a model. False for a mail in English: it is a copy."
    )
    language: str | None
    received_at: datetime = Field(description="For an outbound message: when it was sent.")
    processed_at: datetime | None = Field(description="Null while the worker is not done.")
    sender_verified: StrictBool | None = Field(description="Null for an outbound message.")
    from_ticket_buyer: StrictBool | None = Field(
        description="The verified sender is a contact of this ticket's buyer; label any other"
        " inbound message. Null for an outbound message."
    )
    verification_reasons: list[str] = Field(
        description="Why an inbound sender is not verified; empty until the worker checked it."
    )
    classification: Classification | None
    attachments: list[MessageAttachment]


class Actor(_Model):
    type: ActorType
    user_id: UUID | None = Field(description="Only for `user`.")
    name: str | None = Field(description="Only for `user`.")


class DraftDelivery(_Model):
    status: DeliveryStatus
    sent_at: datetime | None


class TicketDraft(_Model):
    """One version of a reply; its text never changes."""

    id: UUID
    message_id: UUID
    version: StrictInt = Field(description="Counts per message, not per ticket.")
    kind: DraftKind
    status: DraftStatus = Field(
        description="No `sent`: `delivery` says whether it went out. An approver's text stays"
        " `approved` when it is held."
    )
    language: str
    subject: str
    body_text: str
    author: Actor
    created_at: datetime
    findings: list[Finding]
    citations: list[Citation] = Field(
        description="In the order of the text; empty for a text an approver wrote."
    )
    delivery: DraftDelivery | None = Field(description="Null until a send was started.")


class ReleaseBlock(_Model):
    """The error a release would get now."""

    code: Literal["not_held", "not_releasable", "newer_message"]
    reason: str | None = Field(description="`not_releasable`: the reason that forbids it.")


class HeldReply(_Model):
    """The ticket's newest draft when it is held and nobody has decided it."""

    draft_id: UUID
    message_id: UUID
    reason: str = Field(description="From the draft's last `draft.held` event.")
    held_at: datetime
    to_addr: str | None = Field(
        description="The verified address a release would send to. Null when there is none: then"
        " it is not releasable."
    )
    release_blocked_by: ReleaseBlock | None = Field(
        description="Null: a specialist or a supervisor may release it. The release checks again."
    )
    can_discard: StrictBool


class TicketApproval(_Model):
    """A summary, also for people who may not open the approval itself."""

    id: UUID
    message_id: UUID
    round: StrictInt
    tier: Tier
    status: RequestStatus
    closure_reason: ClosureReason | None
    revision: StrictInt
    action_types: list[ActionType]
    approvers_required: list[KeyRole]
    keys_given: list[KeyRole]
    keys_missing: list[KeyRole]
    requested_at: datetime
    due_at: datetime
    overdue: StrictBool
    decided_at: datetime | None


class ExecutedAction(_Model):
    """One `action.executed` event: also a write that failed (`outcome` other than `ok`)."""

    event_id: StrictInt
    at: datetime
    approval_id: UUID | None = Field(description="Null for an action that needed no approval.")
    round: StrictInt
    action_index: StrictInt
    action_type: ActionType
    entity_id: str | None
    outcome: str
    error_type: str | None
    code: str | None
    result_ids: dict[str, StrictInt | str]


class CaseIntent(_Model):
    intent: str | None
    confidence: float | None


class CaseIntents(_Model):
    primary: CaseIntent
    secondary: list[CaseIntent]


class CaseSender(_Model):
    from_header: str | None
    reply_to: str | None
    verified: StrictBool
    verification_reasons: list[str]


class CaseEntities(_Model):
    so_numbers: list[str]
    po_numbers: list[str]
    invoice_numbers: list[str]
    bl_numbers: list[str]
    container_numbers: list[str]


class CaseAction(_Model):
    action_type: str | None
    tier: str | None
    entity_id: str | None
    amount: Money | None = Field(description="Null: moves no money, or stored before M8.8.")


class CaseVerdict(_Model):
    policy_id: str | None
    policy_version: str | None
    decision: str | None
    rule_ids: list[str]


class CaseFile(_Model):
    """The escalation case file of one message. Not every key of the stored file is here."""

    id: UUID
    message_id: UUID
    created_at: datetime
    reasons: list[str]
    flags: list[str]
    signals: list[str]
    intents: CaseIntents | None
    sender: CaseSender
    entities: CaseEntities
    proposed_actions: list[CaseAction]
    verdicts: list[CaseVerdict]


class CaseFiles(_Model):
    count: StrictInt = Field(description="How many exist, for every role.")
    items: list[CaseFile] | None = Field(
        description="Only for supervisor, compliance and admin; null for the other roles."
    )


class TicketDetail(TicketSummary):
    read_at: datetime = Field(
        description="The service's clock at this answer: the age of something counts to it."
    )
    language: str | None
    buyer_id: str | None = Field(description="Null until a verified contact wrote.")
    buyer_name: str | None = Field(
        description="The company; null when it is not known here. Known are the buyers of the demo."
    )
    escalated_to: Literal["compliance"] | None
    messages: list[TicketMessage] = Field(description="Oldest first.")
    drafts: list[TicketDraft] = Field(description="Every version, oldest first.")
    held_reply: HeldReply | None
    approvals: list[TicketApproval] = Field(description="Oldest first.")
    executed_actions: list[ExecutedAction] = Field(description="In event order.")
    case_files: CaseFiles


class TicketEventItem(_Model):
    id: StrictInt
    type: str
    actor: Actor
    at: datetime
    payload: dict[str, Any] = Field(
        description="Ids, codes, amounts and versions: the keys rest-api.md allows for the type"
        " (`What the audit trail shows`); empty for a type it does not name."
    )
    policy_version: str | None
    trace_id: str | None = Field(description="Null when tracing was off, and for the API's events.")
    trace_url: str | None = Field(description="The trace in Langfuse; null when it is off.")


class TicketEventList(_Model):
    items: list[TicketEventItem] = Field(
        description="Ascending `id`, 100 per page. Sort by `id`, not by time."
    )
    next_cursor: str | None = Field(description="Null on the last page.")


class TakeoverResult(_Model):
    ticket_id: UUID
    status: TicketStatusName
    assignee_id: str
    open_approvals: list[UUID] = Field(description="The pending requests this takeover ended.")
    resume_enqueued: StrictBool | None = Field(
        default=None, description="Absent when no request was ended."
    )


def _storable(value: str) -> str:
    """What the database can keep, else a 422."""
    if "\x00" in value:
        raise ValueError("the text contains a NUL character")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("the text contains a lone surrogate") from None
    return value


Comment = Annotated[str, Field(max_length=MAX_COMMENT_CHARS), AfterValidator(_storable)]
Instruction = Annotated[str, Field(max_length=MAX_INSTRUCTION_CHARS), AfterValidator(_storable)]
ReplyText = Annotated[str, Field(max_length=MAX_REPLY_TEXT_CHARS), AfterValidator(_storable)]


class ReplyDecisionBody(_Model):
    """`{}` is a valid body."""

    comment: Comment = ""


class ReleaseBody(ReplyDecisionBody):
    """`{}` is a valid body and releases the reply as it is."""

    reply_text: ReplyText | None = Field(
        default=None,
        description="The changed text, without the signature: the service puts it back.",
    )
    confirmed_amounts: list[Money] = Field(
        default=[],
        max_length=MAX_CONFIRMED,
        description="Promised amounts the person confirms: only those a finding names as"
        " `confirmable`.",
    )


class ReplyCheckBody(_Model):
    """A text and where it would go: with `approval_id` the approval of that request, with
    `draft_id` the release of that draft, with neither an own reply of the ticket's owner."""

    reply_text: ReplyText
    approval_id: UUID | None = None
    draft_id: UUID | None = None


class ReplyCheckResult(_Model):
    """Nothing is written. The request that sends the text checks it again."""

    findings: list[TextFinding] = Field(description="The blocks first; empty: nothing found.")
    model_check: Literal["checked", "not_checked"] = Field(
        description="`not_checked`: the model gave no answer, or a finding blocks the text already."
    )
    model_findings: list[Finding] = Field(description="Advice of the model check, never a block.")


class ReplyTarget(_Model):
    """Where an own reply goes; both null: the ticket has no message of a verified contact, so
    nothing can be sent."""

    message_id: UUID | None = Field(description="The newest message of the verified contact.")
    to_addr: str | None


class OwnReplyBody(_Model):
    reply_id: UUID = Field(
        description="Made by the page, once for a reply: sending it again sends no second mail."
    )
    message_id: UUID = Field(description="The message it answers, from `reply-target`.")
    reply_text: ReplyText = Field(description="Without a signature: the service adds ours.")
    confirmed_amounts: list[Money] = Field(default=[], max_length=MAX_CONFIRMED)
    suggestion_id: UUID | None = Field(
        default=None,
        description="The requested draft the text began with; the signature then says that AI"
        " helped and that a person checked it.",
    )


class DraftRequestBody(_Model):
    """`{}` is a valid body."""

    instruction: Instruction = Field(
        default="", description="What the reply shall say. It approves no amount and no date."
    )


def _one_line(value: str) -> str:
    return " ".join(_storable(value).split())


class LiveMode(_Model):
    """`make demo-live`: real models answer, for a limited amount of money per UTC day."""

    on: bool
    spent: Money | None = Field(
        description="Of the live calls of today. Null when live mode is off, or when the cost file"
        " cannot be read; then no call is made."
    )
    limit: Money | None
    used_up: bool = Field(description="What is left may not pay for one more call.")
    resets_at: datetime | None = Field(description="When the next day of the limit begins.")


class LiveOrder(_Model):
    po_no: str
    state: str = Field(description="At the start of the demo, in plain words.")


class LiveTicket(_Model):
    ticket_id: UUID
    ticket_no: StrictInt
    subject: str | None


class LiveBuyer(_Model):
    buyer_id: str
    name: str
    contact: str
    email: str
    orders: list[LiveOrder]
    tickets: list[LiveTicket] = Field(description="Not closed, newest first; a mail can go on one.")


class LiveBuyerList(_Model):
    items: list[LiveBuyer]


class LiveMailBody(_Model):
    """A mail written as a buyer. The text is untrusted, as in every mail."""

    buyer_id: str
    ticket_id: UUID | None = Field(default=None, description="The conversation it belongs to.")
    subject: Annotated[str, Field(max_length=200), AfterValidator(_one_line)]
    text: Annotated[str, Field(min_length=1, max_length=20_000), AfterValidator(_storable)]
    photo: Annotated[str, Field(max_length=MAX_PHOTO_BASE64)] | None = Field(
        default=None, description="One JPEG or PNG of at most 5 MB, as base64."
    )


class LiveMailResult(_Model):
    ticket_id: UUID
    ticket_no: StrictInt


class DraftRequest(_Model):
    """A draft a person asked for. It is never sent; the person sends an own reply."""

    id: UUID
    message_id: UUID = Field(description="The message it answers.")
    status: Literal["queued", "ready", "failed"]
    reason: (
        Literal[
            "model_unavailable",
            "budget_exceeded",
            "not_recorded",
            "draft_failed",
            "timed_out",
            "not_queued",
        ]
        | None
    ) = Field(description="Why there is no draft; `not_recorded`: the demo has no answer for it.")
    language: str | None
    body_text: str | None = Field(description="Without a signature. Null until `ready`.")
    findings: list[Finding] = Field(description="Advice of the checks; they stop nothing.")


class SenderCheckResult(_Model):
    checked: StrictBool = Field(description="False: no answer in time, or nothing to check.")
    can_reply: StrictBool = Field(description="A reply has a verified address to go to.")
    reasons: list[str] = Field(description="Why the sender is not verified for this ticket.")


class CloseBody(_Model):
    reason: Literal[
        "answered", "solved_elsewhere", "duplicate", "spam", "no_answer_needed", "other"
    ]
    text: Comment = Field(default="", description="A note; required with `other`.")
    last_message_id: UUID | None = Field(
        default=None,
        description="The newest inbound message the person has seen. With a newer one: 409"
        " `new_message`.",
    )

    @model_validator(mode="after")
    def _other_says_why(self) -> CloseBody:
        if self.reason == "other" and not self.text.strip():
            raise ValueError("`other` needs a text")
        return self


class CloseResult(_Model):
    ticket_id: UUID
    status: Literal["closed"]


class ReleaseResult(_Model):
    """The same answer when the release is repeated while the draft is `released`."""

    draft_id: UUID = Field(description="The released version: a new one when the text changed.")
    status: Literal["released"]
    send_enqueued: StrictBool = Field(
        description="False: the decision stands, but the send is not queued; release again."
    )


class DiscardResult(_Model):
    draft_id: UUID
    status: Literal["discarded"]
