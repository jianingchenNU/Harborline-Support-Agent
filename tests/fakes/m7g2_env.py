"""M7 gate round 2, the matrix of the one rule for open needs, on rows.

Message M is the answered one, message O another one of the same ticket, and O needs a person
with a reason. Every reason the code knows x how O's need was recorded x who sends x the order of
the two messages. The expected value is `kept`, written from the rule of the gate round:

- open needs: the newest record of each message, counting all `ticket.review_requested` events
  after the last `resolved` / `closed`, and the last `status_changed` to `human_review` only while
  the ticket still is in `human_review`; a record without `message_id` belongs to another message;
- a person's release: every need of another message keeps the ticket, except a reason in
  {autonomy_review, decline_review, reply_rate_limited};
- the graph's own send: every need of another message keeps it; one of those three reasons only
  while the newest draft of that message is still held and undecided.

Invariant: a ticket that ends `resolved` / `awaiting_customer` after a sent reply has no open need
left, and with no open need it leaves review.

INTERFACE FIXED: the graph's send ends a ticket through `agent.nodes.update_ticket.resolve` /
`await_customer` `(session, state, ticket)`; the released one through the job `release_reply`.
The released cells write the rows while the mail is on its way, so that the move after the send is
judged for every reason, also those a release would be refused for."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker

from agent import graph as graph_module
from agent import release_policy, send_policy
from agent.drafting.models import HANDOFF_REASONS
from agent.nodes import (
    await_approval,
    classify,
    draft_reply,
    human_review,
    identify_sender,
    revalidate,
    risk_gate,
    update_ticket,
)
from agent.sop import gather, steps
from common.tickets.models import Ticket
from common.tickets.status import REVIEW_EXIT_REASONS
from fakes.m7b5_env import add_draft, add_event, add_message, decide, held_ticket, hold
from fakes.m7b6_env import ReleaseWorker, ticket_of
from fakes.m54b_env import Env, User

# from the rule, not from the product
RELEASABLE = frozenset({"autonomy_review", "decline_review", "reply_rate_limited"})
NO_REASON = None  # a record without a reason
CODE_REASONS = sorted(
    set(update_ticket.SOP_REVIEW_REASONS)
    | set(REVIEW_EXIT_REASONS)
    | set(HANDOFF_REASONS)
    | set(classify.TRIAGE_REASONS)
    | set(human_review.MODEL_OUTPUT_REASONS)
    | set(graph_module.GUARD_HOLD_REASONS)
    | set(graph_module.DRAFT_FAILURE_REASONS)
    | set(graph_module.DRAFTED_SOP_REASONS)
    | set(send_policy.HOLD_PRECEDENCE)
    | set(release_policy.RELEASABLE_TICKET_REASONS)
    | set(release_policy.MAY_HAVE_GONE_OUT)
    | set(await_approval.REVIEW_REASONS.values())
    | {release_policy.NEWER_MESSAGE, release_policy.TICKET_CHANGED}
    | {graph_module.SANCTIONS_HIT, graph_module.GRAPH_VERSION_INCOMPATIBLE}
    | {graph_module.REPLY_REQUIRED, human_review.DEFAULT_REASON, human_review.UNVERIFIED_SENDER}
    | {identify_sender.CROSS_BUYER_SENDER, identify_sender.ERP_UNAVAILABLE}
    | {risk_gate.ACTION_BLOCKED, risk_gate.ESCALATION_REQUIRED, risk_gate.APPROVAL_PENDING}
    | {risk_gate.AGENT_NOT_ACTIONABLE, risk_gate.ACTION_PROPOSED, risk_gate.AMOUNT_MISMATCH}
    | {revalidate.ROUNDS_EXCEEDED, gather.STEP_BUDGET_EXCEEDED}
    | {steps.INVALID_PROPOSAL, steps.UNSUPPORTED_CHANGE, steps.BUYER_MESSAGE_NEEDS_REPLY}
    | {draft_reply.NO_GROUNDING, draft_reply.KB_UNAVAILABLE, draft_reply.DRAFT_FAILED}
)
REASONS = [*CODE_REASONS, "brand_new", NO_REASON]
SENDERS = ["released_reply", "released_question", "graph_reply", "graph_question"]
ORDERS = ["other_earlier", "other_later"]
ENDED = {"reply": ("resolved", None), "question": ("awaiting_customer", "needs_info")}


# --- the table -----------------------------------------------------------------------------------
def kept(sender: str, reason: str | None, record: str, draft: str, has_id: bool) -> bool | None:
    """Must O's need keep the ticket? None: the rule says nothing about this cell."""
    if sender.startswith("released"):
        return reason not in RELEASABLE
    if record == "brought":  # the ticket left review since: that record ended with it
        return False
    needed = (has_id and draft == "held") if reason in RELEASABLE else True
    if record == "still_in_review":
        # in review already: a send of the graph never ends it, with or without a need
        return True if needed else None
    return needed


