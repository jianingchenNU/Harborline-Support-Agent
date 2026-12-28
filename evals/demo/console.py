"""The parts of `make demo-ui`: a person decides in the console instead of the script (M7.B7).

`run_with_console` (called by `evals.demo.driver --console`) writes one access token per demo
account to a file, makes the labelled example request, says what to do, and runs the four emails
with `ConsoleApprover`, `ConsoleRelease` and `ConsoleByHand`, which only read the database until a
person has decided. Expectations that differ from `make demo` are in console_overlay.json.

The example (owner decision D5) is a refund that needs two keys. Its request is written by the
graph's own node `request_approval`; no agent run stands behind it. Its message is already
processed, so the resume job after a decision ends as `already_resumed` and the sweeper leaves it
alone: nothing is carried out, sent or tried again. Its ticket number is below the first number of
the sequence, so the four emails get the same numbers as in `make demo`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from scripts import users
from scripts.demo_db import DEMO_ACCOUNTS, DEMO_SUPERVISOR
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from agent.deps import GraphDeps, run_config
from agent.nodes.request_approval import request_approval
from agent.outbound import RefusingOutboundMail
from agent.runs.lease import acquire, release
from agent.sop.keys import idempotency_key
from agent.state import TicketState
from common.config import get_settings
from common.db import create_engine
from common.money import Money
from common.tickets import Ticket, append_event
from common.tickets.models import TICKET_NO_START, Message
from common.time import calendar_from_settings
from evals.demo.driver import (
    AFTER_PERSON,
    DEMO_DATABASE,
    DEMO_DIR,
    DemoDatabase,
    Mailbox,
    run_demo,
)
from policy import evaluate
from policy.actions import TIERS, payload_hash
from policy.facts import ClaimsRefundsFacts
from policy.gate import GateAction, gate

OVERLAY_PATH = DEMO_DIR / "console_overlay.json"
OVERLAY_ONLY = frozenset({"wait_release", AFTER_PERSON})  # keys that cases.json does not have
WAIT_S = 30 * 60.0
POLL_S = 2.0
INTERRUPTED = 130
AWAITING = "awaiting_approval"
ONLY_APPROVE = (
    "of the decisions on an approval only Approve has a recorded continuation (you may change the "
    "reply with it); after Change the amount or Reject the run ends in human review with "
    "model_unavailable"
)
NOT_RECORDED = f"no recorded answer for this decision ({ONLY_APPROVE})"


# --- expectations --------------------------------------------------------------------------------
def with_overlay(
    cases: Sequence[Mapping[str, Any]], path: Path = OVERLAY_PATH
) -> list[dict[str, Any]]:
    """The cases with the overlay's expectations; an unknown case or key is an error."""
    changes: dict[str, dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))["expect"]
    unknown = set(changes) - {str(c["id"]) for c in cases}
    if unknown:
        raise ValueError(f"the overlay names unknown cases {sorted(unknown)}")
    out: list[dict[str, Any]] = []
    for case in cases:
        change = changes.get(str(case["id"]), {})
        extra = set(change) - set(case["expect"]) - OVERLAY_ONLY
        if extra:
            raise ValueError(f"the overlay has unknown expectations {sorted(extra)}")
        out.append({**case, "expect": {**case["expect"], **change}})
    return out


