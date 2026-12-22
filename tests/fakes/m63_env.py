# ruff: noqa: E501, S310
"""Environment of the M6.3 tests (the send gate and SMTP). Fake models only: no model call, no
real LLM, no network except the local socket stub and, in the Mailpit tests, the dev Mailpit.

Owner rulings these tests rest on (quoted):
- change E: "Send gate: a ticket with injection_suspected never sends automatically at any
  autonomy level. The draft is held for a human, with a test."
- change A: "... an unverified sender's run has no tool results ...; such a draft is never sent
  automatically."
- rules: "replies go to the verified address only; claim before send; the auto-exec allowlist is
  empty by default."
- lead ruling: "M6.3 replaces the M6.1 interim: after M6.3 a drafted reply either sends or is
  held with a named reason that puts the ticket in human_review (clarifying questions that send
  end awaiting_customer/needs_info; a sent informational reply resolves the ticket where the
  state machine allows). No held draft leaves a ticket (triaged, None)."

THE INTERFACE THESE TESTS FIX for the implementer (m6-plan "M6.3" leaves it open; every name
below is covered by a test).

Pure policy, `agent.send_policy` (no I/O):
- `SendFacts(*, autonomy, draft_kind, action="none", injection_suspected=False,
  sender_verified=True, recipient_verified=True, escalated=False, taken_over=False,
  human_latch=False, recent_replies=0, human_rejected=False)` frozen dataclass; `autonomy` in
  L0..L3, `draft_kind` in reply | clarifying_question | decline, `action` in none |
  auto_executed | approved_executed (what executed THIS run before the reply), `recent_replies`
  = automatic replies to the recipient in the last 24 h, `human_rejected` = the reply is the
  decline after a human rejected the action.
- `decide_send(facts) -> SendDecision(send: bool, reason: str | None)`; `reason` is None iff
  `send`. `HOLD_PRECEDENCE` (the order in which a reason wins when several apply):
  taken_over, escalated, human_requested, injection_suspected, unverified_sender,
  unverified_recipient, reply_rate_limited, decline_review, autonomy_review.
  `RATE_LIMIT = 3`, `RATE_WINDOW = timedelta(hours=24)`: the (RATE_LIMIT+1)-th automatic reply to
  one recipient in the window is held, i.e. `recent_replies >= 3` holds (features/01: "3 automatic
  replies were sent ... in the last 24 hours" -> held). Autonomy: L0 holds every reply; with
  action none L1, L2, L3 send; after an auto_executed action L2 and L3 send (L0, L1 hold);
  after an approved_executed action L1, L2, L3 send (L0 holds). A `human_rejected` decline is
  never sent (`decline_review`); a decline the policy engine produced (not human_rejected) is
  informational and follows the autonomy rules. An unknown autonomy, kind or action fails closed
  (`autonomy_review`).
- `agent.human_request.is_human_request(text) -> bool`: the first non-empty line, with
  surrounding whitespace and `.!?:,;"'*` removed, equals HUMAN in any casing.
- `agent.sop.facts.document_types_of(value) -> list[str]`: the document codes named by the buyer
  fact `document_type` (one code, or several separated by commas, `and`, `&` or whitespace),
  in order, once each, unknown tokens dropped; the SOP proposes one `send_document` per code
  (features/05 L2: "BL_COPY" and "PL").

Graph (`agent.graph`): `send_gate` holds or sends by `decide_send` on facts read by code
(autonomy of the run's intent `GraphDeps.autonomy_for`, the ticket's flags and assignee under
the ticket lock, the sender and recipient verification, the outbound rows of the last 24 h:
rows of kind `reply` or `holding_reply` with status `sent` or `sending` to the recipient). A
hold marks the draft `held` (an approver's `approved` text keeps its status), writes event
`draft.held` {draft_id, reason} and EVERY hold goes to `human_review`: the ticket's review reason
is the run's own reason when it names a human-needed condition (anything except None, `needs_info`
and `reply_required`), else the hold reason; the hold reason is also `state["reply_hold"]`.
A send goes `send_gate -> send_reply -> update_ticket` and:
- claims first: an `app.outbound_messages` row kind `reply`, `draft_id`, `message_id` (the buyer
  message answered), `to_addr`, `template_version` = `draft:<version>`, status `sending`,
  `claimed_at` = the run clock, COMMITTED before `OutboundMail.send` is called; a partial unique
  index on `draft_id` where kind = 'reply' (migration 0010, name
  `uq_outbound_messages_reply_draft`) makes a draft claimable once;
- sends `OutboundEmail(to=<the verified contact's address, lower case>, subject=<draft subject,
  "[HL-#n] ...">, body_text=<the draft body: AI disclosure and the HUMAN instruction>,
  in_reply_to=<the buyer message's Message-ID>, references=<its References + its Message-ID>,
  ticket_id=...)`; never the Reply-To of the message;
- on success: row `sent` (`sent_at` = run clock), an `app.messages` row direction `outbound`
  (message_id = what `send` returned, ticket, `to_addrs` [recipient], subject, body_text,
  `in_reply_to`, `references`) so the buyer's answer threads onto the ticket, event
  `reply.sent` {draft_id, outbound_id, message_id} (actor `system`), the ticket becomes
  `resolved` (through `in_progress` where needed) for a reply and a decline,
  `awaiting_customer` / `needs_info` for a clarifying question; a human-owned or escalated
  ticket never auto-resolves;
- on a failing send (`Exception`): row `failed`, event `reply.failed` {draft_id, outbound_id,
  reason: <exception class name>}, the draft is held (`draft.held` reason `send_failed`), the
  ticket goes to `human_review` / `send_failed`; never retried automatically;
- a re-run of the same message: a row `sent` -> nothing is sent again and the run completes as
  after a send; a row `sending` (a crash between claim and send, or after the send) -> nothing
  is sent again, the ticket gets flag `reply_uncertain` and event `message.reply_uncertain`
  {draft_id, outbound_id} once, review reason `reply_uncertain`.
`update_ticket` is not reached by a hold other than through `human_review` (so no held draft
leaves a ticket `triaged` with no reason).
The HUMAN latch: a message of a verified contact of the ticket's buyer for which
`is_human_request(<working text>)` holds is not drafted, not answered and not classified by a
model: the ticket gets the flag `human_requested`, status `human_review`, reason `human_requested`,
one notification (recipient `pool:specialist`, kind `human_requested`, the ticket) and event
`ticket.human_requested` {pool: "specialist"} (actor `system`). `assignee_id` stays NULL: the
worker role may not write it (tests/integration/test_m54a_roles_pg.py
WORKER_TICKET_UPDATE_FORBIDDEN), so "assigned to the specialist queue" is the notification to the
pool plus the review reason; `common.tickets.actionable.NOT_ACTIONABLE_FLAGS` gains
`human_requested`, so later messages on the ticket get no reply from the agent. Migration 0010
(revision "0010", down 0009): the partial unique index on `outbound_messages(draft_id)` where
kind = 'reply', and `notifications.kind` accepts `human_requested`; no new column, no grant.

SMTP adapter, `agent.outbound_smtp.SmtpOutboundMail(host, port, from_addr, *, timeout=10.0)`:
`OutboundMail`; stdlib `smtplib` run in `asyncio.to_thread`; headers From, To, Subject,
Message-ID (`<hex@domain of from_addr>`, returned by `send`), Date, In-Reply-To, References
(= `references` joined by a space, else the In-Reply-To), `Content-Type` text/plain utf-8; the
envelope recipient is `email.to` only; CR/LF in a header value never makes a header; a refusal,
a dropped connection or a timeout raises `agent.outbound.OutboundFailed` (a `HarborlineError`,
details {ticket_id, cause: <exception class name>}, never the body or an address).
`agent.outbound.OutboundEmail.references: tuple[str, ...] = ()` is new; the SLA holding reply
(`worker.sla`) sets it to (in_reply_to,).
Settings (`common.config.Settings`): `smtp_host: str | None = None`, `smtp_port: int = 1025`,
`smtp_from: str = "support@harborline.example"` (SMTP_HOST, SMTP_PORT, SMTP_FROM);
`worker.main.build_outbound(settings) -> OutboundMail` is `SmtpOutboundMail` when `smtp_host` is
set and `RefusingOutboundMail` otherwise (fail closed); `on_startup` uses it for the one outbound
port of the process (graph and SLA cron). Compose: the worker gets SMTP_HOST mailpit, SMTP_PORT
1025 and SMTP_FROM; `.env.example` has SMTP_HOST and SMTP_PORT (host side) and a commented
`# SMTP_FROM=` line.
"""

