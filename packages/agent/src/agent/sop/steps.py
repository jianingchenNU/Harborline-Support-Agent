"""Nodes `sop_start`, `sop_extract`, `sop_decide` and `sop_propose` of the SOP subgraph
(plan §4.3; M5.2). `sop_gather` and `sop_call_tool` have their own modules.

- `sop_start` writes `sop.started` {message_id, sop_id, sop_version, subtask} (actor `system`:
  the registry lookup is deterministic code, owner ruling 1) once per subtask, through
  `node_effect`. It stops the SOP at once, deterministically and before any model is asked:
  - `unverified_sender`: the sender is not verified and the SOP requires a fact only a tool
    yields (account data an unverified sender never gets, constitution IX). Owner ruling
    2026-12-19: "unverified sender gets its own reason and flag" (the ticket flag and event are
    written by `human_review`, for a message that may change the ticket). It comes before every
    other reason of the SOP (`unsupported_change`, `needs_info`). An SOP that requires no tool
    fact (SOP-GEN-01, SOP-KB-02, ...) runs as before for an unverified sender;
  - `buyer_message_needs_reply`: SOP-NOI-01 (the classifier said `auto_reply_or_noise`) for a
    verified sender. M5.2 owner note: "a message from a verified contact of the ticket's buyer
    is never closed without a reply or a human, even when the classifier says
    `auto_reply_or_noise`; silent closing stays header-based". A verified sender in an SOP run
    is a contact of the ticket's buyer: a verified contact of another buyer is sent to a human
    by `identify_sender` and never classified;
  - `erp_unavailable`: the SOP needs a tool in a worker that has no commerce-mcp transport or
    no tool schemas.
- `sop_extract` asks the "fast" model (changelog v1.1.15; thinking off) for what the BUYER
  states, only for the SOP's required facts that no tool yields (`BUYER_FACTS`) and that are
  still missing; nothing else of its answer is kept, so an ERP fact never comes from a model
  ("ERP facts only from typed tool results"). Without such a fact no model is called, nor
  when the message is not from a verified contact of the ticket's buyer (its text is kept out
  of model context, `agent.sop.context.buyer_email`). A claims SOP whose wanted
  `requested_resolution` the answer does not state (left out, null or blank) records it as
  `unspecified` by code (gate fix 2, owner ruling R3, st-12): the credit-note default of owner
  ruling 2, not `needs_info`. No other fact and no other SOP gets a default.
- `sop_decide` (a recorded effect, gate fix 1 F13): a `change_kind` of `ship_to` stated by the buyer
  → `unsupported_change` and nothing is proposed (M5.2 owner note: "a request to change the delivery
  address is handed to a human until the tool supports it"); required facts missing → `needs_info`
  (with `ask_for`); `policy_id: none` → no verdict (the risk gate sends a policy-less action to a
  supervisor; `send_document` first needs an issued document of the buyer's `document_type`);
  otherwise the policy engine decides (constitution II) on facts built by `agent.sop.facts` from
  typed tool results only, never from a buyer statement; the FX fact only when the run's
  `get_fx_rate` call asked for (order currency → USD) without a date. Facts that cannot be built →
  `needs_info` naming the missing ERP facts or the buyer facts to ask for again. The claims SOPs
  (M5.2b) also hand in the ticket's damage photo count (`agent.sop.evidence`) and the run's UTC
  date, both read inside the node's effect transaction, so a replayed node returns the verdict of
  its first run. REF-01 with the claim type `overpayment` (M5.4e D-OVERPAY): `get_invoice(so_no)`
  is read BY CODE (never by the model) before the effect transaction, after a lease renewal and
  only when no effect is recorded yet (once per run); claim lines are not required; a CANCELLED
  order → `needs_info` asking for `order` (the settlement stays human), written as a verdict.
  A verdict is written as event `sop.verdict` (actor `system`) {message_id, sop_id,
  policy_id, policy_version, decision, rule_ids, approvers (sorted), ask_for} in the same
  transaction (constitution V).
- `sop_propose` (a recorded effect): typed `ProposedAction`s (contracts/agent-state.md) built by
  code from the SOP's declared `actions` and the typed facts, never by a model and never offered to
  one; a `reject` verdict still proposes (the risk gate blocks it). Claims SOPs (M5.2b; M5.4e
  D-CLAIM-1): when the order has no claim of the type, ONLY `create_claim`, marked `follow_up:
  "money"` (the money action is proposed by `revalidate` once the claim exists, with its
  `claim_id`: commerce-mcp would evaluate a money action without one as an overpayment); when it
  has one, one money action with its `claim_id`, `issue_credit_note` when the verdict's resolution
  is `credit_note` or the buyer did not ask for a refund, else `issue_refund`. REF-01 overpayment
  (D-OVERPAY): one money action, `reason_code` `overpayment`, no `claim_id`, the ERP's overpaid
  amount (nothing when it is 0). Every action records the read that produced its version,
  `version_source = {"tool": "get_order", "args": {"ref": so_no}}` (m5b-plan §5.1).
  Each action is "validated against the tool schema before gating" (contracts/agent-state.md):
  the call's arguments (payload, `expected_version` for order tools, `idempotency_key`) must fit
  the tool's input schema from commerce-mcp's tool list (`GraphDeps.mcp_tool_schemas`). A
  fitting action is proposed with event `sop.action_proposed` (actor `agent`) {message_id, sop_id,
  action_type, entity_id, payload_hash, idempotency_key, expected_version}; one that does not fit
  is NOT proposed: event `sop.proposal_invalid` (actor `system`) {message_id, sop_id, action_type}
  and review reason `invalid_proposal`. Events carry ids and hashes, never the email's or a
  payload's text.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC
from enum import StrEnum
from functools import lru_cache
from typing import Any, cast
from uuid import UUID

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, ConfigDict, Field, create_model
from sqlalchemy.ext.asyncio import AsyncSession

from agent.conversation import NO_CONVERSATION, with_addendum, with_conversation
from agent.deps import (
    RunContext,
    keep_lease,
    record_effect,
    record_update,
    replayed_effect,
    run_context,
)
from agent.llm.failures import failure_reason
from agent.prompt_files import load_prompt
from agent.sop.allowlist import allowed_tools
from agent.sop.auto_total import read_auto_approved_total
from agent.sop.code_reads import CodeReadFailed, read_tool
from agent.sop.context import buyer_email, buyer_thread_text, conversation_of
from agent.sop.evidence import count_damage_photos
from agent.sop.facts import (
    CHANGE_LINES,
    CLAIM_LINES,
    CLAIM_TYPE,
    CLAIMS_POLICY,
    FX_RATE,
    INVOICES,
    OVERPAYMENT,
    QTY,
    REFUND,
    REQUESTED_RESOLUTION,
    buyer_amount_mismatch,
    change_kind_token,
    change_lines_of,
    claim_lines_of,
    claim_type_of,
    claim_value,
    document_type_of,
    document_types_of,
    documents_issued,
    existing_claim,
    fx_call_matches,
    is_overpayment,
    missing_policy_facts,
    order_cancelled,
    order_currency_of,
    policy_facts,
    requested_resolution,
)
from agent.sop.keys import idempotency_key
from agent.sop.state import SopState, seq_of
from agent.tools.mcp_caller import fits_schema, run_identity_from_state
from common.logging import get_logger
from common.money import Money
from common.tickets.events import append_event
from policy import PolicyVerdict, default_registry
from policy.actions import TIERS, payload_hash
from policy.facts import FACTS_BY_POLICY
from policy.sanctions import screen_destination
from policy.sops.registry import (
    BUYER_FACTS,
    NO_POLICY,
    TOOL_FACTS,
    SopSpec,
    default_sop_registry,
)

START, EXTRACT, DECIDE, PROPOSE = "sop_start", "sop_extract", "sop_decide", "sop_propose"
EVENT_STARTED = "sop.started"
ACTOR_STARTED = "system"
# Gate fix 1 (constitution V: "Every action and decision is appended to ticket_events"): the
# engine's verdict is deterministic code (`system`); a proposed action is built from facts a
# model stated (`agent`); a proposal the tool's schema refuses is found by code (`system`).
EVENT_VERDICT = "sop.verdict"
EVENT_ACTION_PROPOSED = "sop.action_proposed"
EVENT_PROPOSAL_INVALID = "sop.proposal_invalid"
EVENT_PROPOSAL_REPEATED = "sop.proposal_repeated"
ACTOR_SYSTEM = "system"
ACTOR_PROPOSED = "agent"
INVALID_PROPOSAL = "invalid_proposal"
EXTRACT_PROMPT = "sop_extract"
EXTRACT_ROLE = "fast"
ERP_UNAVAILABLE = "erp_unavailable"
NEEDS_INFO = "needs_info"
UNVERIFIED_SENDER = "unverified_sender"
BUYER_MESSAGE_NEEDS_REPLY = "buyer_message_needs_reply"
UNSUPPORTED_CHANGE = "unsupported_change"
SANCTIONS_HIT = "sanctions_hit"  # M6.2a: the order's destination is on the (demo) list
ORDER_FACT = "order"
# M6.5b (owner ruling 4, 2026-12-21): the `list_orders` fact and the statuses of a closed order.
ORDERS_FACT = "orders"
DELIVERED = "DELIVERED"
CLOSED_ORDER_STATUSES = frozenset({DELIVERED, "CANCELLED"})
ORDER_AMBIGUOUS = "order_ambiguous"
ORDER_WITHHELD = "order_withheld"
LIST_ORDERS_TOOL = "list_orders"
LIST_ORDERS_LIMIT = 20  # the tool's maximum (`commerce_mcp` OrderLimit)


class OrderScope(StrEnum):
    """What M6.5b's rule says about the order data of an SOP run (owner ruling 4)."""

    STANDS = "stands"  # named by the buyer, or proved by code to be the one candidate order
    AMBIGUOUS = "ambiguous"  # ask which order: `needs_info`, no order data to the drafter
    WITHHELD = "withheld"  # every named reference was not found: no order data to the drafter