# --- the file with the access tokens -------------------------------------------------------------
def write_private(path: Path, content: str) -> None:
    """`path` with `content`, readable by its owner only from the first moment: a new file (mode
    0600) takes the name in one step, so an older file or a link there is replaced, not followed."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    new = path.with_name(f".{path.name}.{secrets.token_hex(8)}")
    handle = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(new, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(new)
        raise


async def write_access_file(engine: AsyncEngine, path: Path, address: str) -> None:
    """One access token per console account to `path` and nowhere else."""
    blocks = [f"Harborline demo: sign in at {address}. The tokens work only while this demo runs."]
    async with engine.begin() as conn:
        for email, name, roles in DEMO_ACCOUNTS:
            if email == DEMO_SUPERVISOR:
                continue  # the account of `make demo`
            wanted = argparse.Namespace(email=email, label="demo-ui", days=1)
            issued = await users.issue_token(conn, wanted)
            blocks.append(f"{name} ({roles}), {email}\n{issued[-1]}")
    write_private(path, "\n\n".join(blocks) + "\n")


# --- the example request that needs two keys -----------------------------------------------------
EXAMPLE_BUYER = "B-EXAMPLE"
EXAMPLE_ORDER = "SO-EXAMPLE-1"
EXAMPLE_FROM = "example@buyer.example"
EXAMPLE_FLAG = "example"
EXAMPLE_TICKET_NO = TICKET_NO_START - 1
EXAMPLE_BODY = (
    "This is an example made for the demo, not an email.\n\n"
    f"We paid order {EXAMPLE_ORDER} and by mistake sent EUR 2,400.00 too much. "
    "Please refund the difference."
)


def _eur(minor: int) -> Money:
    return Money(amount_minor=minor, currency="EUR")


def example_state(ticket_id: UUID, message_id: UUID, now: datetime) -> dict[str, Any]:
    """The run state `request_approval` reads: a refund of EUR 2,400.00 with the real verdict of
    the policy and the real decision of the risk gate on it."""
    amount = _eur(240_000)
    facts = ClaimsRefundsFacts(
        order_status="DELIVERED",
        buyer_flags=[],
        sender_verified=True,
        fx_to_usd=Decimal("1.08"),
        claim_type="overpayment",
        delivered_at=None,
        reported_at=now.date(),
        evidence_photos_count=0,
        requested_amount=amount,
        affected_lines_value=amount,
        paid_amount=_eur(2_080_000),
        already_refunded_or_credited=_eur(0),
        auto_approved_last_30d=_eur(0),
    )
    verdict = evaluate("claims_refunds", facts)
    tool = "issue_refund"
    decision = gate(
        GateAction(action_type=tool, tier=TIERS[tool]),
        verdict=verdict,
        autonomy="L0",
        flags=frozenset(),
        sender_verified=True,
        budget_exceeded=False,
    )
    payload = {
        "so_no": EXAMPLE_ORDER,
        "amount": amount.model_dump(mode="json"),
        "reason_code": "overpayment",
        "claim_id": None,
        "method": "original_method",
    }
    action = {
        "action_type": tool,
        "tier": TIERS[tool],
        "so_no": EXAMPLE_ORDER,
        "sop_ordinal": 0,
        "payload": payload,
        "expected_version": "example",
        "approval_version": "example",
        "payload_hash": payload_hash(tool, EXAMPLE_BUYER, payload),
        "idempotency_key": idempotency_key(
            ticket_id=str(ticket_id),
            message_id=str(message_id),
            subtask_ordinal=0,
            action_type=tool,
            entity_id=EXAMPLE_ORDER,
        ),
        "rationale": f"Example: {tool} for {EXAMPLE_ORDER}; policy verdict {verdict.decision}",
    }
    return {
        "ticket_id": str(ticket_id),
        "message_id": str(message_id),
        "approval_round": 0,
        "sender": {"verified": True, "buyer_id": EXAMPLE_BUYER},
        "proposed_actions": [action],
        "sop_results": [
            {
                "verdict": verdict.model_dump(mode="json"),
                "policy_facts": facts.model_dump(mode="json"),
            }
        ],
        "gate_decisions": [decision.model_dump(mode="json")],
    }


async def create_example(
    engine: AsyncEngine, now: datetime, *, ticket_no: int = EXAMPLE_TICKET_NO
) -> UUID:
    """The example ticket, its processed message and its approval request; the request's id."""
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session, session.begin():
        ticket = Ticket(
            ticket_no=ticket_no, buyer_id=EXAMPLE_BUYER, primary_intent="refund_request",
            language="en", flags=[EXAMPLE_FLAG], created_at=now, updated_at=now,
        )  # fmt: skip
        session.add(ticket)
        await session.flush()
        message = Message(
            ticket_id=ticket.id, direction="inbound", message_id=f"<{ticket.id}@buyer.example>",
            from_addr=EXAMPLE_FROM, to_addrs=["support@harborline.example"],
            subject="Example: refund that needs two approvals", body_text=EXAMPLE_BODY,
            language="en", sender_verified=True, buyer_id=EXAMPLE_BUYER,
            auth_results={"address": EXAMPLE_FROM, "verified": True, "reasons": []},
            received_at=now, processed_at=now,
        )  # fmt: skip
        session.add(message)
        await append_event(
            session,
            ticket_id=ticket.id,
            type="ticket.created",
            actor="system",
            payload={"ticket_no": ticket_no, "example": True},
        )
        ticket_id, message_id = ticket.id, message.id
    lease = await acquire(
        factory, ticket_id=ticket_id, message_id=message_id, holder="demo-example", now=now
    )
    if lease is None:
        raise RuntimeError("the new example ticket is already in use")
    unused = cast(Any, None)  # the node uses the clock, the calendar and the database only
    deps = GraphDeps(
        object_store=unused,
        models=unused,
        outbound=RefusingOutboundMail(),
        clock=lambda: now,
        contacts=unused,
        authserv_id="",
        calendar=calendar_from_settings(get_settings()),
        session_factory=factory,
    )
    state = cast(TicketState, example_state(ticket_id, message_id, now))
    update = await request_approval(state, run_config(deps, lease))
    await release(factory, lease, now=now)
    return UUID(update["approval_id"])