from __future__ import annotations

import asyncio
import email
import email.policy
import json
import os
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import text

from fakes.intake_env import IntakeEnv
from fakes.outbound import RecordingOutboundMail

REPO = Path(__file__).resolve().parents[2]
SENDER = "anna.berg@nordhavn.example"
BUYER = "B-10421"
FROM_ADDR = "support@harborline.example"


# --- the recording port with faults -----------------------------------------------------------------
class Died(BaseException):
    """The worker process dying around the send (a BaseException: nothing may swallow it)."""


class ProbingOutbound(RecordingOutboundMail):
    """The recording port; `before` is awaited when `send` is called (a probe of what is already
    stored), `die_before` / `die_after` kill the process around the send, `error` makes the send
    fail like a refusing mail server."""

    def __init__(self) -> None:
        super().__init__()
        self.before: Callable[[Any], Awaitable[None]] | None = None
        self.die_before = False
        self.die_after = False
        self.error: Exception | None = None

    async def send(self, email: Any) -> str:
        if self.before is not None:
            await self.before(email)
        if self.die_before:
            raise Died("before the send")
        if self.error is not None:
            raise self.error
        message_id = await super().send(email)
        if self.die_after:
            raise Died("after the send")
        return message_id


# --- a local SMTP server (aiosmtpd is not a dependency) -------------------------------------------
@dataclass
class Received:
    mail_from: str
    rcpt_to: list[str]
    data: bytes

    def message(self) -> Any:
        return email.message_from_bytes(self.data, policy=email.policy.default)


