"""Node `execute_actions` (m5b-plan §4.4; M5.4c): exactly once per approved action.

Mandate (2026-12-19): "exactly-once execution after resume ... no token in checkpoints or logs".
One action per superstep, in order; the node loops on itself. Recorded effect per action: seq =
round * 100 + action_index. For action i:
1. `durable`: a recorded effect → returned, nothing is called (C5).
2. Defence in depth before any call: the approved action has the same type, entity,
   `idempotency_key` and `expected_version` as the requested one and an amount ≤ the original,
   and the ticket is still agent-actionable; else outcome `refused_locally` (closure `voided`
   `execution_refused` / `ticket_not_actionable` when the action belongs to a request).
3. R2/R3: the token is read in a short read from `approval_tokens_ready` and kept in a local
   variable only. Missing (expired, purged) → the call goes without one (commerce-mcp answers a
   completed or landed key from its idempotency row before its token step).
4. The call goes through `McpToolCaller.write` (the only `_meta` builder). commerce-mcp's typed
   transient answers (type `Conflict` with `details.code` `busy` / `in_progress`, and type
   `Unavailable`) are both retried in the node with the same key and token after 2, 4, 8, 16,
   16 s (`GraphDeps.sleep`, the lease renewed before each wait). Any exception of the call
   (transport, timeout, protocol) is replaced by
   `WriteCallFailed(action_type, idempotency_key, error_type)` raised OUTSIDE the handler: no
   token, no payload, no library message, no `__cause__` / `__context__` (LangGraph stores a
   failed task's `repr(exc)` in `checkpoint_writes`, research fact R-3). The job fails and is
   retried; the same key answers from commerce-mcp's idempotency row.
   The answer is recorded at once in its own fenced effect (`execute_actions.sent`, same seq)
   before the outcome's transaction, so a failure of that transaction (C6) never sends the write
   a second time.
5. The outcome, classified on commerce-mcp's typed `details.code` (never on the message text),
   in one fenced transaction with the effect: event `action.executed` {approval_id, round,
   action_index, action_type, entity_id, idempotency_key, jti, outcome, error_type, code,
   result_ids}; closure and next step:
   ok → `consumed` (`all_actions_executed`) after the last action, `human_review`
   `reply_required` — or, when an action of the round carries `follow_up` (M5.4e D-CLAIM-1: the
   claim was created, its money action follows), `revalidate` in rebuild mode (round + 1);
   `Conflict`/`version_conflict` → `voided` `execution_conflict`, `revalidate`
   rebuild; `Unauthorized`/`token_expired` | `token_required` → `expired` (`token_expired`),
   rebuild; `Unauthorized`/`token_already_used` → `voided` `token_spent`, rebuild; still transient
   after the retries → `voided` `execution_unconfirmed`, ticket flag `write_unconfirmed`,
   `human_review` `execution_unconfirmed`; anything else (an unknown or missing code included) →
   `voided` `execution_refused`, `human_review` `execution_refused` (fail closed, never a new
   round). M6.1c: an action sent without a request (the gate's `auto` outcome, covered by the
   worker's AGENT_AUTO_EXECUTE_ACTIONS) whose answer is a token refusal goes to `human_review`
   `execution_refused` with no new round: one attempt, no loop.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.approvals import CONSUMED, EXPIRED, VOIDED, close, load_request, read_token
from agent.deps import RunContext, keep_lease, record_effect, run_context
from agent.runs.effects import stored_effect
from agent.runs.lease import TOOL_CALL_TIMEOUT_S, LeaseLost
from agent.sop.steps import FOLLOW_UP, call_arguments
from agent.state import TicketState
from agent.tools.mcp_caller import McpToolCaller, run_identity_from_state
from common.logging import get_logger
from common.tickets.actionable import agent_actionable
from common.tickets.events import append_event
from common.tickets.models import Ticket

NAME = "execute_actions"
SENT = "execute_actions.sent"  # the recorded answer of one write call (same seq)
EVENT_EXECUTED = "action.executed"
ACTOR = "system"
REBUILD = "rebuild"
RETRY_WAITS: tuple[float, ...] = (2.0, 4.0, 8.0, 16.0, 16.0)
WRITE_TIMEOUT_S: float = TOOL_CALL_TIMEOUT_S
TRANSIENT_CODES = frozenset({"busy", "in_progress"})
WRITE_UNCONFIRMED = "write_unconfirmed"  # ticket flag
OK, CONFLICT, EXPIRED_OUTCOME, TOKEN_SPENT = "ok", "conflict", "expired", "token_spent"
REFUSED, UNCONFIRMED, REFUSED_LOCALLY = "refused", "unconfirmed", "refused_locally"
# The outcomes of a token refusal (`token_expired` / `token_required`, `token_already_used`).
TOKEN_OUTCOMES = frozenset({EXPIRED_OUTCOME, TOKEN_SPENT})
# outcome → (closure status, closure reason, review reason or None, rebuild)
_NEXT: dict[str, tuple[str, str, str | None, bool]] = {
    CONFLICT: (VOIDED, "execution_conflict", None, True),
    EXPIRED_OUTCOME: (EXPIRED, "token_expired", None, True),
    TOKEN_SPENT: (VOIDED, "token_spent", None, True),
    REFUSED: (VOIDED, "execution_refused", "execution_refused", False),
    UNCONFIRMED: (VOIDED, "execution_unconfirmed", "execution_unconfirmed", False),
}

_log = get_logger(__name__)


class WriteCallFailed(Exception):
    """A write call that ended in an exception, reduced to ids and the exception's class name:
    never a token, a payload or a library message (they could quote the request)."""

    def __init__(self, action_type: str, idempotency_key: str, error_type: str) -> None:
        super().__init__(action_type, idempotency_key, error_type)
        self.action_type = action_type
        self.idempotency_key = idempotency_key
        self.error_type = error_type


@dataclass(frozen=True)
class Sent:
    outcome: str
    error_type: str | None
    code: str | None
    result_ids: dict[str, Any]
    jti: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "error_type": self.error_type,
            "code": self.code,
            "result_ids": self.result_ids,
            "jti": self.jti,
        }


def index_of(state: Mapping[str, Any]) -> int:
    """The next action of the current round (= actions of the round already recorded)."""
    round_ = int(state.get("approval_round") or 0)
    done = cast(list[Mapping[str, Any]], state.get("executed_actions") or [])
    return sum(1 for e in done if int(e.get("round", -1)) == round_)


def seq_of(state: Mapping[str, Any]) -> int:
    return int(state.get("approval_round") or 0) * 100 + index_of(state)


def _mapping(value: object) -> Mapping[str, Any]:
    return cast(Mapping[str, Any], value) if isinstance(value, Mapping) else {}


def jti_of(token: str | None) -> str | None:
    """The `jti` claim of a JWS (not a secret: an id), read without verification."""
    if not token or token.count(".") != 2:
        return None
    try:
        part = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (ValueError, TypeError):
        return None
    jti = _mapping(claims).get("jti")
    return jti if isinstance(jti, str) else None


def result_ids(structured: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in structured.items() if k.endswith("_id") and isinstance(v, (str, int))}


def classify(result: object) -> tuple[str, str | None, str | None, dict[str, Any]]:
    """(outcome, error type, details.code, result ids) of one answer; `transient` for an answer
    to retry. Classified on the typed code only (S4)."""
    structured = _mapping(getattr(result, "structured_content", None))
    if getattr(result, "is_error", False) is not True:
        return OK, None, None, result_ids(structured)
    error = _mapping(structured.get("error"))
    raw_type, details = error.get("type"), _mapping(error.get("details"))
    error_type = raw_type if isinstance(raw_type, str) else None
    raw_code = details.get("code")
    code = raw_code if isinstance(raw_code, str) else None
    if error_type == "Unavailable" or (error_type == "Conflict" and code in TRANSIENT_CODES):
        return "transient", error_type, code, {}
    if error_type == "Conflict" and code == "version_conflict":
        return CONFLICT, error_type, code, {}
    if error_type == "Unauthorized" and code in {"token_expired", "token_required"}:
        return EXPIRED_OUTCOME, error_type, code, {}
    if error_type == "Unauthorized" and code == "token_already_used":
        return TOKEN_SPENT, error_type, code, {}
    return REFUSED, error_type, code, {}


def local_refusal(action: Mapping[str, Any], original: Mapping[str, Any]) -> str | None:
    """Step 2: the approved action must be the requested one, its amount not above it."""
    for key in ("action_type", "so_no", "idempotency_key", "expected_version"):
        if action.get(key) != original.get(key):
            return "execution_refused"
    mine = _mapping(_mapping(action.get("payload")).get("amount"))
    theirs = _mapping(_mapping(original.get("payload")).get("amount"))
    if mine or theirs:
        if mine.get("currency") != theirs.get("currency"):
            return "execution_refused"
        if int(mine.get("amount_minor", 0)) > int(theirs.get("amount_minor", 0)):
            return "execution_refused"
    return None


async def _not_configured(name: str, arguments: dict[str, Any], *, meta: Any) -> Any:
    raise ConnectionError("commerce-mcp is not configured for this worker")


async def send(
    ctx: RunContext,
    state: TicketState,
    action: Mapping[str, Any],
    *,
    approval_id: UUID | None,
    index: int,
) -> Sent:
    """Steps 3 and 4: read the token, call, retry the transient answers. Token-free on every
    path out (see the module doc)."""
    name = str(action["action_type"])
    key = str(action.get("idempotency_key"))
    failed: str | None = None
    token: str | None = None
    arguments: dict[str, Any] = {}
    sent: Sent | None = None
    try:
        if approval_id is not None:
            token = await read_token(ctx.deps.session_factory, approval_id, index)
        arguments = call_arguments(action)
        if token is not None:
            arguments["approval_token"] = token
        jti = jti_of(token)
        caller = McpToolCaller(
            ctx.deps.mcp_call_tool or _not_configured,
            identity=run_identity_from_state(state),
            tool_schemas=ctx.deps.mcp_tool_schemas or {},
            allowed=frozenset({name}),
        )
        attempt = 0
        while True:
            await keep_lease(ctx)
            result = await asyncio.wait_for(caller.write(name, arguments), WRITE_TIMEOUT_S)
            outcome, error_type, code, ids = classify(result)
            if outcome == "transient" and attempt < len(RETRY_WAITS):
                await keep_lease(ctx)
                await ctx.deps.sleep(RETRY_WAITS[attempt])
                attempt += 1
                continue
            if outcome == "transient":
                outcome = UNCONFIRMED
            sent = Sent(outcome, error_type, code, ids, jti)
            break
    except (LeaseLost, asyncio.CancelledError):
        raise
    except Exception as err:
        failed = type(err).__name__
    finally:
        token = None
        arguments.clear()
    if failed is not None or sent is None:
        _log.warning("write_call_failed", tool=name, ticket_id=state["ticket_id"], error=failed)
        raise WriteCallFailed(name, key, failed or "NoAnswer")
    return sent


async def execute_actions(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    round_ = int(state.get("approval_round") or 0)
    index = index_of(state)
    seq = round_ * 100 + index
    ticket_id = UUID(state["ticket_id"])
    raw_id = state.get("approval_id")
    approval_id = UUID(raw_id) if isinstance(raw_id, str) and raw_id else None

    async with ctx.session() as session:
        ticket = await session.get(Ticket, ticket_id)
        actionable = ticket is not None and agent_actionable(
            ticket.status, ticket.assignee_id, ticket.flags
        )
        req = None if approval_id is None else await load_request(session, approval_id)
        actions: Sequence[Mapping[str, Any]]
        originals: Sequence[Mapping[str, Any]]
        if req is not None:
            approved = req.approved_actions
            actions = list(approved if approved is not None else req.actions)
            originals = list(req.actions)
        else:
            actions = originals = list(state.get("proposed_actions") or [])
        await session.rollback()
    action = actions[index]
    original = originals[index] if index < len(originals) else action
    last = index == len(actions) - 1
    follow_up = any(a.get(FOLLOW_UP) for a in originals)

    stored = await stored_effect(ctx.deps.session_factory, ctx.lease, node=SENT, seq=seq)
    reason: str | None = None
    if stored is not None:
        sent = Sent(**stored)
    else:
        refusal = local_refusal(action, original)
        if refusal is None and not actionable:
            refusal = "ticket_not_actionable"
        if refusal is not None:
            sent, reason = Sent(REFUSED_LOCALLY, None, None, {}, None), refusal
        else:
            sent = await send(ctx, state, action, approval_id=approval_id, index=index)
            done = sent.as_dict()

            async def remember(session: AsyncSession) -> dict[str, Any]:
                return done

            await record_effect(ctx, SENT, remember, seq=seq)

    entity = action.get("so_no")
    entry = {
        "round": round_,
        "action_index": index,
        "action_type": action.get("action_type"),
        "entity_id": entity,
        "idempotency_key": action.get("idempotency_key"),
        "outcome": sent.outcome,
        "result_ids": sent.result_ids,
    }
    payload: dict[str, Any] = {
        "approval_id": None if approval_id is None else str(approval_id),
        **entry,
        "jti": sent.jti,
        "error_type": sent.error_type,
        "code": sent.code,
    }
    if reason is not None:
        payload["reason"] = reason
    # M6.1: the amount of a money action, for the drafter's `[executed:...]` block (state only;
    # the event keeps its M5b payload)
    action_payload: object = action.get("payload")
    amount: object = (
        cast(Mapping[str, Any], action_payload).get("amount")
        if isinstance(action_payload, Mapping)
        else None
    )
    if isinstance(amount, Mapping):
        entry["amount"] = dict(cast(Mapping[str, Any], amount))
    # M6.3: the document code of a `send_document`, for the drafter's `[executed:...]` block
    doc_type: object = (
        cast(Mapping[str, Any], action_payload).get("doc_type")
        if isinstance(action_payload, Mapping)
        else None
    )
    if isinstance(doc_type, str):
        entry["doc_type"] = doc_type
    # evidence rule U10: the claim lines' quantities of a `create_claim` (state only, never in
    # the drafter's context), so a later round's reply may state them
    lines: object = (
        cast(Mapping[str, Any], action_payload).get("lines")
        if action.get("action_type") == "create_claim" and isinstance(action_payload, Mapping)
        else None
    )
    if isinstance(lines, list):
        entry["claim_lines"] = [
            {"qty_affected": q}
            for line in cast(list[object], lines)
            if isinstance(line, Mapping)
            and isinstance(q := cast(Mapping[str, Any], line).get("qty_affected"), int)
            and not isinstance(q, bool)
        ]

    async def write(session: AsyncSession) -> dict[str, Any]:
        update: dict[str, Any] = {
            "path": [NAME],
            "executed_actions": [*(state.get("executed_actions") or []), entry],
            "revalidate_mode": None,
        }
        closure: tuple[str, str] | None = None
        if sent.outcome == OK:
            if last:
                closure = (CONSUMED, "all_actions_executed")
                if follow_up:  # D-CLAIM-1: fresh facts now include the claim
                    update["revalidate_mode"] = REBUILD
                else:
                    update["review_reason"] = "reply_required"
        elif sent.outcome == REFUSED_LOCALLY:
            closure = (VOIDED, str(reason))
            not_actionable = reason == "ticket_not_actionable"
            update["review_reason"] = (
                "agent_not_actionable" if not_actionable else "execution_refused"
            )
        else:
            status, why, review, rebuild = _NEXT[sent.outcome]
            closure = (status, why)
            if approval_id is None and sent.outcome in TOKEN_OUTCOMES:
                # M6.1c: an action sent without a request (the gate's `auto`) that commerce-mcp
                # answers with a token refusal needs an approval the run does not have: one
                # attempt, then a human; never a new round (no loop)
                review, rebuild = "execution_refused", False
            if review is not None:
                update["review_reason"] = review
            if rebuild:
                update["revalidate_mode"] = REBUILD
            if sent.outcome == UNCONFIRMED:
                ticket = await session.get(Ticket, ticket_id, with_for_update=True)
                if ticket is not None and WRITE_UNCONFIRMED not in ticket.flags:
                    ticket.flags = [*ticket.flags, WRITE_UNCONFIRMED]
        await append_event(
            session, ticket_id=ticket_id, type=EVENT_EXECUTED, actor=ACTOR, payload=payload
        )
        if closure is not None and approval_id is not None:
            await close(session, approval_id, *closure)
        return update

    return await record_effect(ctx, NAME, write, seq=seq)


__all__ = [
    "EVENT_EXECUTED",
    "NAME",
    "RETRY_WAITS",
    "SENT",
    "WriteCallFailed",
    "classify",
    "execute_actions",
    "index_of",
    "jti_of",
    "local_refusal",
    "seq_of",
]