# --- waiting for a person ------------------------------------------------------------------------
class Reader:
    """Short reads of the demo database, one connection each (as `DemoDatabase`)."""

    def __init__(self, database_url: str) -> None:
        self._url = database_url

    async def _row(self, sql: str, params: Mapping[str, Any]) -> tuple[Any, ...] | None:
        engine = create_engine(self._url)
        try:
            async with engine.connect() as conn:
                row = (await conn.execute(text(sql), dict(params))).first()
        finally:
            await engine.dispose()
        return None if row is None else tuple(row)

    def approval(self, approval_id: str) -> tuple[str, int]:
        """(status, ticket number) of a request."""
        sql = (
            "SELECT s.status, t.ticket_no FROM app.approval_status s"
            " JOIN app.tickets t ON t.id = s.ticket_id WHERE s.id = :i"
        )
        row = asyncio.run(self._row(sql, {"i": approval_id}))
        if row is None:
            raise RuntimeError("the approval request is gone")
        return str(row[0]), int(row[1])

    def reply_end(self, message_id: str) -> str | None:
        """The event that ended the wait for the held reply of a message's ticket, if any."""
        sql = (
            "SELECT e.type FROM app.ticket_events e JOIN app.messages m"
            " ON m.ticket_id = e.ticket_id WHERE m.id = :m AND e.type IN ('reply.sent',"
            " 'reply.failed', 'message.reply_uncertain', 'draft.discarded', 'ticket.taken_over')"
            " ORDER BY e.id DESC LIMIT 1"
        )
        row = asyncio.run(self._row(sql, {"m": message_id}))
        return None if row is None else str(row[0])

    def handled(self, message_id: str) -> tuple[int, str | None]:
        """(ticket number, the event that ended a person's work on a message's ticket, if any)."""
        sql = (
            "SELECT t.ticket_no, (SELECT e.type FROM app.ticket_events e WHERE e.ticket_id = t.id"
            " AND e.type IN ('reply.sent', 'reply.failed', 'message.reply_uncertain',"
            " 'ticket.closed') ORDER BY e.id DESC LIMIT 1)"
            " FROM app.messages m JOIN app.tickets t ON t.id = m.ticket_id WHERE m.id = :m"
        )
        row = asyncio.run(self._row(sql, {"m": message_id}))
        if row is None:
            raise RuntimeError("the message is gone")
        return int(row[0]), None if row[1] is None else str(row[1])