# --- arranging -----------------------------------------------------------------------------------
async def status_record(
    env: Env,
    ticket: Any,
    source: str,
    target: str,
    reason: str | None = None,
    message: Any = None,
) -> None:
    payload = {"from": source, "to": target, "reason": reason}
    if message is not None:
        payload["message_id"] = str(message)
    await add_event(env, ticket, "ticket.status_changed", payload)


async def requested(env: Env, ticket: Any, message: Any, reason: str | None) -> None:
    payload: dict[str, Any] = {} if message is None else {"message_id": str(message)}
    if reason is not None:
        payload["reason"] = reason
    await add_event(env, ticket, "ticket.review_requested", payload)


async def other_message(env: Env, ticket: Any, order: str, draft: str) -> Any:
    minutes = -30 if order == "other_earlier" else 30
    other = await add_message(env, ticket, minutes)
    if draft != "none":
        status = "held" if draft == "held" else "discarded"
        made = await add_draft(env, ticket, other, minutes + 2, status=status)
        await hold(env, ticket, made, "autonomy_review", minutes + 3)
    return other


# --- the released reply --------------------------------------------------------------------------
async def released_cell(
    env: Env, who: User, kind: str, reason: str | None, record: str, order: str, has_id: bool
) -> tuple[str, str | None]:
    ticket, message, draft = await held_ticket(env)
    await env.owner_sql(
        "UPDATE app.reply_drafts SET status = 'released', kind = :k WHERE id = :d",
        k="clarifying_question" if kind == "question" else "reply",
        d=draft,
    )
    await decide(env, who, ticket, draft, "release", 4)

    async def arrive(_email: Any) -> None:
        other = await other_message(env, ticket, order, "none")
        need = other if has_id else None
        if record == "brought":
            await status_record(env, ticket, "new", "human_review", reason, need)
            await env.set_ticket(ticket, status_reason=reason)
            await requested(env, ticket, message, "autonomy_review")
            return
        if record == "later":
            await status_record(env, ticket, "new", "human_review", "autonomy_review", message)
            await requested(env, ticket, need, reason)
            return
        await env.set_ticket(ticket, flags=["review_requested"])
        await requested(env, ticket, need, reason)
        await status_record(env, ticket, "in_progress", "awaiting_approval")
        await status_record(env, ticket, "awaiting_approval", "in_progress")
        await status_record(env, ticket, "in_progress", "human_review", "autonomy_review", message)

    job = ReleaseWorker(env)
    job.outbound.before = arrive
    assert await job.run(draft) == "sent"
    assert len(job.outbound.sent) == 1
    row = await ticket_of(env, ticket)
    return row["status"], row["status_reason"]


# --- the graph's own send ------------------------------------------------------------------------
async def graph_cell(
    env: Env, kind: str, reason: str | None, record: str, order: str, draft: str, has_id: bool
) -> tuple[str, str | None]:
    in_review = record == "still_in_review"
    status = "human_review" if in_review else "in_progress"
    ticket, message, own = await held_ticket(env, status=status, status_reason=None)
    await env.owner_sql("UPDATE app.reply_drafts SET status = 'ready' WHERE id = :d", d=own)
    other = await other_message(env, ticket, order, draft)
    need = other if has_id else None
    if record in ("brought", "still_in_review"):
        await status_record(env, ticket, "new", "human_review", reason, need)
        if record == "brought":
            await status_record(env, ticket, "human_review", "triaged")
    elif record == "later":
        await status_record(env, ticket, "new", "human_review", "model_unavailable")
        await requested(env, ticket, need, reason)
        await status_record(env, ticket, "human_review", "triaged")
    else:
        await env.set_ticket(ticket, flags=["review_requested"])
        await status_record(env, ticket, "in_progress", "awaiting_approval")
        await requested(env, ticket, need, reason)
        await status_record(env, ticket, "awaiting_approval", "in_progress")
    if in_review:
        await env.set_ticket(ticket, status_reason=reason or "unspecified")

    drafted = "clarifying_question" if kind == "question" else "reply"
    state: Any = {
        "ticket_id": str(ticket),
        "message_id": str(message),
        "draft": {"draft_id": str(own), "kind": drafted},
        "reply_sent": {"draft_id": str(own)},
    }
    factory = async_sessionmaker(env.owner, expire_on_commit=False)
    async with factory() as session, session.begin():
        row = await session.get_one(Ticket, ticket, with_for_update=True)
        if kind == "question":
            await update_ticket.await_customer(session, state, row)
        else:
            await update_ticket.resolve(session, state, row)
    after = await ticket_of(env, ticket)
    return after["status"], after["status_reason"]
