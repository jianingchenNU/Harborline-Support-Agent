"""The eight write tools (contracts/mcp-tools.md "Write tools", plan.md §4.5).

Every write runs the same CHECK ORDER (owner-approved, design M2.3):

1. schema + `_meta` (acting buyer AND ticket id) + buyer ownership through gateway reads;
2. idempotency: the mcp row (completed + same payload hash → the stored result; another hash →
   `ValidationError(idempotency_key_reuse)`; pending → the ERP ledger decides: found → complete
   the row from it; missing and younger than `PENDING_TIMEOUT` → `Conflict` "in progress"
   (retryable); older → not applied, continue); no mcp row → the ERP ledger (found → record the
   row as completed and return the ERP's result);
3. the per-entity lock `(entity_type, entity_id)`, then (2) again under the lock;
4. re-read the version under the lock; `expected_version` differs → `Conflict(current_version)`;
5. server-side policy with facts ONLY from gateway/store reads (never from the request);
   reject / escalate / needs_info → `PolicyRejected`; an engine failure fails closed;
6. approval token for R2/R3 unless the verdict is `auto_approve` (R2 tools without a policy
   always need one): signature/expiry → jti not used ("token already used") → scope (tool,
   entity, amount, ticket, idempotency key, `ver` = the entity's current version, `ph` = this
   call's payload hash) → roles cover the verdict's approvers. A scope mismatch does not spend
   the token (the jti is burned only at step 8);
7. invariants (amount ≤ the policy's eligible amount; refunded + amount ≤ paid);
8. `begin_write`: the pending row and the token's jti, committed together BEFORE the ERP call;
9. the gateway write with the SAME idempotency key (one call; the ERP ledger row is written in
   the same ERP transaction);
10. `complete_write`; 11. one `write_audit` entry, also for every failure after step 1.

There is no shared transaction between the mcp schema and the ERP. An ERP failure at (9) leaves
the row pending and the token spent: a retry with the same key finds the ERP ledger entry if the
write landed (timeout after commit) and otherwise needs a new approval. A replay of a completed key
never writes an audit entry; a recovery from the ERP ledger writes one (`recovered=True`) with the
original decision, so it counts once toward the 30-day auto-approved cap.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Annotated, Any, Literal, cast

import structlog
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.tools import Tool
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError

from commerce_mcp.deps import Deps
from commerce_mcp.store import AuditEntry, IdempotencyKeyExists, JtiAlreadyUsed
from commerce_mcp.tokens import ApprovalGrant, ApprovalScope, check_scope, decode_approval_token
from commerce_mcp.tools.read import ACTING_BUYER_META_KEY, acting_buyer_from_meta
from commerce_mcp.tools.write_models import (
    ClaimCreatedOut,
    ClaimLineIn,
    ClaimLineOut,
    ContactFieldsIn,
    ContactUpdatedOut,
    CreditNoteIssuedOut,
    DocumentSentOut,
    LineChangeIn,
    OrderCancelledOut,
    OrderChangedOut,
    OrderLineChangedOut,
    RefundIssuedOut,
    RmaCreatedOut,
    RmaLineIn,
    RmaLineOut,
    ShipToIn,
)
from common.errors import (
    Conflict,
    HarborlineError,
    NotFound,
    PolicyRejected,
    Unauthorized,
    ValidationError,
)
from common.money import CurrencyMismatchError, Money, convert
from erp_gateway.idempotency import canonical
from erp_gateway.models import (
    ClaimLineInput,
    ClaimView,
    Contact,
    CreditNoteResult,
    DocType,
    DocumentView,
    IdempotencyRecord,
    InvoiceView,
    LineChange,
    OrderDetail,
    RefundView,
    RmaLineInput,
    RmaView,
)
from policy import PolicyError, PolicyVerdict
from policy.facts import CancellationFacts, ClaimsRefundsFacts, OrderChangeFacts

log = structlog.get_logger("commerce_mcp")

Ctx = Context[Any, Any]
Tier = Literal["R1", "R2", "R3"]

TICKET_META_KEY = "ticket_id"
PENDING_TIMEOUT = timedelta(seconds=30)
AUTO_WINDOW = timedelta(days=30)
# R2 tools without a policy (create_rma, update_contact) always need a supervisor's approval.
DEFAULT_APPROVERS: frozenset[str] = frozenset({"supervisor"})
TIERS: dict[str, Tier] = {
    "send_document": "R1",
    "create_claim": "R1",
    "request_order_change": "R2",
    "cancel_order": "R2",
    "create_rma": "R2",
    "update_contact": "R2",
    "issue_credit_note": "R3",
    "issue_refund": "R3",
}
# Arguments that never enter the payload hash: a retry may carry a stale version or a new token.
HASH_EXCLUDED = frozenset({"expected_version", "idempotency_key", "approval_token"})

SALE_ORDER = "sale.order"
PARTNER = "res.partner"

IdempotencyKey = Annotated[str, Field(min_length=1, max_length=200)]
Ref = Annotated[str, Field(min_length=1, max_length=64)]
Version = Annotated[str, Field(min_length=1, max_length=64)]
ReasonCode = Annotated[str, Field(min_length=1, max_length=64)]
Description = Annotated[str, Field(min_length=1, max_length=4000)]
EvidenceUri = Annotated[str, Field(min_length=1, max_length=1000)]
Token = Annotated[str, Field(min_length=1, max_length=8192)]
WriteClaimType = Literal["damage", "shortage", "wrong_item", "quality"]


# --- the write engine ------------------------------------------------------------------------
@dataclass(slots=True)
class _Write:
    """One write call after step 1 (validated, owned) with its per-tool behaviour."""

    deps: Deps
    tool: str
    buyer: str
    ticket: str
    key: str
    payload_hash: str
    entity_type: str
    entity_id: str
    operation: str  # the gateway method (ERP ledger `operation`)
    out_model: type[BaseModel]
    execute: Callable[[OrderDetail | None, PolicyVerdict | None], Awaitable[BaseModel]]
    recover: Callable[[IdempotencyRecord], Awaitable[BaseModel]]
    token: str | None = None
    amount: Money | None = None
    order: OrderDetail | None = None
    so_no: str | None = None  # re-read under the lock when `expected_version` is set
    expected_version: str | None = None
    # the entity's version as the approver must have seen it (`ver`), read under the lock;
    # None: the order version re-read at step 4
    current_version: Callable[[], Awaitable[str]] | None = None
    policy: Callable[[OrderDetail | None], Awaitable[PolicyVerdict]] | None = None
    invariants: Callable[[OrderDetail | None, PolicyVerdict | None], Awaitable[None]] | None = None
    after_success: Callable[[BaseModel], Awaitable[None]] | None = None

    @property
    def tier(self) -> Tier:
        return TIERS[self.tool]


@dataclass(slots=True)
class _AuditState:
    decision: str | None = None
    policy_id: str | None = None
    policy_version: str | None = None
    rule_ids: tuple[str, ...] = ()
    approvers: tuple[str, ...] = ()
    jti: str | None = None
    apr_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict[str, Any])

    def verdict(self, v: PolicyVerdict) -> None:
        self.decision = v.decision
        self.policy_id = v.policy_id
        self.policy_version = v.policy_version
        self.rule_ids = tuple(v.rule_ids)

    def grant(self, g: ApprovalGrant) -> None:
        self.jti, self.apr_id, self.approvers = g.jti, g.apr_id, tuple(g.approver_ids)


@dataclass(frozen=True, slots=True)
class _Idem:
    result: BaseModel | None = None
    recovered: bool = False
    stale_pending: bool = False
    # Decision of the original write for a recovery (None: the mcp row was lost).
    decision: str | None = None


def payload_hash(tool: str, buyer: str, args: Mapping[str, Any]) -> str:
    """sha256 over canonical JSON of {tool, buyer, args}; version/key/token excluded.

    Public contract (contracts/agent-state.md): the idempotency payload hash AND the approval
    token's `ph` claim. `args` are the tool's declared arguments except `HASH_EXCLUDED`, absent
    optional ones as None; a nested model (e.g. update_contact's `fields`) carries all of its
    fields."""
    envelope = {
        "tool": tool,
        "buyer_id": buyer,
        "args": {k: canonical(v) for k, v in args.items() if k not in HASH_EXCLUDED},
    }
    text = json.dumps(envelope, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


CONTACT_VERSION_FIELDS = ("name", "email", "phone", "role", "verified")


def contact_version(contact: Contact) -> str:
    """A contact's version for approval tokens (`ver`; the ERP keeps none for res.partner):
    "c:" + sha256(canonical JSON of {name, email, phone, role, verified})[:16]."""
    fields = {name: getattr(contact, name) for name in CONTACT_VERSION_FIELDS}
    text = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    return "c:" + hashlib.sha256(text.encode()).hexdigest()[:16]


def _key_reuse(key: str) -> ValidationError:
    return ValidationError(
        "idempotency_key_reuse: the key was used with a different payload",
        details={"idempotency_key": key},
    )


def _dump(model: BaseModel) -> dict[str, Any]:
    return model.model_dump(mode="json", by_alias=True)


async def _idempotency(w: _Write) -> _Idem:
    """Step 2 (and its re-check under the lock)."""
    store, erp = w.deps.store, w.deps.erp
    record = await store.get_idempotency(w.key)
    if record is not None:
        if record.tool != w.tool or record.payload_hash != w.payload_hash:
            raise _key_reuse(w.key)
        if record.status == "completed" and record.result is not None:
            return _Idem(result=w.out_model.model_validate(record.result))
        ledger = await erp.lookup_idempotency(w.key)
        if ledger is not None:
            result = await _from_ledger(w, ledger)
            await store.complete_write(w.key, _dump(result))
            return _Idem(result=result, recovered=True, decision=record.decision)
        if w.deps.clock() - record.created_at < PENDING_TIMEOUT:
            raise Conflict(
                "a write with this idempotency_key is in progress; retry shortly",
                retryable=True,
                details={"idempotency_key": w.key},
            )
        return _Idem(stale_pending=True)  # the earlier attempt never reached the ERP
    ledger = await erp.lookup_idempotency(w.key)
    if ledger is None:
        return _Idem()
    result = await _from_ledger(w, ledger)
    try:
        await store.begin_write(
            key=w.key, tool=w.tool, payload_hash=w.payload_hash, jti=None, apr_id=None
        )
    except IdempotencyKeyExists:
        return await _idempotency(w)  # a concurrent call rebuilt the row first
    await store.complete_write(w.key, _dump(result))
    return _Idem(result=result, recovered=True)


async def _from_ledger(w: _Write, ledger: IdempotencyRecord) -> BaseModel:
    if ledger.operation != w.operation:
        raise _key_reuse(w.key)
    result = await w.recover(ledger)  # the gateway re-checks the payload hash itself
    if w.after_success is not None:
        await w.after_success(result)
    return result


def _policy_rejected(verdict: PolicyVerdict, message: str | None = None) -> PolicyRejected:
    reason = "; ".join(verdict.reasons) if verdict.reasons else None
    return PolicyRejected(
        message
        or f"policy {verdict.policy_id} decided {verdict.decision}"
        + (f": {reason}" if reason else ""),
        details={
            "decision": verdict.decision,
            "policy_id": verdict.policy_id,
            "policy_version": verdict.policy_version,
            "rule_ids": list(verdict.rule_ids),
            "reasons": list(verdict.reasons),
            "ask_for": list(verdict.ask_for),
        },
    )


async def _authorize(
    w: _Write, verdict: PolicyVerdict | None, audit: _AuditState, version: str | None
) -> ApprovalGrant | None:
    """Step 6. Returns the grant, or None when no token is needed (R1, auto_approve)."""
    if w.tier == "R1":
        return None
    if verdict is not None and verdict.decision == "auto_approve":
        return None  # a token sent along is ignored (and not spent)
    required = verdict.approvers if verdict is not None else DEFAULT_APPROVERS
    if w.token is None:
        raise Unauthorized(
            "approval token required for this action",
            details={"required_approvers": sorted(required)},
        )
    grant = decode_approval_token(w.token, w.deps.keys, now=w.deps.clock())
    audit.grant(grant)
    if await w.deps.store.is_jti_used(grant.jti):
        raise Unauthorized("approval token already used; a new approval is needed")
    if version is None:  # pragma: no cover - every R2/R3 tool has a version
        raise Unauthorized("approval token scope mismatch")
    check_scope(
        grant,
        ApprovalScope(
            action_type=w.tool,
            entity_type=w.entity_type,
            entity_id=w.entity_id,
            amount=w.amount,
            ticket_id=w.ticket,
            idempotency_key=w.key,
            version=version,
            payload_hash=w.payload_hash,
        ),
    )
    if not required <= grant.approver_roles:
        raise Unauthorized(
            "approval does not cover required approvers",
            details={"required_approvers": sorted(required)},
        )
    return grant


async def _run(w: _Write) -> BaseModel:
    """Steps 2-11 for one validated, owned write."""
    audit = _AuditState()
    deps = w.deps
    try:
        idem = await _idempotency(w)
        if idem.result is not None:
            if idem.recovered:
                await _append_audit(w, audit, "ok", recovered=True, decision=idem.decision)
            return idem.result
        async with deps.store.entity_lock(w.entity_type, w.entity_id):
            idem = await _idempotency(w)
            if idem.result is not None:
                if idem.recovered:
                    await _append_audit(w, audit, "ok", recovered=True, decision=idem.decision)
                return idem.result
            current = w.order
            if w.expected_version is not None and w.so_no is not None:
                current = await deps.erp.get_order(w.buyer, w.so_no)
                if current.version != w.expected_version:
                    raise Conflict(
                        f"order {current.so_no} changed since version {w.expected_version} "
                        "was read",
                        details={"current_version": current.version},
                    )
            version: str | None = None
            if w.current_version is not None:
                version = await w.current_version()
            elif w.expected_version is not None and current is not None:
                version = current.version  # == expected_version after the check above
            verdict: PolicyVerdict | None = None
            if w.policy is not None:
                verdict = await w.policy(current)
                audit.verdict(verdict)
                if verdict.decision not in ("auto_approve", "needs_approval"):
                    raise _policy_rejected(verdict)
            grant = await _authorize(w, verdict, audit, version)
            if w.invariants is not None:
                await w.invariants(current, verdict)
            try:
                await deps.store.begin_write(
                    key=w.key,
                    tool=w.tool,
                    payload_hash=w.payload_hash,
                    jti=grant.jti if grant else None,
                    apr_id=grant.apr_id if grant else None,
                    rearm_pending_before=(
                        deps.clock() - PENDING_TIMEOUT if idem.stale_pending else None
                    ),
                    decision=verdict.decision if verdict is not None else None,
                )
            except JtiAlreadyUsed:
                raise Unauthorized(
                    "approval token already used; a new approval is needed"
                ) from None
            except IdempotencyKeyExists:
                raise Conflict(
                    "a write with this idempotency_key is in progress; retry shortly",
                    retryable=True,
                    details={"idempotency_key": w.key},
                ) from None
            result = await w.execute(current, verdict)
            await deps.store.complete_write(w.key, _dump(result))
            if w.after_success is not None:
                await w.after_success(result)
        await _append_audit(w, audit, "ok")
        return result
    except HarborlineError as exc:
        await _append_audit(w, audit, exc.type)
        raise
    except Exception:
        await _append_audit(w, audit, "Unavailable")  # the envelope's type for a crash
        raise


async def _append_audit(
    w: _Write,
    audit: _AuditState,
    outcome: str,
    *,
    recovered: bool = False,
    decision: str | None = None,
) -> None:
    """One write_audit row. A recovery keeps the original decision from the pending row (so an
    auto-approved write still counts toward the 30-day cap); "ledger_recovered" when unknown."""
    entry = AuditEntry(
        at=w.deps.clock(),
        tool=w.tool,
        tier=w.tier,
        acting_buyer_id=w.buyer,
        ticket_id=w.ticket,
        idempotency_key=w.key,
        entity_type=w.entity_type,
        entity_id=w.entity_id,
        outcome=outcome,
        error_type=None if outcome == "ok" else outcome,
        decision=(decision or "ledger_recovered") if recovered else audit.decision,
        policy_id=audit.policy_id,
        policy_version=audit.policy_version,
        rule_ids=audit.rule_ids,
        approvers=audit.approvers,
        jti=audit.jti,
        apr_id=audit.apr_id,
        amount_minor=None if w.amount is None else w.amount.amount_minor,
        currency=None if w.amount is None else w.amount.currency,
        recovered=recovered,
    )
    try:
        await w.deps.store.append_audit(entry)
    except Exception:
        # The audit write must not hide the tool's own outcome; it is logged loudly instead.
        log.exception("mcp.write_audit_failed", tool=w.tool, idempotency_key=w.key)
        raise


# --- _meta ----------------------------------------------------------------------------------
def _meta_str(ctx: Ctx, key: str) -> str | None:
    meta: object = ctx.request_context.meta
    if not isinstance(meta, Mapping):
        return None
    value: object = cast(Mapping[str, object], meta).get(key)
    if not isinstance(value, str) or not value.strip():
        return None
    return value


def _require_meta(ctx: Ctx) -> tuple[str, str]:
    buyer = acting_buyer_from_meta(ctx.request_context.meta)
    if buyer is None:
        raise Unauthorized(f"write tools require _meta.{ACTING_BUYER_META_KEY}")
    ticket = _meta_str(ctx, TICKET_META_KEY)
    if ticket is None:
        raise Unauthorized(f"write tools require _meta.{TICKET_META_KEY}")
    return buyer, ticket


def ticket_from_meta(meta: object) -> str | None:
    if not isinstance(meta, Mapping):
        return None
    value: object = cast(Mapping[str, object], meta).get(TICKET_META_KEY)
    return value if isinstance(value, str) and value.strip() else None


# --- facts (server side, from gateway/store reads only) --------------------------------------
async def _fx_to_usd(deps: Deps, currency: str) -> Any:
    return (await deps.erp.get_fx_rate(currency, "USD")).rate


async def _auto_approved_30d(deps: Deps, buyer: str, currency: str) -> Money:
    total = Money.zero(currency)
    for m in await deps.store.auto_approved_total(buyer, deps.clock() - AUTO_WINDOW):
        if m.currency == currency:
            total = total + m
        else:
            rate = (await deps.erp.get_fx_rate(m.currency, currency)).rate
            total = total + convert(m, rate, currency)
    return total


async def _delivered_on(deps: Deps, order: OrderDetail) -> date | None:
    """Date of the latest ACT EQUIPMENT GTOT at the POD (delivery to the consignee)."""
    if order.bl_no is None or order.pod is None:
        return None
    try:
        events = await deps.logistics.list_events(order.bl_no)
    except NotFound:
        return None
    gtot = [
        e
        for e in events
        if e.event_type == "EQUIPMENT"
        and e.classifier == "ACT"
        and e.code == "GTOT"
        and e.location == order.pod
    ]
    if not gtot:
        return None
    return max(e.event_datetime for e in gtot).date()


def _unit_prices(order: OrderDetail) -> dict[str, Money]:
    return {line.sku: line.unit_price for line in order.lines}


def _evaluate(deps: Deps, policy_id: str, build: Callable[[], BaseModel]) -> PolicyVerdict:
    """Build the facts and evaluate; any failure fails closed as PolicyRejected."""
    try:
        return deps.policies.evaluate(policy_id, build())
    except (PolicyError, PydanticValidationError, CurrencyMismatchError, ValueError) as exc:
        log.warning("mcp.policy_unevaluable", policy_id=policy_id, error=type(exc).__name__)
        raise PolicyRejected(
            "policy could not be evaluated",
            details={"decision": "escalate", "policy_id": policy_id, "rule_ids": []},
        ) from None


def _overpaid(order: OrderDetail, invoices: list[InvoiceView]) -> Money:
    """What the buyer paid beyond what is due, not yet given back (ERP facts only):

        max(0, paid - max(total, sum of invoice amounts) - refunded)

    `max(total, invoiced)`: a deposit paid before invoicing is not an overpayment. `refunded`
    (every credit note and refund already issued on the order) is SUBTRACTED rather than netted
    against the invoices: each refund books a credit note too, so "invoices net of credits"
    would leave the overpaid amount unchanged after an overpayment refund and let it be paid
    again. Claim credits are settled through the claim path (claim_id), not from this amount."""
    invoiced = Money.zero(order.currency)
    for invoice in invoices:
        if invoice.kind == "invoice":
            invoiced = invoiced + invoice.amount  # another currency raises: fails closed
    due = max(order.total.amount_minor, invoiced.amount_minor)
    left = order.paid.amount_minor - due - order.refunded.amount_minor
    return Money(amount_minor=max(0, left), currency=order.currency)


def _order_or_fail(order: OrderDetail | None) -> OrderDetail:
    if order is None:  # pragma: no cover - order tools always load the order in step 1
        raise NotFound("order not found")
    return order


# --- result projections ----------------------------------------------------------------------
def _doc_out(d: DocumentView) -> DocumentSentOut:
    return DocumentSentOut(
        doc_id=d.doc_id,
        type=d.doc_type,
        number=d.number,
        issued_at=d.issued_at,
        sent_at=d.sent_at,
        sent_to=d.sent_to,
    )


def _claim_out(c: ClaimView) -> ClaimCreatedOut:
    return ClaimCreatedOut(
        claim_id=c.claim_id,
        so_no=c.so_no,
        type=c.claim_type,
        status=c.status,
        amount=c.amount,
        opened_at=c.opened_at,
        lines=[ClaimLineOut(sku=ln.sku, qty_affected=ln.qty_affected) for ln in c.lines],
    )


def _changed_out(o: OrderDetail) -> OrderChangedOut:
    return OrderChangedOut(
        so_no=o.so_no,
        status=o.status,
        version=o.version,
        lines=[
            OrderLineChangedOut(
                sku=ln.sku, desc=ln.description, qty=ln.qty, unit_price=ln.unit_price
            )
            for ln in o.lines
        ],
    )


def _rma_out(r: RmaView) -> RmaCreatedOut:
    return RmaCreatedOut(
        rma_id=r.rma_id,
        so_no=r.so_no,
        lines=[RmaLineOut(sku=ln.sku, qty=ln.qty) for ln in r.lines],
        state=r.state,
        order_version=r.order_version,
    )


def _contact_out(c: Contact) -> ContactUpdatedOut:
    return ContactUpdatedOut(
        contact_id=c.contact_id,
        buyer_id=c.buyer_id,
        name=c.name,
        phone=c.phone,
        role=c.role,
        verified=c.verified,
    )


def _credit_out(c: CreditNoteResult) -> CreditNoteIssuedOut:
    return CreditNoteIssuedOut(
        credit_note_id=c.credit_note_id,
        number=c.number,
        amount=c.amount,
        invoice_number=c.invoice_number,
        order_version=c.order_version,
    )


def _refund_out(r: RefundView) -> RefundIssuedOut:
    return RefundIssuedOut(refund_id=r.refund_id, amount=r.amount, status=r.status)


# --- the tools -------------------------------------------------------------------------------
def _annotations(tier: Tier) -> ToolAnnotations:
    return ToolAnnotations(
        read_only_hint=False, destructive_hint=tier != "R1", idempotent_hint=True
    )


def write_tools(deps: Deps) -> list[Tool]:
    """Build the eight write tools bound to `deps`."""
    erp = deps.erp

    def base(
        tool: str,
        buyer: str,
        ticket: str,
        key: str,
        args: Mapping[str, Any],
        **kw: Any,
    ) -> _Write:
        return _Write(
            deps=deps,
            tool=tool,
            buyer=buyer,
            ticket=ticket,
            key=key,
            payload_hash=payload_hash(tool, buyer, args),
            **kw,
        )

    async def send_document(
        so_no: Ref, doc_type: DocType, to_contact_id: Ref, idempotency_key: IdempotencyKey, ctx: Ctx
    ) -> DocumentSentOut:
        """Send an issued trade document of the order to a verified contact of the buyer (R1)."""
        buyer, ticket = _require_meta(ctx)
        order = await erp.get_order(buyer, so_no)
        contact = await erp.get_contact(buyer, to_contact_id)
        if not contact.verified:
            raise ValidationError("documents go only to verified contacts of the buyer")
        docs = [
            d
            for d in await erp.list_documents(buyer, order.so_no)
            if d.doc_type == doc_type and d.issued_at is not None
        ]
        if not docs:
            raise NotFound(f"no issued {doc_type} document on order {order.so_no}")
        doc = docs[0]

        async def execute(_o: OrderDetail | None, _v: PolicyVerdict | None) -> BaseModel:
            return _doc_out(
                await erp.register_document_sent(
                    buyer,
                    order.so_no,
                    doc_id=doc.doc_id,
                    to_email=contact.email,
                    sent_at=deps.clock(),
                    idempotency_key=idempotency_key,
                )
            )

        async def recover(ledger: IdempotencyRecord) -> BaseModel:
            # The send time is part of the ERP payload, so the call cannot be repeated: read the
            # registered document back instead.
            current = next(
                (d for d in await erp.list_documents(buyer, order.so_no) if d.doc_id == doc.doc_id),
                None,
            )
            if current is None or (current.sent_to or "").lower() != contact.email.lower():
                raise _key_reuse(idempotency_key)
            return _doc_out(current)

        args = {"so_no": so_no, "doc_type": doc_type, "to_contact_id": to_contact_id}
        return cast(
            DocumentSentOut,
            await _run(
                base(
                    "send_document",
                    buyer,
                    ticket,
                    idempotency_key,
                    args,
                    entity_type=SALE_ORDER,
                    entity_id=order.so_no,
                    operation="register_document_sent",
                    out_model=DocumentSentOut,
                    execute=execute,
                    recover=recover,
                    order=order,
                )
            ),
        )

    async def create_claim(
        so_no: Ref,
        type: WriteClaimType,
        lines: Annotated[list[ClaimLineIn], Field(min_length=1, max_length=100)],
        description: Description,
        idempotency_key: IdempotencyKey,
        ctx: Ctx,
        evidence_uris: Annotated[list[EvidenceUri], Field(max_length=50)] | None = None,
    ) -> ClaimCreatedOut:
        """Open a claim on an order (damage, shortage, wrong item, quality); no money moves (R1)."""
        buyer, ticket = _require_meta(ctx)
        order = await erp.get_order(buyer, so_no)
        on_order = {ln.sku for ln in order.lines}
        if any(ln.sku not in on_order for ln in lines):
            raise ValidationError("claim lines must name SKUs of the order")
        uris = list(evidence_uris or [])
        gateway_lines = [ClaimLineInput(sku=ln.sku, qty_affected=ln.qty_affected) for ln in lines]

        async def call() -> ClaimView:
            return await erp.create_claim(
                buyer,
                order.so_no,
                claim_type=type,
                lines=gateway_lines,
                description=description,
                idempotency_key=idempotency_key,
            )

        async def execute(_o: OrderDetail | None, _v: PolicyVerdict | None) -> BaseModel:
            return _claim_out(await call())

        async def recover(_ledger: IdempotencyRecord) -> BaseModel:
            return _claim_out(await call())

        async def after_success(result: BaseModel) -> None:
            if uris:
                await deps.store.record_claim_evidence(cast(ClaimCreatedOut, result).claim_id, uris)

        args = {
            "so_no": so_no,
            "type": type,
            "lines": lines,
            "description": description,
            "evidence_uris": uris,
        }
        return cast(
            ClaimCreatedOut,
            await _run(
                base(
                    "create_claim",
                    buyer,
                    ticket,
                    idempotency_key,
                    args,
                    entity_type=SALE_ORDER,
                    entity_id=order.so_no,
                    operation="create_claim",
                    out_model=ClaimCreatedOut,
                    execute=execute,
                    recover=recover,
                    after_success=after_success,
                    order=order,
                )
            ),
        )

    async def request_order_change(
        so_no: Ref,
        expected_version: Version,
        idempotency_key: IdempotencyKey,
        ctx: Ctx,
        changes: Annotated[list[LineChangeIn], Field(min_length=1, max_length=100)] | None = None,
        ship_to: ShipToIn | None = None,
        approval_token: Token | None = None,
    ) -> OrderChangedOut:
        """Change line quantities or the ship-to address before the order is ready to ship (R2)."""
        buyer, ticket = _require_meta(ctx)
        if (changes is None) == (ship_to is None):
            raise ValidationError(
                "give either changes or ship_to", details={"fields": ["changes", "ship_to"]}
            )
        order = await erp.get_order(buyer, so_no)
        prices = _unit_prices(order)
        if changes is not None and any(c.sku not in prices for c in changes):
            raise ValidationError("changes must name SKUs of the order")
        gateway_changes = [LineChange(sku=c.sku, new_qty=c.new_qty) for c in changes or []]

        async def policy(current: OrderDetail | None) -> PolicyVerdict:
            o = _order_or_fail(current)
            fx = await _fx_to_usd(deps, o.currency)
            flags = (await erp.get_buyer(buyer)).account_flags

            def build() -> BaseModel:
                delta = Money.zero(o.currency)
                by_sku = {ln.sku: ln for ln in o.lines}
                for c in changes or []:
                    line = by_sku[c.sku]
                    delta = delta + Money(
                        amount_minor=(c.new_qty - line.qty) * line.unit_price.amount_minor,
                        currency=o.currency,
                    )
                return OrderChangeFacts(
                    order_status=o.status,
                    buyer_flags=list(flags),
                    sender_verified=True,
                    fx_to_usd=fx,
                    change_kind="ship_to" if ship_to is not None else "qty",
                    value_delta=delta,
                    destination_country=ship_to.country if ship_to is not None else None,
                )

            return _evaluate(deps, "order_change", build)

        async def invariants(_o: OrderDetail | None, _v: PolicyVerdict | None) -> None:
            if ship_to is not None:
                # The ERP gateway has no ship-to write (erp-integration §5): a human changes the
                # address in the ERP. Refused before any token is spent.
                raise ValidationError(
                    "ship_to changes cannot be executed by commerce-mcp; hand over to a human"
                )

        async def call(version: str) -> OrderDetail:
            return await erp.change_order_lines(
                buyer,
                order.so_no,
                expected_version=version,
                changes=gateway_changes,
                idempotency_key=idempotency_key,
            )

        async def execute(_o: OrderDetail | None, _v: PolicyVerdict | None) -> BaseModel:
            return _changed_out(await call(expected_version))

        async def recover(_ledger: IdempotencyRecord) -> BaseModel:
            return _changed_out(await call(expected_version))

        args = {
            "so_no": so_no,
            "changes": changes,
            "ship_to": ship_to,
        }
        return cast(
            OrderChangedOut,
            await _run(
                base(
                    "request_order_change",
                    buyer,
                    ticket,
                    idempotency_key,
                    args,
                    entity_type=SALE_ORDER,
                    entity_id=order.so_no,
                    operation="change_order_lines",
                    out_model=OrderChangedOut,
                    execute=execute,
                    recover=recover,
                    order=order,
                    so_no=order.so_no,
                    expected_version=expected_version,
                    policy=policy,
                    invariants=invariants,
                    token=approval_token,
                )
            ),
        )

    async def cancel_order(
        so_no: Ref,
        expected_version: Version,
        reason_code: ReasonCode,
        idempotency_key: IdempotencyKey,
        ctx: Ctx,
        approval_token: Token | None = None,
    ) -> OrderCancelledOut:
        """Cancel an order before shipping; the fee is computed by the cancellation policy (R2)."""
        buyer, ticket = _require_meta(ctx)
        order = await erp.get_order(buyer, so_no)

        async def policy(current: OrderDetail | None) -> PolicyVerdict:
            o = _order_or_fail(current)
            fx = await _fx_to_usd(deps, o.currency)
            flags = (await erp.get_buyer(buyer)).account_flags
            return _evaluate(
                deps,
                "cancellation",
                lambda: CancellationFacts(
                    order_status=o.status,
                    buyer_flags=list(flags),
                    sender_verified=True,
                    fx_to_usd=fx,
                    affected_lines_value=o.total,
                ),
            )

        async def call() -> OrderDetail:
            return await erp.cancel_order(
                buyer,
                order.so_no,
                expected_version=expected_version,
                reason_code=reason_code,
                idempotency_key=idempotency_key,
            )

        async def execute(_o: OrderDetail | None, verdict: PolicyVerdict | None) -> BaseModel:
            fee = verdict.computed.get("fee") if verdict is not None else None
            if not isinstance(fee, Money):
                raise PolicyRejected(
                    "the cancellation policy computed no fee",
                    details={"decision": "escalate", "policy_id": "cancellation", "rule_ids": []},
                )
            o = await call()
            return OrderCancelledOut(so_no=o.so_no, status=o.status, version=o.version, fee=fee)

        async def recover(_ledger: IdempotencyRecord) -> BaseModel:
            o = await call()
            return OrderCancelledOut(so_no=o.so_no, status=o.status, version=o.version, fee=None)

        args = {"so_no": so_no, "reason_code": reason_code}
        return cast(
            OrderCancelledOut,
            await _run(
                base(
                    "cancel_order",
                    buyer,
                    ticket,
                    idempotency_key,
                    args,
                    entity_type=SALE_ORDER,
                    entity_id=order.so_no,
                    operation="cancel_order",
                    out_model=OrderCancelledOut,
                    execute=execute,
                    recover=recover,
                    order=order,
                    so_no=order.so_no,
                    expected_version=expected_version,
                    policy=policy,
                    token=approval_token,
                )
            ),
        )

    async def create_rma(
        so_no: Ref,
        expected_version: Version,
        lines: Annotated[list[RmaLineIn], Field(min_length=1, max_length=100)],
        reason_code: ReasonCode,
        idempotency_key: IdempotencyKey,
        ctx: Ctx,
        approval_token: Token | None = None,
    ) -> RmaCreatedOut:
        """Authorise a return of delivered goods; always needs a supervisor's approval (R2)."""
        buyer, ticket = _require_meta(ctx)
        order = await erp.get_order(buyer, so_no)
        on_order = {ln.sku for ln in order.lines}
        if any(ln.sku not in on_order for ln in lines):
            raise ValidationError("RMA lines must name SKUs of the order")
        gateway_lines = [RmaLineInput(sku=ln.sku, qty=ln.qty) for ln in lines]

        async def call() -> RmaView:
            return await erp.create_rma(
                buyer,
                order.so_no,
                expected_version=expected_version,
                lines=gateway_lines,
                reason_code=reason_code,
                idempotency_key=idempotency_key,
            )

        async def execute(_o: OrderDetail | None, _v: PolicyVerdict | None) -> BaseModel:
            return _rma_out(await call())

        async def recover(_ledger: IdempotencyRecord) -> BaseModel:
            return _rma_out(await call())

        args = {"so_no": so_no, "lines": lines, "reason_code": reason_code}
        return cast(
            RmaCreatedOut,
            await _run(
                base(
                    "create_rma",
                    buyer,
                    ticket,
                    idempotency_key,
                    args,
                    entity_type=SALE_ORDER,
                    entity_id=order.so_no,
                    operation="create_rma",
                    out_model=RmaCreatedOut,
                    execute=execute,
                    recover=recover,
                    order=order,
                    so_no=order.so_no,
                    expected_version=expected_version,
                    token=approval_token,
                )
            ),
        )

    async def update_contact(
        contact_id: Ref,
        fields: ContactFieldsIn,
        idempotency_key: IdempotencyKey,
        ctx: Ctx,
        approval_token: Token | None = None,
    ) -> ContactUpdatedOut:
        """Change a contact's name, phone or role (never the email); always needs approval (R2)."""
        buyer, ticket = _require_meta(ctx)
        contact = await erp.get_contact(buyer, contact_id)
        if fields.name is None and fields.phone is None and fields.role is None:
            raise ValidationError("nothing to update", details={"fields": ["fields"]})

        async def call() -> Contact:
            return await erp.update_contact(
                buyer,
                contact.contact_id,
                name=fields.name,
                phone=fields.phone,
                role=fields.role,
                idempotency_key=idempotency_key,
            )

        async def execute(_o: OrderDetail | None, _v: PolicyVerdict | None) -> BaseModel:
            return _contact_out(await call())

        async def current_version() -> str:
            # re-read under the lock: an approval of an older contact state is stale
            return contact_version(await erp.get_contact(buyer, contact.contact_id))

        async def recover(_ledger: IdempotencyRecord) -> BaseModel:
            return _contact_out(await call())

        args = {"contact_id": contact_id, "fields": fields}
        return cast(
            ContactUpdatedOut,
            await _run(
                base(
                    "update_contact",
                    buyer,
                    ticket,
                    idempotency_key,
                    args,
                    entity_type=PARTNER,
                    entity_id=contact.contact_id,
                    operation="update_contact",
                    out_model=ContactUpdatedOut,
                    execute=execute,
                    recover=recover,
                    current_version=current_version,
                    token=approval_token,
                )
            ),
        )

    def money_write(
        tool: Literal["issue_credit_note", "issue_refund"],
        buyer: str,
        ticket: str,
        order: OrderDetail,
        *,
        expected_version: str,
        amount: Money,
        reason_code: str,
        claim_id: str | None,
        idempotency_key: str,
        approval_token: str | None,
        args: Mapping[str, Any],
        out_model: type[BaseModel],
        call: Callable[[], Awaitable[BaseModel]],
    ) -> _Write:
        """Shared shape of issue_credit_note / issue_refund (policy claims_refunds)."""

        async def policy(current: OrderDetail | None) -> PolicyVerdict:
            o = _order_or_fail(current)
            fx = await _fx_to_usd(deps, o.currency)
            flags = (await erp.get_buyer(buyer)).account_flags
            auto_30d = await _auto_approved_30d(deps, buyer, o.currency)
            affected: Money | None = None  # None: the overpaid amount, computed in build()
            invoices: list[InvoiceView] = []
            if claim_id is not None:
                claim = next(
                    (c for c in await erp.get_claims(buyer, o.so_no) if c.claim_id == claim_id),
                    None,
                )
                if claim is None:
                    raise NotFound(f"claim {claim_id} not found on order {o.so_no}")
                prices = _unit_prices(o)
                if any(ln.sku not in prices for ln in claim.lines):
                    raise ValidationError("the claim names SKUs that are not on the order")
                affected = Money.zero(o.currency)
                for ln in claim.lines:
                    unit = prices[ln.sku]
                    affected = affected + Money(
                        amount_minor=ln.qty_affected * unit.amount_minor, currency=o.currency
                    )
                claim_type: str = claim.claim_type
                reported_at = claim.opened_at.date()
                delivered_at = await _delivered_on(deps, o)
                evidence = await deps.store.claim_evidence_count(claim_id)
            else:
                # No claim: an overpayment refund/credit. The eligible value is what the ERP
                # shows as overpaid, never the requested amount (see _overpaid).
                claim_type = "overpayment"
                invoices = await erp.get_invoices(buyer, o.so_no)
                reported_at, delivered_at, evidence = deps.clock().date(), None, 0
            return _evaluate(
                deps,
                "claims_refunds",
                lambda: ClaimsRefundsFacts(
                    order_status=o.status,
                    buyer_flags=list(flags),
                    sender_verified=True,  # the acting buyer comes from the verified sender
                    fx_to_usd=fx,
                    claim_type=claim_type,
                    delivered_at=delivered_at,
                    reported_at=reported_at,
                    evidence_photos_count=evidence,
                    requested_amount=amount,
                    # a currency mismatch in _overpaid fails closed inside _evaluate
                    affected_lines_value=(
                        affected if affected is not None else _overpaid(o, invoices)
                    ),
                    paid_amount=o.paid,
                    already_refunded_or_credited=o.refunded,
                    auto_approved_last_30d=auto_30d,
                ),
            )

        async def invariants(current: OrderDetail | None, verdict: PolicyVerdict | None) -> None:
            o = _order_or_fail(current)
            if verdict is None:  # pragma: no cover - money writes always have a verdict
                raise PolicyRejected("no policy verdict")
            eligible = verdict.computed.get("eligible_amount")
            if not isinstance(eligible, Money) or eligible.currency != amount.currency:
                raise _policy_rejected(verdict, "the eligible amount could not be determined")
            if amount.amount_minor > eligible.amount_minor:
                raise _policy_rejected(verdict, "amount exceeds the eligible amount")
            if o.refunded.amount_minor + amount.amount_minor > o.paid.amount_minor:
                raise _policy_rejected(
                    verdict, "refunded and credited total would exceed the amount paid"
                )

        async def execute(_o: OrderDetail | None, _v: PolicyVerdict | None) -> BaseModel:
            return await call()

        async def recover(_ledger: IdempotencyRecord) -> BaseModel:
            return await call()

        return base(
            tool,
            buyer,
            ticket,
            idempotency_key,
            args,
            entity_type=SALE_ORDER,
            entity_id=order.so_no,
            operation="create_credit_note" if tool == "issue_credit_note" else "create_refund",
            out_model=out_model,
            execute=execute,
            recover=recover,
            order=order,
            so_no=order.so_no,
            expected_version=expected_version,
            policy=policy,
            invariants=invariants,
            token=approval_token,
            amount=amount,
        )

    async def _money_prelude(buyer: str, so_no: str, amount: Money) -> OrderDetail:
        order = await erp.get_order(buyer, so_no)
        if amount.amount_minor <= 0:
            raise ValidationError("amount must be positive", details={"fields": ["amount"]})
        if amount.currency != order.currency:
            raise ValidationError(
                f"amount currency must be the order currency {order.currency}",
                details={"fields": ["amount"]},
            )
        return order

    def _reason(reason_code: str, claim_id: str | None) -> str:
        return reason_code if claim_id is None else f"{reason_code} (claim {claim_id})"

    async def issue_credit_note(
        so_no: Ref,
        expected_version: Version,
        amount: Money,
        reason_code: ReasonCode,
        idempotency_key: IdempotencyKey,
        ctx: Ctx,
        claim_id: Ref | None = None,
        approval_token: Token | None = None,
    ) -> CreditNoteIssuedOut:
        """Book a credit note against the order's invoice (R3; policy claims_refunds)."""
        buyer, ticket = _require_meta(ctx)
        order = await _money_prelude(buyer, so_no, amount)

        async def call() -> BaseModel:
            return _credit_out(
                await erp.create_credit_note(
                    buyer,
                    order.so_no,
                    expected_version=expected_version,
                    amount=amount,
                    reason=_reason(reason_code, claim_id),
                    idempotency_key=idempotency_key,
                )
            )

        args = {"so_no": so_no, "amount": amount, "reason_code": reason_code, "claim_id": claim_id}
        w = money_write(
            "issue_credit_note",
            buyer,
            ticket,
            order,
            expected_version=expected_version,
            amount=amount,
            reason_code=reason_code,
            claim_id=claim_id,
            idempotency_key=idempotency_key,
            approval_token=approval_token,
            args=args,
            out_model=CreditNoteIssuedOut,
            call=call,
        )
        return cast(CreditNoteIssuedOut, await _run(w))

    async def issue_refund(
        so_no: Ref,
        expected_version: Version,
        amount: Money,
        method: Literal["original_method"],
        reason_code: ReasonCode,
        idempotency_key: IdempotencyKey,
        ctx: Ctx,
        claim_id: Ref | None = None,
        approval_token: Token | None = None,
    ) -> RefundIssuedOut:
        """Refund money to the buyer by the original payment method (R3; claims_refunds)."""
        buyer, ticket = _require_meta(ctx)
        order = await _money_prelude(buyer, so_no, amount)

        async def call() -> BaseModel:
            return _refund_out(
                await erp.create_refund(
                    buyer,
                    order.so_no,
                    expected_version=expected_version,
                    amount=amount,
                    reason=_reason(reason_code, claim_id),
                    idempotency_key=idempotency_key,
                )
            )

        args = {
            "so_no": so_no,
            "amount": amount,
            "method": method,
            "reason_code": reason_code,
            "claim_id": claim_id,
        }
        w = money_write(
            "issue_refund",
            buyer,
            ticket,
            order,
            expected_version=expected_version,
            amount=amount,
            reason_code=reason_code,
            claim_id=claim_id,
            idempotency_key=idempotency_key,
            approval_token=approval_token,
            args=args,
            out_model=RefundIssuedOut,
            call=call,
        )
        return cast(RefundIssuedOut, await _run(w))

    tools: list[Callable[..., Any]] = [
        send_document,
        create_claim,
        request_order_change,
        cancel_order,
        create_rma,
        update_contact,
        issue_credit_note,
        issue_refund,
    ]
    return [
        Tool.from_function(fn, context_kwarg="ctx", annotations=_annotations(TIERS[fn.__name__]))
        for fn in tools
    ]


__all__ = [
    "CONTACT_VERSION_FIELDS",
    "PENDING_TIMEOUT",
    "TICKET_META_KEY",
    "TIERS",
    "contact_version",
    "payload_hash",
    "ticket_from_meta",
    "write_tools",
]
