"""Node `revalidate` (m5b-plan §5, §4.6; M5.4c): re-read the ERP before anything executes.

Mandate (2026-12-19): "Revalidate on fresh ERP facts". A recorded effect, seq = round * 10 +
mode (0 = `check`, after an approval; 1 = `rebuild`, after an execution outcome that needs a
new round); the round increment lives here and only here (§4.6). No model is called: the SOP's
buyer facts are reused, only ERP facts are re-read.

0. Check (f) first (B3): the ticket must still be agent-actionable (`common.tickets.actionable`).
   Not actionable → `human_review` `agent_not_actionable`, no ERP read. Closure only in check
   mode (B-R2-1): `voided` `ticket_not_actionable` with `approval.voided`; in rebuild mode only
   the event `agent.not_actionable`.
1. Re-read through `McpToolCaller` with code-built arguments (never model-proposed), for each
   order of the round's actions: `get_order(ref=so_no)`, `get_buyer_profile()`,
   `get_fx_rate(from=order currency, to=USD)` (no date, decision 24) and, for the claims policy,
   `get_shipment_tracking(so_no)` then `get_claims(so_no)`, and `get_invoice(so_no)` for a REF-01
   overpayment (M5.4e D-OVERPAY), `list_documents(so_no)` for an SOP with a `send_document`
   action (M6.1c fix: its rebuild needs the issued documents), then
   `get_auto_approved_total(currency=order currency)` (M6.1c; its failure keeps the fail-closed
   total and is not an ERP failure); the lease is renewed before each call.
   A read that fails → in check mode closure `voided` `erp_unavailable` (+ `approval.voided`),
   then `human_review` `erp_unavailable` (S3).
2. The policy facts are rebuilt with `sop_decide`'s pure functions (`agent.sop.facts`) and
   evaluated; the actions are rebuilt with `sop_propose`'s builder with the next round's keys,
   leaving out every (action_type, entity) that already executed `ok` in this run.
3. Check mode, per approved action: (a) fresh version == `approval_version`; (c) the policy on
   the fresh facts with `requested_amount :=` the approved amount gives `auto_approve` or
   `needs_approval` (`reject` → `policy_rejects`, else `verdict_changed`); (b) the rebuilt action
   has the same type, entity and payload but the amount (`verdict_changed`); (d) the approvers it
   needs now ⊆ the request's `approvers_required` (`approvers_changed`); (e) the approved amount
   ≤ the fresh eligible amount (`amount_above_eligible`). All hold → `execute_actions`, event
   `approval.revalidated` outcome `unchanged`. Otherwise closure `voided` with the first failing
   reason in that order, events `approval.revalidated` (outcome `voided`) and `approval.voided`.
4. After a void (and in rebuild mode): a fresh `escalate` → `escalate`; a fresh `reject` /
   `needs_info` (or facts that cannot be built) → `human_review` `action_blocked`, no new round;
   otherwise the rebuilt actions go to `risk_gate` with round + 1, unless that would be round 3:
   then `approval.rounds_exceeded` and `human_review` `approval_rounds_exceeded`.

Events carry ids, versions, decisions and rule ids only (constitution V: the policy version is on
the event row too).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC
from typing import Any, cast
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.approvals import VOIDED, close, load_request
from agent.deps import RunContext, keep_lease, record_effect, run_context
from agent.sop.auto_total import read_auto_approved_total
from agent.sop.call_tool import TOOL_TIMEOUT_S, _read_result  # pyright: ignore[reportPrivateUsage]
from agent.sop.evidence import count_damage_photos
from agent.sop.facts import (
    BUYER_PROFILE,
    CLAIMS,
    CLAIMS_POLICY,
    FX_RATE,
    INVOICES,
    ORDER,
    SHIPMENT,
    USD,
    is_overpayment,
    policy_facts,
)
from agent.sop.steps import proposal_fits, proposed_actions, record_repeats, without_repeats
from agent.state import TicketState
from agent.tools.mcp_caller import (
    READ_ONLY_TOOLS,
    McpToolCaller,
    ProposedToolCall,
    run_identity_from_state,
)
from common.logging import get_logger
from common.money import Money
from common.tickets.actionable import agent_actionable
from common.tickets.events import append_event
from common.tickets.models import Ticket
from policy import PolicyVerdict, default_registry
from policy.facts import FACTS_BY_POLICY
from policy.gate import GateAction, approvers_for
from policy.sops.registry import BUYER_FACTS, NO_POLICY, default_sop_registry

NAME = "revalidate"
CHECK, REBUILD = "check", "rebuild"
MAX_ROUNDS = 3  # rounds 0, 1, 2 per message run (§4.6)
EVENT_REVALIDATED = "approval.revalidated"
EVENT_VOIDED = "approval.voided"
EVENT_ROUNDS_EXCEEDED = "approval.rounds_exceeded"
EVENT_NOT_ACTIONABLE = "agent.not_actionable"
ACTOR = "system"
REASON_ORDER = (
    "version_changed",
    "policy_rejects",
    "verdict_changed",
    "approvers_changed",
    "amount_above_eligible",
)
TICKET_NOT_ACTIONABLE = "ticket_not_actionable"
ERP_UNAVAILABLE = "erp_unavailable"
AGENT_NOT_ACTIONABLE = "agent_not_actionable"
ACTION_BLOCKED = "action_blocked"
ESCALATION_REQUIRED = "escalation_required"
ROUNDS_EXCEEDED = "approval_rounds_exceeded"
REPLY_REQUIRED = "reply_required"
APPROVABLE = frozenset({"auto_approve", "needs_approval"})
SEND_DOCUMENT = "send_document"
DOCUMENTS = "documents"  # the fact of `list_documents` (policy.sops.registry.TOOL_FACTS)

_log = get_logger(__name__)


class ErpUnavailable(Exception):
    """A re-read did not give a typed result (ids only)."""


def seq_of(state: Mapping[str, Any]) -> int:
    """round * 10 + mode (0 check, 1 rebuild), from the checkpointed state (§4.6)."""
    mode = 1 if state.get("revalidate_mode") == REBUILD else 0
    return int(state.get("approval_round") or 0) * 10 + mode


def _mapping(value: object) -> Mapping[str, Any]:
    return cast(Mapping[str, Any], value) if isinstance(value, Mapping) else {}


def _amount(action: Mapping[str, Any]) -> Mapping[str, Any] | None:
    amount = _mapping(action.get("payload")).get("amount")
    return cast(Mapping[str, Any], amount) if isinstance(amount, Mapping) else None


def _eligible(verdict: PolicyVerdict | None) -> Mapping[str, Any] | None:
    if verdict is None:
        return None
    value = _mapping(verdict.model_dump(mode="json").get("computed")).get("eligible_amount")
    return cast(Mapping[str, Any], value) if isinstance(value, Mapping) else None


@dataclass
class Fresh:
    """What the re-read of one SOP's order gives."""

    ordinal: int
    sop_id: str
    policy_id: str
    tool_facts: dict[str, Any]
    buyer_facts: dict[str, Any]
    typed: dict[str, Any] | None = None  # the policy's typed facts (None: cannot be built)
    # M6.1c: the buyer's auto-approved 30-day total read by code (None: the fail-closed total)
    auto_total: Money | None = None
    verdict: PolicyVerdict | None = None  # the fresh proposal-level verdict
    actions: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

    @property
    def version(self) -> str | None:
        version = _mapping(self.tool_facts.get(ORDER)).get("version")
        return version if isinstance(version, str) else None


