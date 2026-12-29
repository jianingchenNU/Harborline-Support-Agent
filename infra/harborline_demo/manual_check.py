"""Bind Sam's live-mail checks and optional draft suggestions to current ERP facts.

Only the interactive worker loads this hook. The stock API's check job carries a
ticket id, not an authenticated message id. Resolve the newest inbound from the
database and repeat the binding after the guard. The gateway independently checks
the exact message, visitor, Sam, buyer and ticket before and after the request.
"""

from __future__ import annotations

from functools import wraps
from typing import NamedTuple
from uuid import UUID

import manual_erp
import manual_order


class Target(NamedTuple):
    message_id: UUID
    buyer: str
    owner: str
    updated: object
    order: tuple[str, str] | None


_TAKEN = """
SELECT EXISTS (
  SELECT 1 FROM app.ticket_takeovers a
  JOIN app.users u ON u.id=a.user_id AND u.active AND u.roles=ARRAY['supervisor']::text[]
  WHERE a.ticket_id=:ticket AND a.user_id::text=:owner
  AND NOT EXISTS (SELECT 1 FROM app.approval_requests r WHERE r.ticket_id=a.ticket_id)
)
"""
_LATEST = """
SELECT m.id FROM app.messages m WHERE m.ticket_id=:ticket AND m.direction='inbound'
ORDER BY m.received_at DESC, {sequence} DESC LIMIT 1
"""
_LIVE = """
SELECT EXISTS (SELECT 1 FROM app.messages
  WHERE ticket_id=:ticket AND direction='inbound' AND message_id LIKE '<live-%@harborline.example>')
"""
_FAILED = "The current ERP record could not be verified. Nothing was sent. Refresh and check again."


async def target(deps, ticket_id):
    """None delegates ordinary simulated tickets. A suspect live ticket fails closed."""
    from sqlalchemy import text

    from agent.message_order import MESSAGE_SEQ
    from common.tickets.models import Message, Ticket

    async with deps.session_factory() as session:
        params = {"ticket": ticket_id}
        if not await session.scalar(text(_LIVE), params):
            return None
        ticket = await session.get_one(Ticket, ticket_id)
        if (
            not ticket.assignee_id
            or ticket.status not in ("in_progress", "resolved")
            or ticket.escalated_to is not None
            or ticket.flags not in ([], ["human_requested"])
            or not await session.scalar(text(_TAKEN), {**params, "owner": ticket.assignee_id})
        ):
            raise ValueError("no_active_takeover")
        latest = await session.scalar(text(_LATEST.replace("{sequence}", MESSAGE_SEQ)), params)
        message = await session.get_one(Message, latest)
        order = await manual_order.verified_order(session, ticket, message)
        return Target(message.id, message.buyer_id, ticket.assignee_id, ticket.updated_at, order)


async def lookup(deps, ticket_id, current):
    from agent.drafting.facts import Fact
    from agent.tools.mcp_caller import RunIdentity

    identity = RunIdentity(
        ticket_id=str(ticket_id),
        message_id=str(current.message_id),
        acting_buyer_id=current.buyer,
        sender_verified=True,
    )
    data = await manual_erp.refresh(deps, identity, *current.order)
    return Fact("tool:current-shipment", data) if data else None


async def _fresh(deps, ticket_id, current):
    if current.order is None:
        return []
    fact = await lookup(deps, ticket_id, current)
    if fact is None:
        raise ValueError("erp_unavailable")
    return [fact]


def scoped(deps, guard):
    """Never reuse shipping data from a previous draft, a suggestion or a preview."""

    async def check(body_text, *, ticket_id, message_id, facts=()):
        try:
            current = await target(deps, ticket_id)
            if current is None:
                return await guard(
                    body_text, ticket_id=ticket_id, message_id=message_id, facts=facts
                )
            records = [f for f in facts if f.id.startswith("kb:")]
            records.extend(await _fresh(deps, ticket_id, current))
            findings = await guard(
                body_text, ticket_id=ticket_id, message_id=current.message_id, facts=records
            )
            if await target(deps, ticket_id) != current:
                raise ValueError("ticket_changed")
            return findings
        except ValueError:
            return [{"check": "unsupported_claim", "detail": _FAILED}]

    return check


def draft_orders(original):
    """An optional Sam suggestion must use the same source as a hand-written reply."""

    @wraps(original)
    async def orders(deps, asked):
        sender = asked.identity
        ticket_id = UUID(sender.ticket_id)
        current = await target(deps, ticket_id)
        if current is None:
            return await original(deps, asked)
        if (
            not sender.sender_verified
            or sender.acting_buyer_id != current.buyer
            or sender.message_id != str(current.message_id)
        ):
            raise ValueError("draft_target_changed")
        return await _fresh(deps, ticket_id, current)

    return orders


def install():
    from agent.drafting import text_check
    from agent.drafting.guard_model import GuardUnavailable
    from worker import main, suggest

    original = main.check_reply_text
    jobs = main.WorkerSettings.functions
    if (
        jobs.count(original) != 1
        or original.__name__ != text_check.JOB
        or main.answer_check is not text_check.answer_check
        or main.write_suggestion is not suggest.write_suggestion
        or not callable(suggest._orders)
    ):
        raise RuntimeError("unexpected-manual-worker-contract")

    @wraps(original)
    async def check_reply_text(ctx, check_id):
        deps = ctx["deps"]
        guard = main.reply_text_guard(
            lambda: deps.models.get(main.GUARD_ROLE),
            timeout_s=deps.guard_timeout_s,
            clock=deps.clock,
        )
        check = scoped(deps, guard)

        async def safe_check(*args, **kwargs):
            try:
                return await check(*args, **kwargs)
            except Exception:
                # Preserve the original worker's unavailable reply, never log raw records.
                raise GuardUnavailable("manual check unavailable") from None

        return await main.answer_check(ctx["redis"], check_id, safe_check)

    jobs[jobs.index(original)] = check_reply_text
    suggest._orders = draft_orders(suggest._orders)