INVOICE_TOOL = "get_invoice"
NOISE_SOP = "SOP-NOI-01"  # intent `auto_reply_or_noise` (intent_map.yaml)
CHANGE_KIND = "change_kind"  # a buyer fact (BUYER_FACTS)
UNSUPPORTED_CHANGE_KINDS: frozenset[str] = frozenset({"ship_to"})  # commerce-mcp refuses them
_TOOL_FACT_NAMES: frozenset[str] = frozenset(TOOL_FACTS.values())
FX_TOOL = "get_fx_rate"
DOCUMENT_TYPE = "document_type"  # a buyer fact (BUYER_FACTS)
# M6.1 (features/05 "replies go to the verified address only"): the address a buyer asks a
# document to be sent to (read by code from the message text, kept as a fact) and the review
# reason when it is no verified contact of the buyer
RECIPIENT_EMAIL = "recipient_email"
RECIPIENT_CONTACT_ID = "recipient_contact_id"  # set by code after the contact lookup
UNVERIFIED_RECIPIENT = "unverified_recipient"
_ADDRESS = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
CANCEL_ORDER, REQUEST_ORDER_CHANGE, SEND_DOCUMENT = (
    "cancel_order",
    "request_order_change",
    "send_document",
)
CREATE_CLAIM, ISSUE_CREDIT_NOTE, ISSUE_REFUND = "create_claim", "issue_credit_note", "issue_refund"
CLAIM_ACTIONS: frozenset[str] = frozenset({CREATE_CLAIM, ISSUE_CREDIT_NOTE, ISSUE_REFUND})
REFUND_METHOD = "original_method"  # contracts/mcp-tools.md `issue_refund.method`
# reason_code of a cancellation the buyer asks for (orchestrator decision M5.2 part 2b)
CANCEL_REASON = "customer_request"
# Declared optional arguments of a write tool that enter its payload hash as null when absent
# (contracts/agent-state.md `ProposedAction.payload_hash`).
HASH_OPTIONAL_ARGS: dict[str, tuple[str, ...]] = {REQUEST_ORDER_CHANGE: ("changes", "ship_to")}
# Order tools: expected_version (and the approval's `ver`) is the version of the get_order read.
ORDER_VERSIONED: frozenset[str] = frozenset(
    {CANCEL_ORDER, REQUEST_ORDER_CHANGE, "create_rma", ISSUE_CREDIT_NOTE, ISSUE_REFUND}
)
MAX_STATEMENT_CHARS = 500
# M5.4e (m5b-plan §4.7 D-CLAIM-1, §5.1): the key of a `create_claim` whose money action follows
# once the claim exists, and the read tool that produces an order action's version
FOLLOW_UP, FOLLOW_UP_MONEY = "follow_up", "money"
VERSION_TOOL = "get_order"

_log = get_logger(__name__)


def _path(state: SopState, name: str) -> list[str]:
    return [*(state.get("path") or []), name]


def _spec(state: SopState) -> SopSpec:
    return default_sop_registry().get(state["sop_id"])


# --- sop_start --------------------------------------------------------------------------------
def needs_account_data(spec: SopSpec) -> bool:
    """The SOP requires a fact that only a (account) read tool yields."""
    return any(fact in _TOOL_FACT_NAMES for fact in spec.required_facts)


def start_reason(spec: SopSpec, *, sender_verified: bool, no_transport: bool) -> str | None:
    """The reason that stops the SOP before any model turn, or None (see the module doc)."""
    if not sender_verified and needs_account_data(spec):
        return UNVERIFIED_SENDER
    if sender_verified and spec.sop_id == NOISE_SOP:
        return BUYER_MESSAGE_NEEDS_REPLY
    if no_transport and allowed_tools(spec, sender_verified=sender_verified):
        return ERP_UNAVAILABLE
    return None