async def _read(
    ctx: RunContext, caller: McpToolCaller, name: str, arguments: dict[str, Any]
) -> Any:
    await keep_lease(ctx)  # LeaseLost propagates
    try:
        result = await asyncio.wait_for(
            caller.call(ProposedToolCall(name=name, arguments=arguments)), timeout=TOOL_TIMEOUT_S
        )
    except Exception as err:  # transport, timeout, refusal: never a BaseException (a death)
        _log.warning("revalidate_read_failed", tool=name, error=type(err).__name__)
        raise ErpUnavailable(name) from None
    outcome = _read_result(result)
    if outcome.outcome != "ok":
        _log.warning("revalidate_read_failed", tool=name, error=outcome.error_type)
        raise ErpUnavailable(name)
    return outcome.content


async def _not_configured(name: str, arguments: dict[str, Any], *, meta: Any) -> Any:
    raise ErpUnavailable(name)


async def _reread(
    ctx: RunContext, state: TicketState, actions: Sequence[Mapping[str, Any]]
) -> list[Fresh]:
    """The fresh ERP facts of every SOP whose actions are in the round (§5 step 1)."""
    caller = McpToolCaller(
        ctx.deps.mcp_call_tool or _not_configured,
        identity=run_identity_from_state(state),
        tool_schemas=ctx.deps.mcp_tool_schemas or {},
        allowed=READ_ONLY_TOOLS,
    )
    results = state.get("sop_results") or []
    out: list[Fresh] = []
    seen: set[int] = set()
    for action in actions:
        ordinal = int(action.get("sop_ordinal", 0))
        if ordinal in seen or not 0 <= ordinal < len(results):
            continue
        seen.add(ordinal)
        sop = results[ordinal]
        spec = default_sop_registry().get(str(sop["sop_id"]))
        so_no = str(action.get("so_no"))
        facts = _mapping(sop.get("facts"))
        tool: dict[str, Any] = {ORDER: await _read(ctx, caller, "get_order", {"ref": so_no})}
        tool[BUYER_PROFILE] = await _read(ctx, caller, "get_buyer_profile", {})
        currency = _mapping(_mapping(tool[ORDER]).get("totals")).get("currency")
        if not isinstance(currency, str):
            currency = _mapping(_mapping(tool[ORDER]).get("paid")).get("currency")
        if isinstance(currency, str) and currency:
            tool[FX_RATE] = await _read(ctx, caller, "get_fx_rate", {"from": currency, "to": USD})
        if SEND_DOCUMENT in spec.actions:
            # M6.1c fix (found by the M6.1b all-rounds replay): `send_document` is rebuilt from
            # the issued documents, so they are re-read too; a failure is `erp_unavailable`
            tool[DOCUMENTS] = await _read(ctx, caller, "list_documents", {"so_no": so_no})
        auto_total: Money | None = None
        if spec.policy_id == CLAIMS_POLICY:
            tool[SHIPMENT] = await _read(ctx, caller, "get_shipment_tracking", {"so_no": so_no})
            tool[CLAIMS] = await _read(ctx, caller, "get_claims", {"so_no": so_no})
            if is_overpayment(spec.sop_id, facts):
                tool[INVOICES] = await _read(ctx, caller, "get_invoice", {"so_no": so_no})
            if isinstance(currency, str) and currency:
                # M6.1c: never raises; a failure keeps the fail-closed total
                await keep_lease(ctx)
                auto_total = await read_auto_approved_total(ctx.deps, state, currency)
        out.append(
            Fresh(
                ordinal=ordinal,
                sop_id=spec.sop_id,
                policy_id=spec.policy_id,
                tool_facts=tool,
                buyer_facts={k: v for k, v in facts.items() if k in BUYER_FACTS},
                auto_total=auto_total,
            )
        )
    return out


