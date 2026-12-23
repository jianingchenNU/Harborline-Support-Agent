"""The approval SLA cron (m5b-plan §7; M5.6): reminder at 50 %, reassignment at 100 %, at most
one templated holding reply per ticket.

One run (`approval_sla_tick`, registered in `worker.main.WorkerSettings.cron_jobs`):
1. every request awaiting a decision whose `remind_at` has passed and whose due steps are not all
   marked gets its steps, each in one short transaction guarded by the primary key of
   `approval_sla_actions` (the marker, the notifications, the events and — at the reassignment —
   the holding-reply decision commit together or not at all). Correctness never rests on arq's
   cron dedupe: overlapping runs block on the marker row and then do nothing.
   - remind (`now >= remind_at`): one notification to `assigned_to`, event
     `approval.reminder_sent`;
   - reassign (`now >= due_at`): `assigned_to = pool:<first missing role>`, one notification per
     missing role's pool (finance before supervisor), event `approval.reassigned`, and the
     holding reply decided (a `pending` row of `outbound_messages`; the partial unique index on
     the ticket makes it once per ticket) when the buyer's message is eligible (§7.3) and the
     send decision of every other automatic email (`agent.send_policy.decide_send`) lets it go
     (M6 gate 4, owner ruling 2026-12-22); held = no row, the reminder and reassignment stay.
   On a ticket the agent may not act on (escalated, taken over, closed, or with a flag of
   `NOT_ACTIONABLE_FLAGS`) the cron does nothing at all (FR-ESC-02, C-3; agent decision M5.6).
2. the outbox: the decision is taken again at the claim, under the ticket lock and then the
   recipient's lock, with the rate limit (`send_reply.decide_under_locks`); held = the row
   `failed` with the reason, never sent later. A `pending` reply that may go out is claimed
   (`sending`, committed) and only then sent
   through the outbound port; `sent` or `failed` afterwards. A claimed row is never sent again.
   M6.3: the worker's port is the SMTP adapter when SMTP_HOST is set, so holding replies really
   send (In-Reply-To and References = the buyer message's Message-ID).
3. a row left in `sending` for 10 minutes or more (a crash between the claim and the outcome) is
   never sent again: the ticket gets the flag `holding_reply_uncertain` and an event, once.

The job does nothing unless `ctx["approval_sla_enabled"]` is True (`on_startup` copies the setting
APPROVAL_SLA_CRON_ENABLED, default off, so a dev worker never acts on test rows); a ctx without
the key counts as disabled (fails closed).
Time is the injected clock (`ctx["clock"]`): due times, markers and `sent_at` come from it.
`claimed_at`, the rate window and the age of a claim use the wall clock (`ctx["wall_clock"]`,
else the injected clock), as `send_reply` does.
The job raises nothing for one request or row that fails (it is logged and the next run tries
again); a `BaseException` (a dying process) goes through. No model is called (D-NOMODEL); the
cron neither reads nor writes approval keys or tokens.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agent.approvals import AWAITING, given_role_keys
from agent.nodes.send_gate import holding_reply_facts, verified_address
from agent.nodes.send_reply import count_replies, decide_under_locks
from agent.outbound import OutboundEmail, OutboundMail
from agent.send_policy import SendFacts, decide_send
from agent.templates import load_template
from common.approvals.sla import REASSIGN, REMIND, due_steps, missing_roles
from common.logging import get_logger
from common.mailheaders import is_auto_reply
from common.tickets.actionable import agent_actionable
from common.tickets.events import append_event
from common.tickets.models import Message, Ticket
from common.tickets.status import TicketStatus
from common.time import utcnow

SessionFactory = async_sessionmaker[AsyncSession]
Clock = Callable[[], datetime]

ACTOR = "system"
TEMPLATE = "holding_reply"
HOLDING_REPLY = "holding_reply"
UNCERTAIN_FLAG = "holding_reply_uncertain"
UNCERTAIN_AFTER = timedelta(minutes=10)

_log = get_logger(__name__)

_CANDIDATES = text(
    "SELECT r.id FROM app.approval_requests r"
    " JOIN app.approval_status s ON s.id = r.id"
    " WHERE s.status = 'awaiting_approval' AND r.remind_at <= :now"
    " AND (NOT EXISTS (SELECT 1 FROM app.approval_sla_actions a"
    "                  WHERE a.approval_id = r.id AND a.kind = 'remind')"
    "      OR (r.due_at <= :now AND NOT EXISTS (SELECT 1 FROM app.approval_sla_actions a"
    "          WHERE a.approval_id = r.id AND a.kind = 'reassign')))"
    " ORDER BY r.requested_at, r.id"
)
# Lock order of a step, as in the API (m5b-plan §3.3): the ticket row, then the request row.
# Overlapping runs queue at the ticket, and a decision or takeover of the API is either before or
# after the whole step. A request never changes its ticket, so its id is read without a lock.
_TICKET_OF = text("SELECT ticket_id FROM app.approval_requests WHERE id = :i")
_REQUEST = text(
    "SELECT ticket_id, message_id, assigned_to, approvers_required, revision, remind_at, due_at"
    " FROM app.approval_requests WHERE id = :i FOR UPDATE"
)
_STATUS = text("SELECT status FROM app.approval_status WHERE id = :i")
_TICKET = text("SELECT status, assignee_id, flags FROM app.tickets WHERE id = :t FOR UPDATE")
_MARK = text(
    "INSERT INTO app.approval_sla_actions (approval_id, kind, at) VALUES (:i, :k, :at)"
    " ON CONFLICT DO NOTHING RETURNING kind"
)
_NOTIFY = text(
    "INSERT INTO app.notifications (recipient, kind, approval_id, ticket_id)"
    " VALUES (:r, :k, :i, :t)"
)
_REASSIGN = text("UPDATE app.approval_requests SET assigned_to = :to WHERE id = :i")
_DECIDE_REPLY = text(
    "INSERT INTO app.outbound_messages (ticket_id, message_id, kind, template_version, to_addr,"
    " status) VALUES (:t, :m, 'holding_reply', :v, :to, 'pending')"
    " ON CONFLICT (ticket_id) WHERE kind = 'holding_reply' DO NOTHING"
)
_PENDING = text(
    "SELECT id FROM app.outbound_messages WHERE kind = 'holding_reply' AND status = 'pending'"
    " ORDER BY created_at, id"
)
_PENDING_ROW = text(
    "SELECT o.ticket_id, o.message_id, o.to_addr, o.template_version, t.ticket_no,"
    " m.message_id AS rfc_id, m.subject"
    " FROM app.outbound_messages o JOIN app.tickets t ON t.id = o.ticket_id"
    " JOIN app.messages m ON m.id = o.message_id"
    " WHERE o.id = :o AND o.status = 'pending'"
)
_CLAIM = text(
    "UPDATE app.outbound_messages SET status = 'sending', claimed_at = :now"
    " WHERE id = :o AND status = 'pending' RETURNING id"
)
_SENT = text(
    "UPDATE app.outbound_messages SET status = 'sent', sent_at = :now"
    " WHERE id = :o AND status = 'sending' RETURNING id"
)
_FAILED = text(
    "UPDATE app.outbound_messages SET status = 'failed' WHERE id = :o AND status = :from"
    " RETURNING id"
)
_STALE = text(
    "SELECT id, ticket_id FROM app.outbound_messages WHERE kind = 'holding_reply'"
    " AND status = 'sending' AND claimed_at <= :cutoff ORDER BY claimed_at, id"
)
_FLAG_UNCERTAIN = text(
    "UPDATE app.tickets SET flags = flags || CAST(:flag AS jsonb), updated_at = :now"
    " WHERE id = :t AND NOT (flags @> CAST(:flag AS jsonb)) RETURNING id"
)


def _may_act(status: str, assignee_id: str | None, flags: Any) -> bool:
    """The agent may act on the ticket: agent-actionable (§4.2 rule 3) and not closed."""
    if status == TicketStatus.CLOSED.value:
        return False
    return agent_actionable(status, assignee_id, cast(list[str], flags or []))


async def approval_sla_tick(ctx: dict[str, Any]) -> dict[str, int]:
    """One run of the approval SLA cron (m5b-plan §7). Returns counts (for the arq log)."""
    if ctx.get("approval_sla_enabled", False) is not True:
        return {}  # off (default) or the key is missing: fail closed, no table is touched
    factory: SessionFactory = ctx["session_factory"]
    outbound: OutboundMail = ctx["outbound"]
    clock: Clock = ctx.get("clock") or utcnow
    wall: Clock = ctx.get("wall_clock") or clock
    counts = {"steps": 0, "sent": 0, "failed": 0, "uncertain": 0, "errors": 0}

    async with factory() as session:
        ids = [r[0] for r in await session.execute(_CANDIDATES, {"now": clock()})]
        await session.rollback()
    for approval_id in ids:
        try:
            for kind in (REMIND, REASSIGN):
                if await _step(factory, approval_id, kind, clock(), wall):
                    counts["steps"] += 1
        except Exception as err:
            counts["errors"] += 1
            _log.warning(
                "approval_sla_step_failed", approval_id=str(approval_id), error=type(err).__name__
            )

    async with factory() as session:
        pending = [r[0] for r in await session.execute(_PENDING)]
        await session.rollback()
    for outbound_id in pending:
        try:
            outcome = await _send_holding_reply(factory, outbound, outbound_id, clock, wall)
        except Exception as err:
            counts["errors"] += 1
            _log.warning(
                "holding_reply_drain_failed", outbound_id=str(outbound_id), error=type(err).__name__
            )
            continue
        if outcome in counts:
            counts[outcome] += 1

    try:
        counts["uncertain"] += await _flag_uncertain(factory, clock, wall)
    except Exception as err:
        counts["errors"] += 1
        _log.warning("holding_reply_uncertain_check_failed", error=type(err).__name__)
    return counts


async def _step(
    factory: SessionFactory,
    approval_id: UUID,
    kind: str,
    now: datetime,
    wall_now: Clock | None = None,
) -> bool:
    """One SLA step of one request in one transaction; True when this run did it. `wall_now`
    (the rate window's clock) defaults to `now`."""
    async with factory() as session, session.begin():
        ticket_id = (await session.execute(_TICKET_OF, {"i": approval_id})).scalar_one_or_none()
        if ticket_id is None:
            return False
        ticket = (await session.execute(_TICKET, {"t": ticket_id})).mappings().one()
        req = (await session.execute(_REQUEST, {"i": approval_id})).mappings().one()
        status = (await session.execute(_STATUS, {"i": approval_id})).scalar_one_or_none()
        if status != AWAITING or kind not in due_steps(now, req["remind_at"], req["due_at"]):
            return False
        if not _may_act(ticket["status"], ticket["assignee_id"], ticket["flags"]):
            return False
        marked = (
            await session.execute(_MARK, {"i": approval_id, "k": kind, "at": now})
        ).scalar_one_or_none()
        if marked is None:
            return False  # another run did this step
        if kind == REMIND:
            await _remind(session, approval_id, req)
        else:
            await _reassign(session, approval_id, req, wall_now or (lambda: now))
        return True


async def _remind(session: AsyncSession, approval_id: UUID, req: Mapping[Any, Any]) -> None:
    assigned = str(req["assigned_to"])
    await session.execute(
        _NOTIFY,
        {"r": assigned, "k": "approval_reminder", "i": approval_id, "t": req["ticket_id"]},
    )
    await append_event(
        session,
        ticket_id=req["ticket_id"],
        type="approval.reminder_sent",
        actor=ACTOR,
        payload={"approval_id": str(approval_id), "assigned_to": assigned},
    )


async def _reassign(
    session: AsyncSession,
    approval_id: UUID,
    req: Mapping[Any, Any],
    wall_now: Clock,
) -> None:
    given = await given_role_keys(session, approval_id, int(req["revision"]))
    missing = missing_roles(list(req["approvers_required"]), given)
    pools = [f"pool:{role}" for role in missing]
    if pools:
        await session.execute(_REASSIGN, {"to": pools[0], "i": approval_id})
    for pool in pools:
        await session.execute(
            _NOTIFY,
            {"r": pool, "k": "approval_reassigned", "i": approval_id, "t": req["ticket_id"]},
        )
    await append_event(
        session,
        ticket_id=req["ticket_id"],
        type="approval.reassigned",
        actor=ACTOR,
        payload={"approval_id": str(approval_id), "from": str(req["assigned_to"]), "to": pools},
    )
    await _decide_holding_reply(session, req, wall_now)


async def _decide_holding_reply(
    session: AsyncSession, req: Mapping[Any, Any], wall_now: Clock
) -> None:
    """The holding reply decided once per ticket (§7.3): the buyer's message is not automatic mail
    and the send decision lets a reply to its verified address go (never the From header). The
    step already holds the ticket and the request; the recipient's lock is not taken here: the
    decision that counts for the mail is the one at the claim."""
    ticket = await session.get(Ticket, req["ticket_id"])
    message = await session.get(Message, req["message_id"])
    if ticket is None or message is None or is_auto_reply(message.headers or {}):
        return
    address = verified_address(message.auth_results)
    if address is None:
        return
    recent, _ = await count_replies(session, address, wall_now)
    decision = decide_send(holding_reply_facts(ticket, message, address, recent))
    if not decision.send:
        _log.info("holding_reply_held", ticket_id=str(ticket.id), reason=decision.reason)
        return
    await session.execute(
        _DECIDE_REPLY,
        {
            "t": req["ticket_id"],
            "m": req["message_id"],
            "v": load_template(TEMPLATE).version,
            "to": address,
        },
    )


def _subject(subject: str | None, ticket_no: int) -> str:
    ref = f"[HL-#{ticket_no}]"
    if not subject or not subject.strip():
        return f"Your request {ref}"
    subject = subject.strip()
    prefix = "" if subject.lower().startswith("re:") else "Re: "
    return f"{prefix}{subject} {ref}"


async def _send_holding_reply(
    factory: SessionFactory,
    outbound: OutboundMail,
    outbound_id: UUID,
    clock: Clock,
    wall_now: Clock | None = None,
) -> str | None:
    """Decide again and claim (one committed transaction), then send through the port, then
    record the outcome. Returns "sent", "failed" or None (another run claimed it, or nothing to
    do). `wall_now` defaults to `clock`."""
    async with factory() as session, session.begin():
        row = (await session.execute(_PENDING_ROW, {"o": outbound_id})).mappings().one_or_none()
        if row is None:
            return None
        held, now = await _decide_at_claim(session, row, wall_now or clock)
        if held is not None:  # the buyer gets nothing from the agent now, and nothing later
            if (await session.execute(_FAILED, {"o": outbound_id, "from": "pending"})).first():
                await _outcome_event(session, "failed", row, outbound_id, reason=held)
                return "failed"
            return None
        if (await session.execute(_CLAIM, {"o": outbound_id, "now": now})).first() is None:
            return None
    prompt = load_template(TEMPLATE)
    email = OutboundEmail(
        to=str(row["to_addr"]),
        subject=_subject(row["subject"], int(row["ticket_no"])),
        body_text=prompt.text,
        in_reply_to=str(row["rfc_id"]),
        references=(str(row["rfc_id"]),),  # M6.3: threads in the buyer's mail client
        ticket_id=row["ticket_id"],
    )
    try:
        await outbound.send(email)
    except Exception as err:
        async with factory() as session, session.begin():
            if (await session.execute(_FAILED, {"o": outbound_id, "from": "sending"})).first():
                await _outcome_event(session, "failed", row, outbound_id, reason=type(err).__name__)
        return "failed"
    async with factory() as session, session.begin():
        if (await session.execute(_SENT, {"o": outbound_id, "now": clock()})).first():
            await _outcome_event(session, "sent", row, outbound_id)
    return "sent"


async def _decide_at_claim(
    session: AsyncSession, row: Mapping[Any, Any], wall_now: Clock
) -> tuple[str | None, datetime]:
    """(why the pending reply may not go out, or None; the claim's time), on facts read under the
    ticket's and the recipient's locks."""
    to_addr = str(row["to_addr"]).strip().lower()
    ticket = await session.get_one(Ticket, row["ticket_id"])

    async def facts(recent: int) -> SendFacts:
        message = await session.get_one(Message, row["message_id"])
        return holding_reply_facts(ticket, message, to_addr, recent)

    decision, now = await decide_under_locks(session, ticket, to_addr, facts, wall_now)
    if ticket.status == TicketStatus.CLOSED.value:  # no reason of the send decision names it
        return "ticket_not_actionable", now
    return decision.reason, now


async def _outcome_event(
    session: AsyncSession,
    outcome: str,
    row: Mapping[Any, Any],
    outbound_id: UUID,
    *,
    reason: str | None = None,
) -> None:
    payload: dict[str, Any] = {
        "ticket_id": str(row["ticket_id"]),
        "outbound_id": str(outbound_id),
        "template_version": str(row["template_version"]),
    }
    if reason is not None:
        payload["reason"] = reason
    await append_event(
        session,
        ticket_id=row["ticket_id"],
        type=f"message.holding_reply_{outcome}",
        actor=ACTOR,
        payload=payload,
    )


async def _flag_uncertain(factory: SessionFactory, clock: Clock, wall_now: Clock) -> int:
    """Rows claimed 10 minutes ago or more and still `sending`: never sent again; the ticket is
    flagged `holding_reply_uncertain` with one event (a human checks the mail provider). The age
    is measured on the wall clock, which stamped `claimed_at`."""
    now = clock()
    async with factory() as session:
        stale = list(await session.execute(_STALE, {"cutoff": wall_now() - UNCERTAIN_AFTER}))
        await session.rollback()
    flagged = 0
    for outbound_id, ticket_id in stale:
        async with factory() as session, session.begin():
            done = await session.execute(
                _FLAG_UNCERTAIN, {"flag": f'["{UNCERTAIN_FLAG}"]', "now": now, "t": ticket_id}
            )
            if done.first() is None:
                continue
            await append_event(
                session,
                ticket_id=ticket_id,
                type="message.holding_reply_uncertain",
                actor=ACTOR,
                payload={"ticket_id": str(ticket_id), "outbound_id": str(outbound_id)},
            )
            flagged += 1
    return flagged


__all__ = ["UNCERTAIN_AFTER", "UNCERTAIN_FLAG", "approval_sla_tick"]