@dataclass
class FakeSmtpServer:
    """One-thread-per-connection SMTP server on 127.0.0.1 (random port). `fail` makes a stage
    misbehave: "rcpt" answers 550, "data" answers 554, "drop" closes the connection after DATA
    without answering, "hang" never answers the greeting."""

    fail: str | None = None
    received: list[Received] = field(default_factory=list[Received])
    commands: list[str] = field(default_factory=list[str])
    port: int = 0
    _sock: socket.socket | None = None
    _stop: threading.Event = field(default_factory=threading.Event)

    def start(self) -> FakeSmtpServer:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(8)
        sock.settimeout(0.2)
        self._sock, self.port = sock, sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            self._sock.close()

    def __enter__(self) -> FakeSmtpServer:
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    def _accept(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        conn.settimeout(5)
        reader = conn.makefile("rb")
        send = lambda line: conn.sendall(line.encode() + b"\r\n")  # noqa: E731
        try:
            if self.fail == "hang":
                self._stop.wait(30)
                return
            send("220 fake.example ESMTP")
            mail_from, rcpt = "", []
            while True:
                raw = reader.readline()
                if not raw:
                    return
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                verb = line.split(" ", 1)[0].upper()
                self.commands.append(verb)
                if verb in {"EHLO", "HELO"}:
                    send("250-fake.example")
                    send("250 8BITMIME")
                elif verb == "MAIL":
                    mail_from, rcpt = line.split(":", 1)[1].strip().split()[0].strip("<>"), []
                    send("250 ok")
                elif verb == "RCPT":
                    if self.fail == "rcpt":
                        send("550 no such user")
                    else:
                        rcpt.append(line.split(":", 1)[1].strip().strip("<>"))
                        send("250 ok")
                elif verb == "DATA":
                    send("354 go ahead")
                    chunks: list[bytes] = []
                    while True:
                        part = reader.readline()
                        if part in (b".\r\n", b""):
                            break
                        chunks.append(part[1:] if part.startswith(b"..") else part)
                    if self.fail == "drop":
                        return
                    if self.fail == "data":
                        send("554 transaction failed")
                        continue
                    self.received.append(Received(mail_from, list(rcpt), b"".join(chunks)))
                    send("250 queued")
                elif verb == "QUIT":
                    send("221 bye")
                    return
                elif verb in {"RSET", "NOOP"}:
                    send("250 ok")
                else:
                    send("502 not implemented")
        except OSError:
            return
        finally:
            conn.close()


# --- the dev Mailpit (part of `make up`) ---------------------------------------------------------------
class MailpitDown(AssertionError):
    pass


@dataclass
class Mailpit:
    """Mailpit v1.34.1 API: /api/v1/search, /api/v1/message/{id}[/headers|/raw]. Messages are
    found and removed by a unique query (a ticket reference), never by wiping the inbox."""

    base: str

    @classmethod
    def from_env(cls) -> Mailpit:
        host = os.environ.get("MAILPIT_HOST", "127.0.0.1")
        port = os.environ.get("MAILPIT_UI_PORT", "18025")
        return cls(f"http://{host}:{port}")

    def _call(self, path: str, method: str = "GET") -> Any:
        req = urllib.request.Request(self.base + path, method=method)
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = resp.read()
        return json.loads(body) if body.startswith((b"{", b"[")) else body

    def require_up(self) -> Mailpit:
        try:
            self._call("/api/v1/info")
        except (OSError, urllib.error.URLError) as err:
            raise MailpitDown(
                f"Mailpit is not reachable at {self.base} ({type(err).__name__}): it is part of"
                " `make up` / `make up-lite`; start it before running these tests (they never skip)"
            ) from err
        return self

    def search(self, query: str) -> list[dict[str, Any]]:
        found = self._call("/api/v1/search?query=" + urllib.parse.quote(query))
        return list(found["messages"])

    def message(self, message_id: str) -> dict[str, Any]:
        return dict(self._call(f"/api/v1/message/{message_id}"))

    def headers(self, message_id: str) -> dict[str, list[str]]:
        return dict(self._call(f"/api/v1/message/{message_id}/headers"))

    def delete(self, query: str) -> None:
        self._call("/api/v1/search?query=" + urllib.parse.quote(query), method="DELETE")

    def of_ticket(self, ref: str) -> list[dict[str, Any]]:
        """Every message whose subject carries the ticket reference, e.g. `HL-#100231`."""
        return self.search(f'subject:"{ref}"')


def unique_ref() -> str:
    """A ticket-like reference no real ticket has (messages sent by a test are found by it)."""
    return f"HL-#9{uuid.uuid4().int % 10**8:08d}"


# --- reading and arranging rows of a run (the intake env's rolled-back connection) ---------------------
async def rows(env: IntakeEnv, sql: str, **params: Any) -> list[dict[str, Any]]:
    async with env.factory() as s:
        return [dict(r._mapping) for r in await s.execute(text(sql), params)]


async def reply_rows(env: IntakeEnv, ticket_id: Any) -> list[dict[str, Any]]:
    return await rows(
        env,
        "SELECT * FROM app.outbound_messages WHERE ticket_id = :t AND kind = 'reply'"
        " ORDER BY created_at, id",
        t=ticket_id,
    )


async def outbound_messages_of(env: IntakeEnv, ticket_id: Any) -> list[dict[str, Any]]:
    """The `app.messages` rows of direction outbound: what the buyer's answer threads onto."""
    return await rows(
        env,
        "SELECT * FROM app.messages WHERE ticket_id = :t AND direction = 'outbound'"
        " ORDER BY received_at, id",
        t=ticket_id,
    )


async def events_of_type(env: IntakeEnv, ticket_id: Any, type_: str) -> list[dict[str, Any]]:
    return await rows(
        env,
        "SELECT type, actor, payload FROM app.ticket_events WHERE ticket_id = :t AND type = :y"
        " ORDER BY id",
        t=ticket_id,
        y=type_,
    )


async def ticket_row(env: IntakeEnv, ticket_id: Any) -> dict[str, Any]:
    (row,) = await rows(env, "SELECT * FROM app.tickets WHERE id = :t", t=uuid.UUID(str(ticket_id)))
    return row


async def update_ticket_row(env: IntakeEnv, ticket_id: Any, **columns: Any) -> None:
    """Owner-side change of a ticket (what a human or an earlier run did): `flags` as a list."""
    sets: list[str] = []
    params: dict[str, Any] = {"t": uuid.UUID(str(ticket_id))}
    for key, value in columns.items():
        if key == "flags":
            sets.append("flags = CAST(:flags AS jsonb)")
            params["flags"] = json.dumps(value)
        else:
            sets.append(f"{key} = :{key}")
            params[key] = value
    async with env.factory() as s:
        await s.execute(text(f"UPDATE app.tickets SET {', '.join(sets)} WHERE id = :t"), params)  # noqa: S608
        await s.commit()


async def seed_automatic_replies(
    env: IntakeEnv,
    to_addr: str,
    n: int,
    *,
    hours_ago: float = 1.0,
    status: str = "sent",
    base: datetime | None = None,
) -> None:
    """`n` automatic replies to `to_addr`, each on a ticket of its own, `hours_ago` before the
    run clock: holding-reply rows (the only kind M5 wrote), `sent_at` = `claimed_at`."""
    when = (base or env.now) - timedelta(hours=hours_ago)  # `base`: a wall clock instead
    for _ in range(n):
        ticket = await env.add_ticket(status="resolved", buyer_id=BUYER)
        message = await env.add_outbound(ticket, f"<seed-{uuid.uuid4().hex}@harborline.example>")
        async with env.factory() as s:
            await s.execute(
                text(
                    "INSERT INTO app.outbound_messages (ticket_id, message_id, kind,"
                    " template_version, to_addr, status, claimed_at, sent_at)"
                    " VALUES (:t, :m, 'holding_reply', 'v1', :to, :st, :at, :sent)"
                ),
                {
                    "t": ticket.id,
                    "m": message.id,
                    "to": to_addr,
                    "st": status,
                    "at": when,
                    "sent": when if status == "sent" else None,
                },
            )
            await s.commit()


class Late:
    """`Late("agent.send_policy").decide_send`: the module is imported when an attribute is first
    used, so a module that does not exist yet fails the test that needs it, with that name, and
    not the collection of the whole file."""

    def __init__(self, module: str) -> None:
        self._module = module

    def __getattr__(self, name: str) -> Any:
        import importlib

        return getattr(importlib.import_module(self._module), name)


def run_sync(coro: Awaitable[Any]) -> Any:
    return asyncio.new_event_loop().run_until_complete(coro)


# --- a drafter that stops being allowed to act mid-run ------------------------------------------------
def hooked_drafter(on_draft: Callable[[], Awaitable[None]]) -> Any:
    """A reasoning model (the shared `AutoGatherModel`) that awaits `on_draft` when the drafter
    is called: what happens to the ticket while the reply is being written."""
    from pydantic import Field

    from fakes import m61_env
    from fakes.sop_env import AutoGatherModel

    class HookedDrafter(AutoGatherModel):
        on_draft: Any = Field(default=None, exclude=True)

        async def _agenerate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
            if self.on_draft is not None and m61_env.is_draft_call(messages):
                await self.on_draft()
            return await super()._agenerate(messages, *args, **kwargs)

    return HookedDrafter(responses=[], on_draft=on_draft)


# --- the World (real commits, separate connections): claim before send, crashes, approvals -------------------
def executed_answer(ctx: Any) -> dict[str, Any]:
    """A drafter that writes from what was executed: the amount of the `[executed:...]` block."""
    import re

    from fakes.m61_env import commitment, draft_payload, paragraph

    block = ctx.text.split("[executed:", 1)[1] if ctx.executed else ""
    found = re.search(r"amount_minor\W+(\d+)", block)
    minor = int(found.group(1)) if found else None
    shown = f"EUR {minor // 100:,}.{minor % 100:02d}" if minor is not None else "EUR ?"
    return draft_payload(
        [
            paragraph(s, f"We have issued a credit note of {shown} for the damaged goods.")
            for s in (ctx.subtasks or ("damage_claim",))
        ],
        commitments=[commitment("credit_note", minor, "EUR")] if minor is not None else [],
    )


async def owner_rows(world: Any, sql: str, **params: Any) -> list[dict[str, Any]]:
    async with world.api.owner.connect() as c:
        return [dict(r._mapping) for r in await c.execute(text(sql), params)]


async def order_status_mail(
    world: Any, *, holder: str = "W1", outbound: Any = None, wall_clock: Any = None
) -> Any:
    """A fresh order-status mail of Anna Berg and a worker ready to run it (intent
    order_status, gathers `get_order`); returns (ids, worker)."""
    from fakes.sop_env import FINISH, SopScriptModel, call, classification_for

    ids = await world.durable.deliver_mail()
    world.tickets.append(uuid.UUID(ids["ticket_id"]))
    world.messages.append(uuid.UUID(ids["message_id"]))
    model = SopScriptModel(
        responses=[],
        classification=classification_for("order_status"),
        script=[call("get_order", ref="NH-4471"), FINISH],
        extract_facts={},
    )
    worker = await world.worker(holder, model=model, outbound=outbound, wall_clock=wall_clock)
    return ids, worker


def issue_documents(world: Any, kinds: Any, so_no: str = "SO-2026-01842") -> None:
    """The fake ERP of a World gets the issued documents `kinds` on `so_no` (the seed has only
    the commercial invoice): what features/05's Background says."""
    from datetime import UTC, datetime

    from erp_gateway.fake import _Document  # pyright: ignore[reportPrivateUsage]

    order = world.mcp.erp._orders[so_no]  # pyright: ignore[reportPrivateUsage]
    have = {d.doc_type for d in order.documents}
    for kind in kinds:
        if kind not in have:
            order.documents.append(
                _Document(
                    f"DOC-1842-{kind}",
                    kind,
                    f"{kind}-2026-01842",
                    datetime(2026, 11, 19, 9, 0, tzinfo=UTC),
                )
            )


def tool_arguments(call: Any) -> dict[str, Any]:
    return dict(call.arguments)


def sent_mail(env: Any) -> list[Any]:
    """The emails the env's recording outbound port took (the port exists once `process` ran)."""
    assert env.outbound is not None, "no run has happened yet"
    return list(env.outbound.sent)