def _evaluate(policy_id: str, typed: Mapping[str, Any]) -> PolicyVerdict:
    model = FACTS_BY_POLICY[policy_id]
    return default_registry().evaluate(policy_id, model.model_validate(dict(typed)))


async def _decide(
    ctx: RunContext,
    state: TicketState,
    fresh: list[Fresh],
    *,
    next_round: int,
    executed: set[tuple[str, str | None]],
) -> None:
    """Fill each `Fresh` with its typed facts, its fresh verdict and its rebuilt actions."""
    identity = run_identity_from_state(state)
    async with ctx.session() as session:
        photos = await count_damage_photos(
            session, ticket_id=state["ticket_id"], buyer_id=identity.acting_buyer_id
        )
        await session.rollback()
    today = ctx.deps.clock().astimezone(UTC).date()
    for f in fresh:
        if f.policy_id != NO_POLICY:
            claims: dict[str, Any] = {}
            if f.policy_id == CLAIMS_POLICY:
                claims = {
                    "evidence_photos_count": photos,
                    "reported_on": today,
                    "auto_approved_total": f.auto_total,
                }
            f.typed = policy_facts(
                f.sop_id,
                f.tool_facts,
                f.buyer_facts,
                sender_verified=identity.sender_verified,
                **claims,
            )
            f.verdict = None if f.typed is None else _evaluate(f.policy_id, f.typed)
        sop_state: dict[str, Any] = {
            "ticket_id": state["ticket_id"],
            "message_id": state["message_id"],
            "sender": state.get("sender"),
            "ordinal": f.ordinal,
            "sop_id": f.sop_id,
            "facts": {**f.buyer_facts, **f.tool_facts},
            "verdict": None if f.verdict is None else f.verdict.model_dump(mode="json"),
        }
        for action_type in default_sop_registry().get(f.sop_id).actions:
            # M6.3: one proposal per named document of a `send_document`
            for action in proposed_actions(action_type, sop_state, round=next_round):  # type: ignore[arg-type]
                if (action_type, action.get("so_no")) in executed:
                    continue
                if proposal_fits(action, ctx.deps.mcp_tool_schemas):
                    f.actions.append(action)