class Waiter:
    def __init__(
        self,
        reader: Reader,
        out: Callable[[str], None],
        *,
        timeout_s: float = WAIT_S,
        now: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.reader = reader
        self.out = out
        self.timeout_s = timeout_s
        self.minutes = round(timeout_s / 60)
        self._now = now
        self._sleep = sleep

    def until(self, read: Callable[[], str | None]) -> str | None:
        """The first answer of `read` that is not None; None after the time limit."""
        deadline = self._now() + self.timeout_s
        while (found := read()) is None and self._now() < deadline:
            self._sleep(POLL_S)
        return found


class ConsoleApprover(Waiter):
    """The driver's `Approver`: it gives no key, it waits until people have decided."""

    def approve(self, approval_id: str) -> bool:
        def decided() -> str | None:
            status, _ = self.reader.approval(approval_id)
            return None if status == AWAITING else status

        _, ticket_no = self.reader.approval(approval_id)
        self.out(f"Waiting up to {self.minutes} minutes for your approval of HL-#{ticket_no}.")
        self.out(f"  As Sam: Approvals, HL-#{ticket_no}. Click the photo to see it larger.")
        self.out(f"  Then Approve. Note: {ONLY_APPROVE}.")
        status = self.until(decided)
        if status is None:
            self.out(f"  No decision on HL-#{ticket_no} within {self.minutes} minutes.")
            return False
        self.out(f"  HL-#{ticket_no}: the request is now {status.replace('_', ' ')}.")
        return status not in ("rejected", "taken_over")  # consumed or voided: it was approved


class ConsoleRelease(Waiter):
    def __call__(self, message_id: str) -> None:
        self.out(f"The reply is held. Waiting up to {self.minutes} minutes for you to release it.")
        self.out("  As Sam or Lee: Tickets, Review, open the ticket, Release.")
        self.out("  You can change the text there before it is sent, or release it as it is.")
        end = self.until(lambda: self.reader.reply_end(message_id))
        self.out(f"  Held reply: {end or f'no decision within {self.minutes} minutes'}.")


ENDED = {
    "reply.sent": "your reply was sent",
    "reply.failed": "the reply could not be sent",
    "message.reply_uncertain": "it is not known whether the reply was sent",
    "ticket.closed": "you closed the ticket",
}


class ConsoleByHand(Waiter):
    """The emails that the agent leaves to people: waits until each one is answered or closed."""

    def __call__(self, message_ids: Sequence[str]) -> None:
        numbers = [f"HL-#{self.reader.handled(m)[0]}" for m in message_ids]
        self.out(f"The agent leaves {' and '.join(numbers)} to a person. Waiting up to")
        self.out(f"{self.minutes} minutes in all for you to answer them.")
        self.out("  As Lee: Tickets, Review, open the ticket, Take ticket, Write a reply, Send.")
        self.out("  The tickets you have taken are in the list Mine.")
        self.out("  To skip this: press Ctrl+C. The results so far are above.")
        left = dict(zip(message_ids, numbers, strict=True))

        def all_handled() -> str | None:
            for message_id, number in list(left.items()):
                _, end = self.reader.handled(message_id)
                if end is not None:
                    self.out(f"  {number}: {ENDED[end]}.")
                    del left[message_id]
            return None if left else "done"

        self.until(all_handled)
        for number in left.values():
            self.out(f"  {number}: no answer within {self.minutes} minutes; it stays in Review.")


# --- the run -------------------------------------------------------------------------------------
async def prepare(database_url: str, *, file: Path, address: str, clock: datetime) -> None:
    """The access tokens and the example, on the demo database only."""
    engine = create_engine(database_url, hide_parameters=True)
    try:
        async with engine.connect() as conn:
            name = (await conn.execute(text("SELECT current_database()"))).scalar_one()
        if name != DEMO_DATABASE:
            raise RuntimeError(f"make demo-ui works on {DEMO_DATABASE} only, not on {name!r}")
        await create_example(engine, clock)
        await write_access_file(engine, file, address)
    finally:
        await engine.dispose()


def introduction(address: str, file: Path, mailbox: str) -> list[str]:
    return [
        "",
        f"The console is ready: open {address} (localhost, not 127.0.0.1: sign-in needs it).",
        f"Access tokens of Sam, Fei, Lee and Cora, for this demo only: {file.absolute()}",
        "Sign in with Sam's. docs/demo.md is the guide.",
        f"The replies arrive in the test mailbox: {mailbox}",
        f"Before you decide: {ONLY_APPROVE}.",
        f"HL-#{EXAMPLE_TICKET_NO} is an example that needs two people (Sam, then Fei); nothing is "
        "carried out for it.",
        "Ctrl+C stops the waiting here; the stack stays up.",
        "",
    ]


def run_with_console(
    cases: Sequence[Mapping[str, Any]],
    *,
    post: Callable[[Mapping[str, Any]], str],
    db: DemoDatabase,
    mail: Mailbox,
    out: Callable[[str], None],
    clock: datetime,
    address: str,
    mailbox: str,
    file: Path,
    database_url: str,
) -> int:
    reader = Reader(database_url)
    try:
        asyncio.run(prepare(database_url, file=file, address=address, clock=clock))
        for line in introduction(address, file, mailbox):
            out(line)
        code = run_demo(
            with_overlay(cases),
            post=post,
            db=db,
            mail=mail,
            approver=ConsoleApprover(reader, out),
            out=out,
            recent=db.recent_reply_counts,
            release=ConsoleRelease(reader, out),
            by_hand=ConsoleByHand(reader, out),
            miss_text=NOT_RECORDED,
        )
        out(f'Every "reply in Mailpit" above is one mail in the test mailbox: {mailbox}')
        return code
    except KeyboardInterrupt:
        out(f"Stopped waiting. The stack is still up at {address}; make up goes back to dev.")
        return INTERRUPTED


__all__ = [
    "EXAMPLE_TICKET_NO",
    "NOT_RECORDED",
    "ConsoleApprover",
    "ConsoleByHand",
    "ConsoleRelease",
    "create_example",
    "example_state",
    "introduction",
    "prepare",
    "run_with_console",
    "with_overlay",
    "write_access_file",
    "write_private",
]