async def sop_start(state: SopState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    spec = _spec(state)
    identity = run_identity_from_state(state)
    no_transport = ctx.deps.mcp_call_tool is None or ctx.deps.mcp_tool_schemas is None
    update: dict[str, Any] = {"path": _path(state, START)}
    reason = start_reason(spec, sender_verified=identity.sender_verified, no_transport=no_transport)
    if reason is not None:
        update["review_reason"] = reason

    async def write(session: AsyncSession) -> dict[str, Any]:
        await append_event(
            session,
            ticket_id=UUID(state["ticket_id"]),
            type=EVENT_STARTED,
            actor=ACTOR_STARTED,
            payload={
                "message_id": state["message_id"],
                "sop_id": spec.sop_id,
                "sop_version": spec.version,
                "subtask": int(state.get("ordinal", 0)),
            },
        )
        return update

    _log.info(
        "sop_started",
        ticket_id=state["ticket_id"],
        sop_id=spec.sop_id,
        sop_version=spec.version,
        review_reason=reason,
    )
    return await record_effect(ctx, START, write, seq=seq_of(state))


# --- sop_extract ------------------------------------------------------------------------------
class ChangeLine(BaseModel):
    """One item of `change_lines`: the new total quantity the buyer wants."""

    model_config = ConfigDict(extra="forbid")

    sku: str = Field(description="The item code as the customer writes it.")
    new_qty: int = Field(description="The new total quantity the customer states (whole number).")


class ClaimLine(BaseModel):
    """One item of `claim_lines`: the units the buyer says are affected."""

    model_config = ConfigDict(extra="forbid")

    sku: str = Field(description="The item code as the customer writes it.")
    qty_affected: int = Field(
        description="The units the customer says are damaged, missing, wrong or defective."
    )


# What each buyer fact is (SOP dev tuning 1: the extraction model is offered every wanted fact
# as its own typed, optional property; an untyped map let it answer `{"facts": {}}`).
TEXT_FACT_DESCRIPTIONS: dict[str, str] = {
    "requested_change": "What the customer asks to change on the order, in a short sentence.",
    "change_kind": (
        "One word for what the customer wants changed: qty (quantities or items), ship_to "
        "(the delivery address or destination), date (a delivery or shipping date) or other."
    ),
    "document_type": (
        "The code of the trade document the customer asks for: PI, CI, PL, BL_COPY, COO or "
        "TEST_REPORT."
    ),
    "claim_description": "What the customer says is wrong with the delivered goods.",
    "claim_type": "One word for the claim: damage, shortage, wrong_item or quality.",
    "requested_resolution": (
        "What the customer asks for: refund, credit note, or unspecified when neither."
    ),
    "refund_reason": "Why the customer asks for money back, in a short sentence.",
}
_LINE_FACTS: dict[str, tuple[type[BaseModel], str]] = {
    CHANGE_LINES: (
        ChangeLine,
        "One entry per item the customer gives an item code and a new total quantity for.",
    ),
    CLAIM_LINES: (
        ClaimLine,
        "One entry per item the customer gives an item code and a number of affected units for.",
    ),
}


@lru_cache(maxsize=256)
def _extraction_schema(wanted: tuple[str, ...]) -> type[BaseModel]:
    fields: dict[str, Any] = {}
    for name in wanted:
        if name in _LINE_FACTS:
            item, description = _LINE_FACTS[name]
            fields[name] = (list[item] | None, Field(default=None, description=description))
        elif name in BUYER_FACTS:
            description = TEXT_FACT_DESCRIPTIONS.get(name, f"What the customer states: {name}.")
            fields[name] = (str | None, Field(default=None, description=description))
        else:
            raise ValueError(f"{name!r} is not a buyer fact")
    forbid = ConfigDict(extra="forbid")
    # Decision B (SOP dev tuning 1): the schema offered to the model forbids unasked names, but
    # an answer that carries them is not rejected: they are dropped on validation, never kept.
    drop_unasked = ConfigDict(extra="ignore", json_schema_extra={"additionalProperties": False})
    facts = create_model("ExtractedFacts", __config__=drop_unasked, **fields)
    return create_model(
        "SopExtraction",
        __config__=forbid,
        facts=(facts, Field(description="The facts the email states; leave out the others.")),
    )


def extraction_schema(wanted: Sequence[str]) -> type[BaseModel]:
    """The structured output of one `sop_extract` call: `facts`, an object with exactly the
    wanted buyer facts as optional properties. Its JSON schema allows no other name; an answer
    naming one is not rejected, the name is dropped on validation (decision B)."""
    return _extraction_schema(tuple(dict.fromkeys(wanted)))


UNSPECIFIED_RESOLUTION = "unspecified"


def default_unstated(spec: SopSpec, wanted: Sequence[str], kept: dict[str, Any]) -> dict[str, Any]:
    """Gate fix 2 (owner ruling R3, st-12): a claims SOP that wanted `requested_resolution` and
    got no statement for it records `unspecified` (the credit-note default, owner ruling 2), so
    the run is not stopped as `needs_info` for a resolution the buyer did not name. A stated
    value is kept as stated; no other fact and no other SOP gets a default."""
    if (
        spec.policy_id == CLAIMS_POLICY
        and REQUESTED_RESOLUTION in wanted
        and REQUESTED_RESOLUTION not in kept
    ):
        return {**kept, REQUESTED_RESOLUTION: UNSPECIFIED_RESOLUTION}
    return kept


def buyer_facts_needed(spec: SopSpec, facts: Mapping[str, Any]) -> list[str]:
    return [f for f in spec.required_facts if f in BUYER_FACTS and f not in facts]


async def recipient_of(ctx: RunContext, state: SopState) -> str | None:
    """M6.1: the address the buyer asks a document to be sent to, read BY CODE from the text of
    THIS message (the first address in it, lower case; never a model's statement) for an SOP
    that sends documents and a message of the ticket's buyer; None when it names none."""
    if SEND_DOCUMENT not in _spec(state).actions:
        return None
    email = await buyer_email(ctx, state)  # short read, closed at once
    if email is None:
        return None
    found = _ADDRESS.search(email)
    return None if found is None else found.group(0).lower()


def keep_statements(answer: Mapping[str, object], wanted: list[str]) -> dict[str, Any]:
    """Only the wanted buyer facts: non-empty text cut to `MAX_STATEMENT_CHARS`, `change_lines`
    only as a valid list of {"sku", "new_qty"} and `claim_lines` only as a valid list of
    {"sku", "qty_affected"} (`agent.sop.facts`)."""
    kept: dict[str, Any] = {}
    for name in wanted:
        value = answer.get(name)
        if name in (CHANGE_LINES, CLAIM_LINES):
            lines = change_lines_of(value) if name == CHANGE_LINES else claim_lines_of(value)
            if lines is not None:
                kept[name] = lines
        elif isinstance(value, str) and value.strip():
            kept[name] = value.strip()[:MAX_STATEMENT_CHARS]
    return kept


async def sop_extract(state: SopState, config: RunnableConfig) -> dict[str, Any]:
    spec = _spec(state)
    facts = dict(state.get("facts") or {})
    wanted = buyer_facts_needed(spec, facts)
    if not wanted:  # nothing the buyer must state: no model call, nothing to record
        return {"path": _path(state, EXTRACT)}
    ctx = run_context(config)
    email = await buyer_email(ctx, state)  # short read, closed before the model call
    if email is None:  # not the buyer's message: no model reads it (M5 owner note)
        return {"path": _path(state, EXTRACT)}
    prompt = load_prompt(EXTRACT_PROMPT)
    # M10: these facts lead to claims, credit notes and order changes, so the earlier messages are
    # read only while our own question waits for its answer; else the newest mail alone
    earlier = await conversation_of(ctx, state)
    if not earlier.question_open:
        earlier = NO_CONVERSATION
    system = f"{with_addendum(prompt.text, earlier)}\n\nFacts to fill: {', '.join(wanted)}"
    try:
        model = ctx.deps.models.get(EXTRACT_ROLE)
        schema = extraction_schema(wanted)
        structured = model.with_structured_output(schema)
        answer = await structured.ainvoke(
            [
                SystemMessage(content=system),
                HumanMessage(content=with_conversation(email, earlier)),
            ]
        )
        parsed = schema.model_validate(answer).model_dump(mode="json", exclude_none=True)
        stated = cast(dict[str, object], parsed["facts"])
    except Exception as err:
        _log.warning("sop_extract_failed", ticket_id=state["ticket_id"], error=type(err).__name__)
        update = {"path": _path(state, EXTRACT), "review_reason": failure_reason(err)}
        return await record_update(ctx, EXTRACT, update, seq=seq_of(state))
    facts.update(default_unstated(spec, wanted, keep_statements(stated, wanted)))
    return await record_update(
        ctx, EXTRACT, {"path": _path(state, EXTRACT), "facts": facts}, seq=seq_of(state)
    )


# --- sop_decide -------------------------------------------------------------------------------
def missing_facts(spec: SopSpec, facts: Mapping[str, Any]) -> list[str]:
    """The SOP's required facts the run lacks; REF-01 overpayment needs no claim lines (D-OVERPAY:
    the registry is unchanged, so this is decided here)."""
    skip = {CLAIM_LINES} if is_overpayment(spec.sop_id, facts) else set[str]()
    return [f for f in spec.required_facts if f not in facts and f not in skip]


def reads_invoices(state: SopState) -> bool:
    """`sop_decide` reads `get_invoice` by code: REF-01, claim type `overpayment`, an order that
    is known and not CANCELLED (D-OVERPAY)."""
    facts = state.get("facts") or {}
    so_no = _order(state).get("so_no")
    return (
        is_overpayment(state["sop_id"], facts)
        and isinstance(so_no, str)
        and bool(so_no)
        and not order_cancelled(facts)
    )


def cancelled_verdict(spec: SopSpec) -> PolicyVerdict:
    """The verdict of an overpayment on a CANCELLED order: `needs_info` asking for `order`. The
    engine is not asked: the deposit settlement of a cancelled order stays human (D-OVERPAY)."""
    policy = default_registry().get(spec.policy_id)
    return PolicyVerdict(
        policy_id=spec.policy_id,
        policy_version=policy.version,
        decision="needs_info",
        approvers=frozenset(),
        approval_level=None,
        rule_ids=(),
        computed={},
        reasons=("the settlement of a cancelled order stays with a human",),
        ask_for=(ORDER_FACT,),
    )


def change_kind_of(facts: Mapping[str, Any]) -> str | None:
    """The buyer's `change_kind` as a token (`Ship to` → `ship_to`), None when not stated."""
    return change_kind_token(facts.get(CHANGE_KIND))


def fx_call_arguments(state: SopState) -> Mapping[str, Any] | None:
    """The arguments of the run's last successful `get_fx_rate` call (whose result is the
    `fx_rate` fact), read from the gather transcript; None when there is none."""
    last = next(
        (
            c
            for c in reversed(state.get("calls") or [])
            if c.get("name") == FX_TOOL and c.get("outcome") == "ok"
        ),
        None,
    )
    if last is None:
        return None
    for step in state.get("transcript") or []:
        if step.get("kind") == "call" and step.get("id") == last.get("call_id"):
            arguments: object = step.get("arguments")
            return cast(Mapping[str, Any], arguments) if isinstance(arguments, Mapping) else None
    return None


def split_facts(state: SopState) -> tuple[dict[str, Any], dict[str, Any]]:
    """(ERP facts, buyer facts) of the run. The FX fact is kept only when the call asked for
    (order currency -> USD) at today's rate (`agent.sop.facts.fx_call_matches`)."""
    facts = state.get("facts") or {}
    tool_facts = {k: v for k, v in facts.items() if k in _TOOL_FACT_NAMES}
    buyer_facts = {k: v for k, v in facts.items() if k in BUYER_FACTS}
    if FX_RATE in tool_facts and not fx_call_matches(fx_call_arguments(state), tool_facts):
        del tool_facts[FX_RATE]
    return tool_facts, buyer_facts


def buyer_fact_issues(
    policy_id: str,
    buyer_facts: Mapping[str, Any],
    *,
    sop_id: str = "",
    tool_facts: Mapping[str, Any] | None = None,
) -> list[str]:
    """The buyer facts a policy cannot use as stated (asked for again)."""
    if policy_id == CLAIMS_POLICY:
        if is_overpayment(sop_id, buyer_facts):
            return []  # its facts are ERP facts only (D-OVERPAY)
        claim_issues: list[str] = []
        if claim_type_of(sop_id, buyer_facts) is None:
            claim_issues.append(CLAIM_TYPE)
        if claim_value(tool_facts or {}, buyer_facts) is None:
            claim_issues.append(CLAIM_LINES)  # unusable, not on the order or more than ordered
        return claim_issues
    if policy_id != "order_change":
        return []
    issues: list[str] = []
    if change_kind_token(buyer_facts.get(CHANGE_KIND)) != QTY:
        issues.append(CHANGE_KIND)
    if change_lines_of(buyer_facts.get(CHANGE_LINES)) is None:
        issues.append(CHANGE_LINES)
    return issues or [CHANGE_LINES]  # a sku that is not on the order


def action_prerequisites(spec: SopSpec, state: SopState) -> list[str]:
    """What a policy-less action still needs before it can be proposed: `send_document` of a
    document type the buyer names that the order has NOT issued → ask for `document_type`.
    A statement that names no known document type proposes nothing and stops nothing (the SOP
    ends as a read-only one, as before M5.2 part 2b)."""
    if SEND_DOCUMENT not in spec.actions:
        return []
    facts = state.get("facts") or {}
    issued = documents_issued(facts.get("documents"))
    if any(code not in issued for code in document_types_of(facts.get(DOCUMENT_TYPE))):
        return [DOCUMENT_TYPE]
    return []


async def claims_inputs(
    state: SopState, config: RunnableConfig, session: AsyncSession
) -> dict[str, Any]:
    """The claims facts that come from neither a tool nor the buyer: the ticket's damage photos
    counted by code from stored attachments (`agent.sop.evidence`, read in the node's effect
    transaction: no model or tool is called while it is open) and the run's date (UTC), the
    report date of a claim not yet opened. Both are read inside `sop_decide`'s recorded effect
    (gate fix 1, F13), so a replayed node returns the verdict of the first run."""
    ctx = run_context(config)
    identity = run_identity_from_state(state)
    photos = await count_damage_photos(
        session, ticket_id=state["ticket_id"], buyer_id=identity.acting_buyer_id
    )
    return {
        "evidence_photos_count": photos,
        "reported_on": ctx.deps.clock().astimezone(UTC).date(),
    }


async def decide_update(
    state: SopState,
    config: RunnableConfig,
    session: AsyncSession,
    *,
    invoices: object = None,
    invoices_failed: bool = False,
    auto_total: Money | None = None,
    recipient: RecipientCheck | None = None,
    order_scope: OrderScope = OrderScope.STANDS,
) -> dict[str, Any]:
    """The update of `sop_decide` (see the module doc); `session` is its effect transaction.
    `order_scope` (M6.5b, owner ruling 4, `order_scope`): AMBIGUOUS asks which order
    (`needs_info`, ask_for ["order"], `order_ambiguous`); WITHHELD (every named reference was not
    found) keeps the SOP's own route and marks `order_withheld`; in both no order data reaches
    the drafter (`agent.drafting.context.tool_blocks`), the not-found statement does.
    `invoices`: the `get_invoice` result `sop_decide` read by code (D-OVERPAY), or None.
    `auto_total`: the buyer's auto-approved 30-day total read by code (M6.1c), or None (the
    fail-closed total)."""
    spec = _spec(state)
    facts = dict(state.get("facts") or {})
    update: dict[str, Any] = {"path": _path(state, DECIDE), "verdict": None, "ask_for": []}
    if change_kind_of(facts) in UNSUPPORTED_CHANGE_KINDS:
        update["review_reason"] = UNSUPPORTED_CHANGE
        return update
    if order_scope is OrderScope.AMBIGUOUS:
        update.update(review_reason=NEEDS_INFO, ask_for=[ORDER_FACT], order_ambiguous=True)
        return update
    if order_scope is OrderScope.WITHHELD:  # the route stays the SOP's; the drafter sees no order
        update[ORDER_WITHHELD] = True
    missing = missing_facts(spec, facts)
    if missing:
        update.update(review_reason=NEEDS_INFO, ask_for=missing)
        return update
    if is_overpayment(spec.sop_id, facts):
        if order_cancelled(facts):
            verdict = cancelled_verdict(spec)
            update.update(
                verdict=verdict.model_dump(mode="json"),
                review_reason=NEEDS_INFO,
                ask_for=list(verdict.ask_for),
            )
            return update
        if invoices_failed:
            update["review_reason"] = ERP_UNAVAILABLE
            return update
        # the code-read invoices replace any the model may have read
        state = cast(SopState, {**state, "facts": {**facts, INVOICES: invoices}})
    if spec.policy_id == NO_POLICY:
        prerequisites = action_prerequisites(spec, state)
        if prerequisites:
            update.update(review_reason=NEEDS_INFO, ask_for=prerequisites)
        elif recipient is not None:
            if recipient.failed:
                update["review_reason"] = ERP_UNAVAILABLE
            elif recipient.contact_id is None:
                # nothing is proposed; the address stays a fact for the drafter's explanation
                update["review_reason"] = UNVERIFIED_RECIPIENT
                update["facts"] = {**facts, RECIPIENT_EMAIL: recipient.address}
            else:
                update["facts"] = {
                    **facts,
                    RECIPIENT_EMAIL: recipient.address,
                    RECIPIENT_CONTACT_ID: recipient.contact_id,
                }
        return update
    tool_facts, buyer_facts = split_facts(state)
    identity = run_identity_from_state(state)
    claims: dict[str, Any] = {}
    if spec.policy_id == CLAIMS_POLICY:
        claims = await claims_inputs(state, config, session)
        claims["auto_approved_total"] = auto_total
    typed = policy_facts(
        spec.sop_id, tool_facts, buyer_facts, sender_verified=identity.sender_verified, **claims
    )
    if typed is None:
        erp_missing = list(missing_policy_facts(spec.sop_id, tool_facts, buyer_facts))
        ask_for = erp_missing or buyer_fact_issues(
            spec.policy_id, buyer_facts, sop_id=spec.sop_id, tool_facts=tool_facts
        )
        update.update(review_reason=NEEDS_INFO, ask_for=ask_for or [f"policy:{spec.policy_id}"])
        return update
    if buyer_amount_mismatch(spec.sop_id, tool_facts, buyer_facts):
        # a fact only: the ERP value is used (orchestrator decision M5.2 part 2b)
        _log.info("sop_buyer_amount_mismatch", ticket_id=state["ticket_id"], sop_id=spec.sop_id)
    model = FACTS_BY_POLICY[spec.policy_id]
    verdict: PolicyVerdict = default_registry().evaluate(
        spec.policy_id, model.model_validate(typed)
    )
    update["verdict"] = verdict.model_dump(mode="json")
    update["policy_facts"] = model.model_validate(typed).model_dump(mode="json")
    if verdict.decision == NEEDS_INFO:
        update.update(review_reason=NEEDS_INFO, ask_for=list(verdict.ask_for))
    return update


def verdict_event(state: SopState, verdict: Mapping[str, Any]) -> dict[str, Any]:
    """Payload of `sop.verdict` (constitution V: the decision with its policy version); ids,
    codes and rule ids only, never a fact's text."""
    approvers: object = verdict.get("approvers") or []
    rule_ids: object = verdict.get("rule_ids") or []
    ask_for: object = verdict.get("ask_for") or []
    return {
        "message_id": state["message_id"],
        "sop_id": state["sop_id"],
        "policy_id": verdict.get("policy_id"),
        "policy_version": verdict.get("policy_version"),
        "decision": verdict.get("decision"),
        "rule_ids": [str(r) for r in cast(Sequence[object], rule_ids)],
        "approvers": sorted(str(a) for a in cast(Sequence[object], approvers)),
        "ask_for": [str(a) for a in cast(Sequence[object], ask_for)],
    }


async def read_invoices(state: SopState, config: RunnableConfig) -> tuple[object, bool]:
    """(the `get_invoice` result, failed): one code-built read through `McpToolCaller`, after a
    lease renewal and with no transaction open (M5a rule); never offered to a model."""
    ctx = run_context(config)
    so_no = str(_order(state).get("so_no"))
    await keep_lease(ctx)  # LeaseLost propagates
    try:
        content = await read_tool(ctx.deps, state, INVOICE_TOOL, {"so_no": so_no})
    except CodeReadFailed:
        return None, True
    return content, False


def auto_total_currency(state: SopState) -> str | None:
    """The currency `sop_decide` reads the buyer's auto-approved total in (M6.1c): a claims
    policy run with every required fact and a known order currency; None: no read."""
    spec = _spec(state)
    facts = state.get("facts") or {}
    if spec.policy_id != CLAIMS_POLICY or missing_facts(spec, facts):
        return None
    return order_currency_of(facts)


async def read_auto_total(state: SopState, config: RunnableConfig, currency: str) -> Money | None:
    """The buyer's auto-approved 30-day total, one code-built read after a lease renewal and
    with no transaction open (`agent.sop.auto_total`); None keeps the fail-closed total."""
    ctx = run_context(config)
    await keep_lease(ctx)  # LeaseLost propagates
    return await read_auto_approved_total(ctx.deps, state, currency)


def destination_screen(state: SopState) -> dict[str, Any] | None:
    """M6.2a (owner decision 2 of 2026-12-20): the order this SOP run read (`get_order`), its
    ship-to country (code or name) and its consignee screened against the demo sanctions list by
    code; the screen as a plain record on a hit, else None (also when no order was read)."""
    order = _order(state)
    if not order:
        return None
    country: object = order.get("ship_to_country")
    consignee: object = order.get("consignee")
    screen = screen_destination(
        country if isinstance(country, str) else None,
        consignee if isinstance(consignee, str) else None,
    )
    if not screen.hit:
        return None
    return {"hit": True, "matched": list(screen.matched), "list_version": screen.list_version}


@dataclass(frozen=True)
class RecipientCheck:
    """The contact lookup of a requested document recipient: `contact_id` of a VERIFIED contact
    of the acting buyer with exactly that address, else None; `failed` when the lookup could
    not be answered."""

    address: str
    contact_id: str | None
    failed: bool = False


async def check_recipient(state: SopState, config: RunnableConfig, address: str) -> RecipientCheck:
    """One contact lookup (`deps.contacts`, the worker's own `find_contact_by_email`) after a
    lease renewal and with no transaction open."""
    ctx = run_context(config)
    await keep_lease(ctx)  # LeaseLost propagates
    buyer = run_identity_from_state(state).acting_buyer_id
    try:
        contact = await ctx.deps.contacts.find_by_email(address)
    except Exception as err:  # Unavailable or a transport failure: fail closed
        _log.warning("sop_recipient_lookup_failed", error=type(err).__name__)
        return RecipientCheck(address, None, failed=True)
    if (
        contact is None
        or buyer is None
        or not contact.verified
        or contact.buyer_id != buyer
        or contact.email.strip().lower() != address
    ):
        return RecipientCheck(address, None)
    return RecipientCheck(address, contact.contact_id)


def listed_orders(facts: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The orders of the run's `list_orders` result (typed), or []."""
    value: object = facts.get(ORDERS_FACT)
    if isinstance(value, Mapping):
        value = cast(Mapping[str, Any], value).get(ORDERS_FACT)
    if not isinstance(value, list | tuple):
        return []
    return [
        cast(Mapping[str, Any], o) for o in cast(Sequence[object], value) if isinstance(o, Mapping)
    ]


def open_orders(orders: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [o for o in orders if str(o.get("status")) not in CLOSED_ORDER_STATUSES]


def candidate_orders(orders: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The orders an unnamed-order email may be about (lead ruling 2026-12-21): the open ones,
    or, when none is open, the DELIVERED ones (agent decision, pending owner review: a claim or
    a refund concerns a delivered order). A cancelled order is never a candidate."""
    return open_orders(orders) or [o for o in orders if str(o.get("status")) == DELIVERED]


def has_order_data(state: SopState) -> bool:
    facts = state.get("facts") or {}
    return ORDER_FACT in facts or ORDERS_FACT in facts


def order_refs(order: Mapping[str, Any]) -> list[str]:
    return [
        str(v).strip()
        for k in ("so_no", "po_no")
        if isinstance(v := order.get(k), str) and v.strip()
    ]


def _named(text: str, ref: str) -> bool:
    pattern = r"(?<![A-Za-z0-9])" + re.escape(ref) + r"(?![A-Za-z0-9])"
    return re.search(pattern, text, re.IGNORECASE) is not None


def fetched_orders(state: SopState) -> list[Mapping[str, Any]]:
    facts = state.get("facts") or {}
    order = _order(state)
    return [*([order] if order else []), *listed_orders(facts)]


def not_found_refs(state: SopState) -> list[str]:
    """The plain references of the run's `get_order` calls that answered NotFound."""
    return [
        str(c["reference"])
        for c in state.get("calls") or []
        if c.get("name") == "get_order"
        and c.get("error_type") == "NotFound"
        and isinstance(c.get("reference"), str)
    ]


async def read_candidate_orders(
    state: SopState, config: RunnableConfig
) -> list[Mapping[str, Any]] | None:
    """M6.5b: the buyer's candidate orders (`candidate_orders`), from ONE unfiltered
    `list_orders` read at the tool's maximum limit; None when the read fails or the list may
    be truncated (as many rows as the limit), so completeness cannot be shown. Never offered to
    a model."""
    ctx = run_context(config)
    await keep_lease(ctx)  # LeaseLost propagates
    try:
        content = await read_tool(ctx.deps, state, LIST_ORDERS_TOOL, {"limit": LIST_ORDERS_LIMIT})
    except CodeReadFailed:
        return None
    orders = listed_orders({ORDERS_FACT: content})
    if len(orders) >= LIST_ORDERS_LIMIT:
        return None
    return candidate_orders(orders)


def is_the_one_candidate(state: SopState, candidates: Sequence[Mapping[str, Any]]) -> bool:
    """Exactly one candidate order, and the order the run fetched (`get_order`), if any, is it."""
    if len(candidates) != 1:
        return False
    fetched = _order(state)
    if not fetched:
        return True
    return fetched.get("so_no") == candidates[0].get("so_no")


async def order_scope(ctx: RunContext, state: SopState, config: RunnableConfig) -> OrderScope:
    """M6.5b (owner ruling 4). Only for a run with order data and a message of the ticket's
    buyer. The text is this message and the earlier ones of verified contacts of the buyer:
    - it names an order the run fetched: the data stands;
    - it names only references `get_order` did not find: the SOP's route stands, but no order
      data reaches the drafter (the not-found statement does);
    - it names no order: code reads the buyer's complete, unfiltered order list; it stands only
      with exactly one candidate (`candidate_orders`) that is the fetched one (if any), else
      (none, more than one, a fetched order that is not the candidate, a list that may be
      truncated, a failed read) the run asks which order, with no order data."""
    if not has_order_data(state):
        return OrderScope.STANDS
    text = await buyer_thread_text(ctx, state)  # short read, closed at once
    if text is None:
        return OrderScope.STANDS
    if any(_named(text, ref) for o in fetched_orders(state) for ref in order_refs(o)):
        return OrderScope.STANDS
    if any(_named(text, ref) for ref in not_found_refs(state)):
        return OrderScope.WITHHELD
    candidates = await read_candidate_orders(state, config)
    if candidates is not None and is_the_one_candidate(state, candidates):
        return OrderScope.STANDS
    return OrderScope.AMBIGUOUS


async def sop_decide(state: SopState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    seq = seq_of(state)
    screened = destination_screen(state)
    if screened is not None:
        # before any policy, read or proposal: the run escalates (`run_sop → escalate`)
        hit = {
            "path": _path(state, DECIDE),
            "verdict": None,
            "ask_for": [],
            "review_reason": SANCTIONS_HIT,
            "destination_screen": screened,
        }
        return await record_update(ctx, DECIDE, hit, seq=seq)
    invoices: object = None
    invoices_failed = False
    auto_total: Money | None = None
    total_currency = auto_total_currency(state)
    sends_documents = SEND_DOCUMENT in _spec(state).actions
    order_read = has_order_data(state)  # M6.5b: the rule may read the buyer's order list
    if reads_invoices(state) or total_currency is not None or sends_documents or order_read:
        stored = await replayed_effect(ctx, DECIDE, seq=seq)
        if stored is not None:  # recorded: nothing is read again
            return stored
    address = await recipient_of(ctx, state) if sends_documents else None
    if reads_invoices(state):
        invoices, invoices_failed = await read_invoices(state, config)
    if total_currency is not None:
        auto_total = await read_auto_total(state, config, total_currency)
    recipient = None if address is None else await check_recipient(state, config, address)
    scope = await order_scope(ctx, state, config) if order_read else OrderScope.STANDS

    async def write(session: AsyncSession) -> dict[str, Any]:
        update = await decide_update(
            state,
            config,
            session,
            invoices=invoices,
            invoices_failed=invoices_failed,
            auto_total=auto_total,
            recipient=recipient,
            order_scope=scope,
        )
        verdict = update.get("verdict")
        if verdict is not None:
            await append_event(
                session,
                ticket_id=UUID(state["ticket_id"]),
                type=EVENT_VERDICT,
                actor=ACTOR_SYSTEM,
                policy_version=cast(Mapping[str, Any], verdict).get("policy_version"),
                payload=verdict_event(state, cast(Mapping[str, Any], verdict)),
            )
        return update

    return await record_effect(ctx, DECIDE, write, seq=seq)


# --- sop_propose ------------------------------------------------------------------------------
def _order(state: SopState) -> Mapping[str, Any]:
    raw: object = (state.get("facts") or {}).get("order")
    return cast(Mapping[str, Any], raw) if isinstance(raw, Mapping) else {}


def _version(order: Mapping[str, Any]) -> str | None:
    version = order.get("version")
    return version if isinstance(version, str) and version else None


def _claim_payloads(state: SopState) -> dict[str, dict[str, Any]]:
    """The claims SOP's actions (M5.2b, M5.4e D-CLAIM-1 / D-OVERPAY): ONE action.
    - overpayment (REF-01): the money action, `reason_code` `overpayment`, no `claim_id`, the
      verdict's eligible amount (the ERP's overpaid amount); nothing when that is 0;
    - another claim type, the order has no claim of it: only `create_claim` (the money action
      follows once the claim exists, `follow_up`);
    - the order has the claim: the money action with its `claim_id`.
    The money action is `issue_credit_note` when the engine states the credit-note resolution
    (below USD 500) or the buyer did not ask for a refund, else `issue_refund`. Nothing without
    a verdict."""
    facts = state.get("facts") or {}
    verdict = state.get("verdict") or {}
    so_no = _order(state).get("so_no")
    overpayment = is_overpayment(state["sop_id"], facts)
    claim_type = OVERPAYMENT if overpayment else claim_type_of(state["sop_id"], facts)
    computed: object = verdict.get("computed")
    amount: object = (
        cast(Mapping[str, Any], computed).get("eligible_amount")
        if isinstance(computed, Mapping)
        else None
    )
    if not isinstance(so_no, str) or not so_no or claim_type is None:
        return {}
    if not isinstance(amount, Mapping):
        return {}
    money_amount = dict(cast(Mapping[str, Any], amount))
    wants_refund = requested_resolution(facts.get("requested_resolution")) == REFUND
    refund = verdict.get("resolution") != "credit_note" and wants_refund
    if claim_type == OVERPAYMENT:
        minor = money_amount.get("amount_minor")
        if not isinstance(minor, int) or minor <= 0:
            return {}  # nothing overpaid: nothing to give back
        money = {
            "so_no": so_no,
            "amount": money_amount,
            "reason_code": OVERPAYMENT,
            "claim_id": None,
        }
        if refund:
            return {ISSUE_REFUND: {**money, "method": REFUND_METHOD}}
        return {ISSUE_CREDIT_NOTE: money}
    lines = claim_lines_of(facts.get(CLAIM_LINES))
    if lines is None:
        return {}
    tool_facts = {k: v for k, v in facts.items() if k in _TOOL_FACT_NAMES}
    claim = existing_claim(tool_facts, claim_type)
    claim_id = None if claim is None else claim.get("claim_id")
    if claim is None or not isinstance(claim_id, str) or not claim_id:
        description = facts.get("claim_description")
        return {
            CREATE_CLAIM: {
                "so_no": so_no,
                "type": claim_type,
                "lines": lines,
                "description": description if isinstance(description, str) else "",
                "evidence_uris": [],
            }
        }
    money = {
        "so_no": so_no,
        "amount": money_amount,
        "reason_code": f"claim_{claim_type}",
        "claim_id": claim_id,
    }
    if refund:
        return {ISSUE_REFUND: {**money, "method": REFUND_METHOD}}
    return {ISSUE_CREDIT_NOTE: money}


def action_payload(
    action_type: str, state: SopState, *, doc_type: str | None = None
) -> dict[str, Any] | None:
    """The tool arguments of one action (without expected_version, idempotency_key and
    approval_token), or None when this SOP run cannot build them (then nothing is proposed:
    create_rma and update_contact until their buyer facts exist). `doc_type` (M6.3): the one
    document of a `send_document` when the buyer named several (`proposed_actions`)."""
    facts = state.get("facts") or {}
    so_no = _order(state).get("so_no")
    if not isinstance(so_no, str) or not so_no:
        return None
    if action_type == CANCEL_ORDER:
        return {"so_no": so_no, "reason_code": CANCEL_REASON}
    if action_type == REQUEST_ORDER_CHANGE:
        changes = change_lines_of(facts.get(CHANGE_LINES))
        return None if changes is None else {"so_no": so_no, "changes": changes}
    if action_type in CLAIM_ACTIONS:
        return _claim_payloads(state).get(action_type)
    if action_type == SEND_DOCUMENT:
        sender: object = state.get("sender")
        contact = (
            cast(Mapping[str, Any], sender).get("contact_id")
            if isinstance(sender, Mapping)
            else None
        )
        # M6.1: a recipient the buyer named, once code verified it as the buyer's contact
        recipient: object = facts.get(RECIPIENT_CONTACT_ID)
        if isinstance(recipient, str) and recipient:
            contact = recipient
        if doc_type is None:
            doc_type = document_type_of(facts.get(DOCUMENT_TYPE))
        if not isinstance(contact, str) or not contact or doc_type is None:
            return None
        if doc_type not in documents_issued(facts.get("documents")):
            return None
        return {"so_no": so_no, "doc_type": doc_type, "to_contact_id": contact}
    return None


def proposed_actions(action_type: str, state: SopState, *, round: int = 0) -> list[dict[str, Any]]:
    """The proposals of one action type: one, or none (`proposed_action`), except a
    `send_document` for a buyer who named several documents (M6.3, features/05 L2 "BL_COPY" and
    "PL"): one proposal per code (`document_types_of`), each with its own idempotency key."""
    codes = (
        document_types_of((state.get("facts") or {}).get(DOCUMENT_TYPE))
        if action_type == SEND_DOCUMENT
        else []
    )
    if len(codes) < 2:
        action = proposed_action(action_type, state, round=round)
        return [] if action is None else [action]
    found = [proposed_action(action_type, state, round=round, doc_type=c) for c in codes]
    return [a for a in found if a is not None]


def without_repeats(actions: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The proposals of one message, each only once (M8.3). "12 are broken, please send a credit
    note" can be two subtasks, a damage claim and a refund: the same claim is opened once, and a
    claim is paid out once, whichever subtask asked first."""
    kept: list[dict[str, Any]] = []
    seen: set[str] = set()
    for action in actions:
        kind = str(action.get("action_type"))
        payload = dict(cast(Mapping[str, Any], action.get("payload") or {}))
        if kind == CREATE_CLAIM:  # told in other words it is still the same claim
            lines = sorted(
                json.dumps(x, sort_keys=True) for x in cast(list[Any], payload.get("lines") or [])
            )
            what: list[Any] = [kind, payload.get("so_no"), payload.get("type"), lines]
        elif kind in (ISSUE_CREDIT_NOTE, ISSUE_REFUND) and payload.get("claim_id"):
            what = ["payout", payload.get("so_no"), payload["claim_id"]]
        else:
            what = [kind, payload]
        key = json.dumps(what, sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            kept.append(dict(action))
    return kept


async def record_repeats(
    session: AsyncSession,
    state: Mapping[str, Any],
    actions: Sequence[Mapping[str, Any]],
    kept: Sequence[Mapping[str, Any]],
) -> None:
    """One event for each action that `without_repeats` left out."""
    keys = {a["idempotency_key"] for a in kept}
    for action in actions:
        if action["idempotency_key"] not in keys:
            await append_event(
                session,
                ticket_id=UUID(state["ticket_id"]),
                type=EVENT_PROPOSAL_REPEATED,
                actor=ACTOR_SYSTEM,
                payload={
                    "message_id": state["message_id"],
                    "action_type": action["action_type"],
                    "entity_id": action["so_no"],
                    "idempotency_key": action["idempotency_key"],
                },
            )


def proposed_action(
    action_type: str,
    state: SopState,
    *,
    round: int = 0,
    doc_type: str | None = None,
) -> dict[str, Any] | None:
    """One `ProposedAction` (contracts/agent-state.md) as JSON, or None (see `action_payload`).
    `round` (M5.4c, m5b-plan §4.4): the approval round whose key the action gets; 0 = the M5a
    key (`revalidate` rebuilds later rounds with this same builder). `doc_type` (M6.3): one of
    several documents named; its code is part of the key's entity (`<so_no>/<code>`), so each
    document's send has a key of its own (a single document keeps the M5a key)."""
    payload = action_payload(action_type, state, doc_type=doc_type)
    identity = run_identity_from_state(state)
    if payload is None or identity.acting_buyer_id is None:
        return None
    so_no = str(payload["so_no"])
    key_entity = so_no if doc_type is None else f"{so_no}/{doc_type}"
    hashed = {**dict.fromkeys(HASH_OPTIONAL_ARGS.get(action_type, ())), **payload}
    version = _version(_order(state)) if action_type in ORDER_VERSIONED else None
    verdict = state.get("verdict")
    decision = verdict.get("decision") if verdict else None
    rationale = (
        f"{state['sop_id']}: {action_type} for {so_no}; policy verdict {decision}"
        if decision
        else f"{state['sop_id']}: {action_type} for {so_no}; no policy, a supervisor approves"
    )
    ordinal = int(state.get("ordinal", 0))
    extra: dict[str, Any] = {}
    if action_type == CREATE_CLAIM:
        extra[FOLLOW_UP] = FOLLOW_UP_MONEY  # D-CLAIM-1: the money action follows the claim
    return {
        "action_type": action_type,
        "tier": TIERS[action_type],
        "so_no": so_no,
        "sop_ordinal": ordinal,
        "payload": payload,
        "expected_version": version,
        "approval_version": version,
        "payload_hash": payload_hash(action_type, identity.acting_buyer_id, hashed),
        "idempotency_key": idempotency_key(
            ticket_id=state["ticket_id"],
            message_id=state["message_id"],
            subtask_ordinal=ordinal,
            action_type=action_type,
            entity_id=key_entity,
            round=round,
        ),
        "rationale": rationale,
        # m5b-plan §5.1: the read that produced the version (code-built, never model-visible)
        "version_source": {"tool": VERSION_TOOL, "args": {"ref": so_no}},
        **extra,
    }


def call_arguments(action: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments the write call of `action` would be built with (contracts/mcp-tools.md):
    the payload, `expected_version` for an order tool and the `idempotency_key`; never the
    approval token (none exists before approval)."""
    arguments = dict(cast(Mapping[str, Any], action["payload"]))
    if action["action_type"] in ORDER_VERSIONED:
        arguments["expected_version"] = action.get("expected_version")
    arguments["idempotency_key"] = action["idempotency_key"]
    return arguments


def proposal_fits(
    action: Mapping[str, Any], schemas: Mapping[str, Mapping[str, Any]] | None
) -> bool:
    """contracts/agent-state.md: a proposed action is "validated against the tool schema before
    gating". The call's arguments must fit the tool's input schema from commerce-mcp's tool list
    (`agent.tools.mcp_caller.fits_schema`); no schema for the tool fits nothing (fail closed)."""
    schema = None if schemas is None else schemas.get(str(action["action_type"]))
    return schema is not None and fits_schema(call_arguments(action), schema)


def proposed_event(state: SopState, action: Mapping[str, Any]) -> dict[str, Any]:
    """Payload of `sop.action_proposed`: ids and the payload hash, never the payload's text."""
    return {
        "message_id": state["message_id"],
        "sop_id": state["sop_id"],
        "action_type": action["action_type"],
        "entity_id": action["so_no"],
        "payload_hash": action["payload_hash"],
        "idempotency_key": action["idempotency_key"],
        "expected_version": action.get("expected_version"),
    }


async def sop_propose(state: SopState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    spec = _spec(state)
    schemas = ctx.deps.mcp_tool_schemas
    proposed: list[dict[str, Any]] = []
    events: list[tuple[str, str, dict[str, Any]]] = []  # (type, actor, payload), in order
    for action_type in spec.actions:
        for action in proposed_actions(action_type, state):
            if proposal_fits(action, schemas):
                proposed.append(action)
                events.append(
                    (EVENT_ACTION_PROPOSED, ACTOR_PROPOSED, proposed_event(state, action))
                )
            else:
                _log.warning(
                    "sop_proposal_invalid",
                    ticket_id=state["ticket_id"],
                    sop_id=spec.sop_id,
                    action_type=action_type,
                )
                invalid = {
                    "message_id": state["message_id"],
                    "sop_id": spec.sop_id,
                    "action_type": action_type,
                }
                events.append((EVENT_PROPOSAL_INVALID, ACTOR_SYSTEM, invalid))
    update: dict[str, Any] = {"path": _path(state, PROPOSE), "proposed_actions": proposed}
    if any(type_ == EVENT_PROPOSAL_INVALID for type_, _, _ in events):
        update["review_reason"] = INVALID_PROPOSAL

    async def write(session: AsyncSession) -> dict[str, Any]:
        for type_, actor, payload in events:
            await append_event(
                session,
                ticket_id=UUID(state["ticket_id"]),
                type=type_,
                actor=actor,
                payload=payload,
            )
        return update

    return await record_effect(ctx, PROPOSE, write, seq=seq_of(state))


__all__ = [
    "BUYER_MESSAGE_NEEDS_REPLY",
    "DECIDE",
    "EVENT_ACTION_PROPOSED",
    "EVENT_PROPOSAL_INVALID",
    "EVENT_STARTED",
    "EVENT_VERDICT",
    "EXTRACT",
    "FOLLOW_UP",
    "FOLLOW_UP_MONEY",
    "INVALID_PROPOSAL",
    "NEEDS_INFO",
    "PROPOSE",
    "RECIPIENT_EMAIL",
    "START",
    "UNSUPPORTED_CHANGE",
    "UNVERIFIED_RECIPIENT",
    "UNVERIFIED_SENDER",
    "ChangeLine",
    "ClaimLine",
    "action_payload",
    "action_prerequisites",
    "buyer_facts_needed",
    "call_arguments",
    "change_kind_of",
    "decide_update",
    "extraction_schema",
    "fx_call_arguments",
    "keep_statements",
    "missing_facts",
    "needs_account_data",
    "proposal_fits",
    "proposed_action",
    "proposed_actions",
    "proposed_event",
    "record_repeats",
    "sop_decide",
    "sop_extract",
    "sop_propose",
    "sop_start",
    "start_reason",
    "verdict_event",
    "without_repeats",
]