def _typed_json(f: Fresh) -> dict[str, Any] | None:
    if f.typed is None:
        return None
    return FACTS_BY_POLICY[f.policy_id].model_validate(f.typed).model_dump(mode="json")


def _check_one(
    action: Mapping[str, Any],
    original: Mapping[str, Any],
    f: Fresh | None,
    *,
    stored_verdict: object,
    approvers_required: set[str],
    flags: frozenset[str],
) -> tuple[list[str], PolicyVerdict | None]:
    """The failing reasons of one approved action (§5 step 3) and its check verdict."""
    if f is None:
        return ["verdict_changed"], None
    reasons: list[str] = []
    # (a) only for an action approved at a version: `create_claim` names none (its staleness is
    # a claim of its type that now exists, found by (b): the rebuilt actions no longer hold it)
    approved_at = action.get("approval_version")
    if approved_at is not None and f.version != approved_at:
        reasons.append("version_changed")
    check: PolicyVerdict | None = None
    if stored_verdict is not None:
        if f.typed is None:
            reasons.append("verdict_changed")
        else:
            typed = dict(f.typed)
            amount = _amount(action)
            if amount is not None and "requested_amount" in typed:
                typed["requested_amount"] = dict(amount)
            check = _evaluate(f.policy_id, typed)
            if check.decision == "reject":
                reasons.append("policy_rejects")
            elif check.decision not in APPROVABLE:
                reasons.append("verdict_changed")
    rebuilt = next(
        (
            a
            for a in f.actions
            if a.get("action_type") == action.get("action_type")
            and a.get("so_no") == action.get("so_no")
        ),
        None,
    )
    if rebuilt is None:
        reasons.append("verdict_changed")
    else:
        mine = {k: v for k, v in _mapping(action.get("payload")).items() if k != "amount"}
        theirs = {k: v for k, v in _mapping(rebuilt.get("payload")).items() if k != "amount"}
        if mine != theirs:
            reasons.append("verdict_changed")
    gate_action = GateAction.model_validate(
        {"action_type": original.get("action_type"), "tier": original.get("tier")}
    )
    needed = approvers_for(gate_action, verdict=check, flags=flags)
    if not needed <= approvers_required:
        reasons.append("approvers_changed")
    eligible, amount = _eligible(f.verdict), _amount(action)
    if eligible is not None and amount is not None:
        same_currency = eligible.get("currency") == amount.get("currency")
        if not same_currency or int(amount["amount_minor"]) > int(eligible["amount_minor"]):
            reasons.append("amount_above_eligible")
    return reasons, check


def _first(reasons: Sequence[str]) -> str | None:
    found = [r for r in REASON_ORDER if r in reasons]
    return found[0] if found else None


def _policy_fields(verdict: PolicyVerdict | None) -> dict[str, Any]:
    return {
        "policy_id": None if verdict is None else verdict.policy_id,
        "policy_version": None if verdict is None else verdict.policy_version,
        "rule_ids": [] if verdict is None else list(verdict.rule_ids),
    }


def _fresh_decision(fresh: Sequence[Fresh]) -> str:
    """The most severe fresh decision: `escalate` > `blocked` (reject, needs_info, or facts that
    cannot be built) > `approvable` (a policy-less SOP is approvable: a supervisor decides)."""
    decisions: set[str] = set()
    for f in fresh:
        if f.verdict is not None:
            decisions.add(str(f.verdict.decision))
        elif f.policy_id != NO_POLICY:
            decisions.add("blocked")
    if "escalate" in decisions:
        return "escalate"
    if decisions - APPROVABLE:
        return "blocked"
    return "approvable"


def _versions(fresh: Sequence[Fresh], actions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Entity → fresh version, for the events."""
    by_ordinal = {f.ordinal: f for f in fresh}
    out: dict[str, Any] = {}
    for action in actions:
        f = by_ordinal.get(int(action.get("sop_ordinal", 0)))
        if f is not None:
            out[str(action.get("so_no"))] = f.version
    return out


async def revalidate(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    seq = seq_of(state)
    mode = REBUILD if state.get("revalidate_mode") == REBUILD else CHECK
    round_ = int(state.get("approval_round") or 0)
    ticket_id = UUID(state["ticket_id"])
    raw_id = state.get("approval_id")
    approval_id = UUID(raw_id) if mode == CHECK and isinstance(raw_id, str) else None

    async with ctx.session() as session:
        ticket = await session.get(Ticket, ticket_id)
        actionable = ticket is not None and agent_actionable(
            ticket.status, ticket.assignee_id, ticket.flags
        )
        ticket_flags = frozenset(ticket.flags) if ticket is not None else frozenset[str]()
        req = None if approval_id is None else await load_request(session, approval_id)
        approved = (
            []
            if req is None
            else list(req.approved_actions if req.approved_actions is not None else req.actions)
        )
        originals = [] if req is None else list(req.actions)
        stored_verdicts = [] if req is None else list(req.verdicts or [])
        required = set[str]() if req is None else set(req.approvers_required)
        await session.rollback()
    if mode == CHECK and req is None:
        raise RuntimeError("revalidate in check mode needs the run's approval request")
    actions: Sequence[Mapping[str, Any]] = (
        approved if mode == CHECK else list(state.get("proposed_actions") or [])
    )

    def base_update(reason: str | None) -> dict[str, Any]:
        update: dict[str, Any] = {"path": [NAME], "revalidate_mode": None}
        if reason is not None:
            update["review_reason"] = reason
        return update

    async def void(session: AsyncSession, reason: str, payload: Mapping[str, Any]) -> None:
        """Check mode only: the closure and `approval.voided` (B-R2-1)."""
        if approval_id is None:
            return
        await close(session, approval_id, VOIDED, reason)
        await append_event(
            session,
            ticket_id=ticket_id,
            type=EVENT_VOIDED,
            actor=ACTOR,
            payload={"approval_id": str(approval_id), "reason": reason, **payload},
            policy_version=payload.get("policy_version"),
        )

    async def revalidated(session: AsyncSession, outcome: str, extra: Mapping[str, Any]) -> None:
        if approval_id is None:
            return
        await append_event(
            session,
            ticket_id=ticket_id,
            type=EVENT_REVALIDATED,
            actor=ACTOR,
            payload={"approval_id": str(approval_id), "round": round_, "outcome": outcome, **extra},
            policy_version=extra.get("policy_version"),
        )

    # 0. check (f) first: no ERP read for a ticket the agent may no longer act on
    if not actionable:

        async def not_actionable(session: AsyncSession) -> dict[str, Any]:
            empty = {"decision": None, "version": None, **_policy_fields(None)}
            if approval_id is not None:
                await revalidated(session, "voided", {"reason": TICKET_NOT_ACTIONABLE, **empty})
                await void(session, TICKET_NOT_ACTIONABLE, empty)
            else:
                await append_event(
                    session,
                    ticket_id=ticket_id,
                    type=EVENT_NOT_ACTIONABLE,
                    actor=ACTOR,
                    payload={"message_id": state["message_id"], "round": round_, "mode": mode},
                )
            return base_update(AGENT_NOT_ACTIONABLE)

        return await record_effect(ctx, NAME, not_actionable, seq=seq)

    # 1. the fresh ERP facts (reads only; repeated after a crash, C8)
    executed = {
        (str(e.get("action_type")), e.get("entity_id"))
        for e in state.get("executed_actions") or []
        if e.get("outcome") == "ok"
    }
    try:
        fresh = await _reread(ctx, state, actions)
    except ErpUnavailable:

        async def unavailable(session: AsyncSession) -> dict[str, Any]:
            empty = {"decision": None, "version": None, **_policy_fields(None)}
            await revalidated(session, "voided", {"reason": ERP_UNAVAILABLE, **empty})
            await void(session, ERP_UNAVAILABLE, empty)
            return base_update(ERP_UNAVAILABLE)

        return await record_effect(ctx, NAME, unavailable, seq=seq)
    await _decide(ctx, state, fresh, next_round=round_ + 1, executed=executed)
    by_ordinal = {f.ordinal: f for f in fresh}

    # 3. check mode: unchanged → execute
    reason: str | None = None
    check_verdicts: list[PolicyVerdict | None] = []
    if mode == CHECK:
        failing: list[str] = []
        for index, action in enumerate(actions):
            original = originals[index] if index < len(originals) else action
            stored = stored_verdicts[index] if index < len(stored_verdicts) else None
            reasons, check = _check_one(
                action,
                original,
                by_ordinal.get(int(action.get("sop_ordinal", 0))),
                stored_verdict=stored,
                approvers_required=required,
                flags=ticket_flags,
            )
            failing += reasons
            check_verdicts.append(check)
        reason = _first(failing)
    first_verdict = next((v for v in check_verdicts if v is not None), None)
    fresh_verdict = next((f.verdict for f in fresh if f.verdict is not None), None)
    versions = _versions(fresh, actions)

    if mode == CHECK and reason is None:

        async def unchanged(session: AsyncSession) -> dict[str, Any]:
            await revalidated(
                session, "unchanged", {"versions": versions, **_policy_fields(first_verdict)}
            )
            return base_update(None)

        return await record_effect(ctx, NAME, unchanged, seq=seq)

    # 4. voided (check mode) or rebuild: what the fresh facts allow
    decision = _fresh_decision(fresh) if fresh else "blocked"
    rebuilt = [a for f in fresh for a in f.actions]
    proposals = without_repeats(rebuilt)
    next_round = round_ + 1

    async def changed(session: AsyncSession) -> dict[str, Any]:
        if mode == CHECK and reason is not None:
            first: Mapping[str, Any] = actions[0] if actions else {}
            fresh_of_first = by_ordinal.get(int(first.get("sop_ordinal", 0)))
            details = {
                "decision": None if fresh_verdict is None else fresh_verdict.decision,
                "version": None if fresh_of_first is None else fresh_of_first.version,
                **_policy_fields(fresh_verdict),
            }
            await revalidated(
                session, "voided", {"reason": reason, "versions": versions, **details}
            )
            await void(session, reason, details)
        if decision == "escalate":
            return base_update(ESCALATION_REQUIRED)
        if decision == "blocked":
            return base_update(ACTION_BLOCKED)
        if not proposals:
            return base_update(REPLY_REQUIRED if executed else ACTION_BLOCKED)
        if next_round >= MAX_ROUNDS:
            await append_event(
                session,
                ticket_id=ticket_id,
                type=EVENT_ROUNDS_EXCEEDED,
                actor=ACTOR,
                payload={"message_id": state["message_id"], "round": round_, "mode": mode},
            )
            return base_update(ROUNDS_EXCEEDED)
        results = [dict(r) for r in state.get("sop_results") or []]
        for f in fresh:
            results[f.ordinal] = {
                **results[f.ordinal],
                "facts": {**_mapping(results[f.ordinal].get("facts")), **f.tool_facts},
                "verdict": None if f.verdict is None else f.verdict.model_dump(mode="json"),
                "policy_facts": _typed_json(f),
            }
        await record_repeats(session, state, rebuilt, proposals)
        update = base_update(None)
        update.update(
            approval_round=next_round,
            proposed_actions=proposals,
            sop_results=results,
            gate_decisions=[],
            approval_id=None,
        )
        return update

    return await record_effect(ctx, NAME, changed, seq=seq)


__all__ = [
    "CHECK",
    "EVENT_NOT_ACTIONABLE",
    "EVENT_REVALIDATED",
    "EVENT_ROUNDS_EXCEEDED",
    "EVENT_VOIDED",
    "MAX_ROUNDS",
    "NAME",
    "REASON_ORDER",
    "REBUILD",
    "revalidate",
    "seq_of",
]
