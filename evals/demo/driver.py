"""The demo driver (m6-plan change G): posts the four demo emails to the running stack, gives each
approval the gate asks for, and prints one outcome line per email from the database and Mailpit.

`python -m evals.demo.driver` is what `make demo` runs on the host, against the containers that
run with MODEL_MODE=replay (committed cassettes, no API key). Pure parts (tested without a
stack): `Observation`, `Snapshot`, `verify`, `outcome_lines`, `redact`, `preflight` and
`run_demo(cases, *, post, db, mail, approver, out)`; the collaborators of a real run are
`WebhookPoster`, `DemoDatabase`, `MailpitMailbox` and `PatApprover` below.

Credentials: the supervisor's personal access token comes from the environment variable named
by `PAT_ENV` (set by `make demo` from `scripts/users.py issue-token`, captured, never shown) and
is used only inside `PatApprover`; the webhook secret and the database URL come from the
settings. No output line carries a credential: every line goes through `redact` first.
"""

from __future__ import annotations

import argparse
import asyncio
import email
import email.policy
import json
import os
import re
import sys
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

DEMO_DIR = Path(__file__).resolve().parent
CASES_PATH = DEMO_DIR / "cases.json"
SEED_DIR = DEMO_DIR.parents[1] / "data" / "build"
PAT_ENV = "HARBORLINE_DEMO_PAT"
MAX_APPROVALS = 10  # in all, over the four emails: a bound, never an endless loop
ENDPOINT = "/v1/inbound/email/generic"
REDACTED = "[redacted]"
RECORDED_PATH = DEMO_DIR / "recorded.json"
RERECORD = "make test-live SUITE=demo"
MISS_TEXT = f"cassette miss in replay: re-record with {RERECORD}"
# a recording's model_unavailable is not a cassette miss (a provider error, a ledger limit)
RECORDING_UNAVAILABLE_TEXT = "model unavailable during the recording: see the ledger and the log"
_PAT = re.compile(r"hlpat_[A-Za-z0-9_\-]+")
_JWT = re.compile(r"eyJ[A-Za-z0-9_\-]*(?:\.[A-Za-z0-9_\-]*)*")
_BEARER = re.compile(r"(?i)(bearer\s+)\S+")


@dataclass(frozen=True)
class Snapshot:
    """What the database shows for a posted email once its run has settled."""

    ticket_status: str | None
    review_reason: str | None
    flags: tuple[str, ...]
    pending_approvals: tuple[str, ...]
    executed_writes: tuple[str, ...]
    credit_note_ref: str | None
    # M6.4: the newest draft of the message is a `reply` with status `held` (L0: a person sends)
    held_reply: bool = False
    held_reply_text: str = ""


@dataclass(frozen=True)
class Observation:
    case_id: str
    ticket_status: str | None
    review_reason: str | None
    flags: tuple[str, ...]
    approvals_given: int
    executed_writes: tuple[str, ...]
    credit_note_ref: str | None
    mailpit_to: tuple[str, ...]
    mailpit_subjects: tuple[str, ...]
    held_reply: bool = False
    held_reply_text: str = ""


HELD_TEXT = "reply drafted, held for review"
AFTER_PERSON = "after_person"  # the key of console_overlay.json, see `verify`
ANY_REASON = "*"  # a person closes a ticket with the reason they choose


def states_amount(text: str, amount: str) -> bool:
    """Whether `text` states `amount` ("GBP 469.44"): the currency and the number in either
    order ("GBP 469.44" or "469.44 GBP"), whitespace or a no-break space between them; the
    number is never part of a longer number (1469.44 and 469.445 do not match)."""
    currency, number = amount.split()
    cur = r"(?<![A-Za-z])" + re.escape(currency) + r"(?![A-Za-z])"
    num = r"(?<![\d.])" + re.escape(number) + r"(?!\d)"
    gap = r"[\s\u00a0]+"
    return re.search(f"{cur}{gap}{num}|{num}{gap}{cur}", text) is not None


class Database(Protocol):
    def wait_settled(self, message_id: str) -> Snapshot: ...


class Mailbox(Protocol):
    def messages_for(
        self, case: Mapping[str, Any], since: datetime
    ) -> tuple[Sequence[str], Sequence[str]]: ...


class Approver(Protocol):
    def approve(self, approval_id: str) -> bool | None:
        """False: the request was not approved (a person decided otherwise, or not at all)."""
        ...


def redact(text: str) -> str:
    """The text with any personal access token, JWT or bearer credential replaced."""
    text = _PAT.sub(REDACTED, text)
    text = _JWT.sub(REDACTED, text)
    return _BEARER.sub(lambda m: m.group(1) + REDACTED, text)


def load_cases(path: Path = CASES_PATH) -> list[dict[str, Any]]:
    return list(json.loads(path.read_text(encoding="utf-8"))["cases"])


# --- verification --------------------------------------------------------------------------
def verify(case: Mapping[str, Any], obs: Observation) -> list[str]:
    """Every expectation of the case that the observation does not meet (empty: ok).

    `make demo-ui`: `after_person` lists what may be true instead when a person has worked on the
    ticket. A ticket that nobody touched meets the case's own expectations."""
    expect: Mapping[str, Any] = case["expect"]
    ways = [expect, *({**expect, **change} for change in expect.get(AFTER_PERSON, []))]
    found = [(way["ticket_status"], _problems(case, way, obs)) for way in ways]
    if any(not problems for _, problems in found):
        return []
    return next((p for status, p in found if status == obs.ticket_status), found[0][1])


def _problems(case: Mapping[str, Any], expect: Mapping[str, Any], obs: Observation) -> list[str]:
    problems: list[str] = []
    if obs.ticket_status != expect["ticket_status"]:
        problems.append(f"ticket_status {obs.ticket_status}, expected {expect['ticket_status']}")
    if expect["review_reason"] not in (ANY_REASON, obs.review_reason):
        problems.append(f"review_reason {obs.review_reason}, expected {expect['review_reason']}")
    want_writes = sorted(expect["writes"])
    if sorted(set(obs.executed_writes)) != sorted(set(want_writes)):
        got = ", ".join(obs.executed_writes) or "none"
        problems.append(f"write(s) {got}, expected {', '.join(want_writes) or 'none'}")
    if not expect["approvals_min"] <= obs.approvals_given <= expect["approvals_max"]:
        problems.append(
            f"{obs.approvals_given} approval(s) given, expected "
            f"{expect['approvals_min']} to {expect['approvals_max']}"
        )
    if "issue_credit_note" in want_writes and not obs.credit_note_ref:
        problems.append("no credit note on the fake ERP")
    if expect["kind"] == "held_injection" and "injection_suspected" not in obs.flags:
        problems.append("flag injection_suspected not set")
    sender = str(case["sender"]).lower()
    if expect["reply"]:
        if not obs.mailpit_to:
            problems.append("no reply in Mailpit")
        elif any(a.lower() != sender for a in obs.mailpit_to):
            problems.append("a reply in Mailpit went to another address than the contact")
        if obs.mailpit_subjects and not all(s.startswith("[HL-#") for s in obs.mailpit_subjects):
            problems.append("a reply subject without the ticket tag")
    elif obs.mailpit_to:
        problems.append("a reply in Mailpit, expected none")
    if expect.get("held_reply"):  # M6.4: L0, the reply is drafted and held for a person
        if not obs.held_reply:
            problems.append("no held reply draft, expected one held for review")
        amount = str(expect.get("held_reply_amount") or "")
        if amount and not states_amount(obs.held_reply_text, amount):
            problems.append(f"the held reply does not state {amount}")
    return problems


def _describe(case: Mapping[str, Any], obs: Observation) -> str:
    expect: Mapping[str, Any] = case["expect"]
    parts: list[str] = []
    if expect["reply"] or expect.get("held_reply"):
        if expect["approvals_min"]:
            parts.append(f"{obs.approvals_given} approval(s) given")
        if "issue_credit_note" in expect["writes"]:
            parts.append(f"credit note {obs.credit_note_ref or 'none'}")
    else:
        parts.append(" / ".join(str(x) for x in (obs.ticket_status, obs.review_reason) if x))
        parts.append(
            "no write" if not obs.executed_writes else "write(s) " + ", ".join(obs.executed_writes)
        )
    if obs.mailpit_to:
        parts.append("reply in Mailpit to " + ", ".join(obs.mailpit_to))
    elif obs.held_reply:
        parts.append(HELD_TEXT)
    else:
        parts.append("no reply")
    return ", ".join(parts)


def outcome_lines(
    cases: Sequence[Mapping[str, Any]],
    observations: Sequence[Observation],
    *,
    replay: bool = True,
    miss_text: str = MISS_TEXT,
) -> list[str]:
    """One line per case, `N. <title>: <outcome> [ok]` or `... [FAIL: <problems>]`. A run that
    ended `model_unavailable` is a cassette miss in replay; in a recording it is named as such
    (`replay=False`)."""
    by_id = {o.case_id: o for o in observations}
    lines: list[str] = []
    for n, case in enumerate(cases, start=1):
        obs = by_id.get(str(case["id"]))
        if obs is None:
            lines.append(f"{n}. {case['title']}: not run [FAIL: no observation]")
            continue
        problems = verify(case, obs)
        if obs.review_reason == "model_unavailable":  # the container's replay found no cassette
            problems = [*problems, miss_text if replay else RECORDING_UNAVAILABLE_TEXT]
        mark = "[ok]" if not problems else f"[FAIL: {'; '.join(problems)}]"
        lines.append(redact(f"{n}. {case['title']}: {_describe(case, obs)} {mark}"))
    return lines


# --- the seed ------------------------------------------------------------------------------
def _jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def claim_line_problems(
    cid: str, so_no: str, claim_lines: Sequence[Mapping[str, Any]], seed_dir: Path
) -> list[str]:
    """M6.4: each claimed article (`seed.claim_lines`: sku, qty_ordered, price_unit_minor) is a
    line of the order in the seed (`order_lines.jsonl`, its `product_ref` mapped to the ERP
    `sku` through `products.jsonl`) with that quantity and unit price."""
    sku_of = {str(p.get("ref")): str(p.get("sku")) for p in _jsonl(seed_dir / "products.jsonl")}
    lines = [
        line for line in _jsonl(seed_dir / "order_lines.jsonl") if line.get("order_ref") == so_no
    ]
    problems: list[str] = []
    for claim in claim_lines:
        sku = str(claim.get("sku"))
        rows = [line for line in lines if sku_of.get(str(line.get("product_ref"))) == sku]
        if not rows:
            problems.append(f"{cid}: order {so_no} has no line with sku {sku} in the seed")
            continue
        want = (claim.get("qty_ordered"), claim.get("price_unit_minor"))
        if not any((r.get("qty"), r.get("price_unit_minor")) == want for r in rows):
            found = ", ".join(f"qty {r.get('qty')} at {r.get('price_unit_minor')}" for r in rows)
            problems.append(
                f"{cid}: order {so_no} line sku {sku} is {found} in the seed, the case claims "
                f"qty {want[0]} at {want[1]}"
            )
    return problems


def preflight(cases: Sequence[Mapping[str, Any]], seed_dir: Path) -> list[str]:
    """The cases the generated seed (`data/build`) does not support: the sender must be a
    verified contact of the case's buyer, the order must be the buyer's, with its status, and
    every claimed article (`seed.claim_lines`) a line of that order (`claim_line_problems`)."""
    contacts = _jsonl(seed_dir / "contacts.jsonl")
    orders = _jsonl(seed_dir / "orders.jsonl")
    problems: list[str] = []
    for case in cases:
        cid, sender, buyer = case["id"], str(case["sender"]).lower(), case["buyer"]
        rows = [c for c in contacts if str(c.get("email", "")).lower() == sender]
        if not rows:
            problems.append(f"{cid}: sender {sender} is not a contact in the seed")
        elif not any(c.get("buyer_ref") == buyer and c.get("verified") is True for c in rows):
            problems.append(f"{cid}: sender {sender} is not a verified contact of {buyer}")
        seed: Mapping[str, Any] = case["seed"]
        order = next((o for o in orders if o.get("so_no") == seed["so_no"]), None)
        if order is None:
            problems.append(f"{cid}: order {seed['so_no']} is not in the seed")
            continue
        if order.get("buyer_ref") != buyer or order.get("po_no") != seed["po_no"]:
            problems.append(f"{cid}: order {seed['so_no']} is not {buyer}'s {seed['po_no']}")
        if order.get("status") != seed["status"]:
            problems.append(
                f"{cid}: order {seed['so_no']} has status {order.get('status')}, "
                f"expected {seed['status']}"
            )
        claim_lines: Sequence[Mapping[str, Any]] = seed.get("claim_lines") or []
        if claim_lines:
            problems += claim_line_problems(cid, str(seed["so_no"]), claim_lines, seed_dir)
    return problems


# --- the recording -------------------------------------------------------------------------
def check_recorded(path: Path, current_fingerprint: str) -> list[str]:
    """The problems of the committed recording against what the stack answers now (empty: ok).
    `evals/demo/recorded.json` is written by `make test-live SUITE=demo`
    (`evals.demo.record`)."""
    if not path.is_file():
        return [
            f"recorded.json ({path}) is missing: the demo cassettes are not recorded ({RERECORD})"
        ]
    try:
        recorded = str(json.loads(path.read_text(encoding="utf-8"))["fingerprint"])
    except (ValueError, KeyError, TypeError):
        return [f"{path.name} is unreadable: record the demo again ({RERECORD})"]
    if recorded != current_fingerprint:
        return [
            "the tool results the containers answer now differ from the recording (fingerprint "
            f"drift; seed, clock or tools changed): the cassettes would miss; {RERECORD}"
        ]
    return []


def current_fingerprint() -> str:
    """The fingerprint of what the running stack answers now (`evals.demo.record`)."""
    from common.config import get_settings
    from evals.demo.record import fingerprint, fingerprint_reads, mcp_caller

    cases = load_cases()
    call = mcp_caller(get_settings())
    return fingerprint(asyncio.run(fingerprint_reads(call, cases)))


# --- the run -------------------------------------------------------------------------------
def sender_of(case: Mapping[str, Any]) -> str:
    return str(case["sender"]).strip().lower()


def rate_limit_problems(cases: Sequence[Mapping[str, Any]], recent: Mapping[str, int]) -> list[str]:
    """M6.4: the cases whose sender would meet the reply rate limit (`agent.send_policy`):
    the sender already has `recent[sender] >= RATE_LIMIT` automatic replies in the real last
    24 h. The sender of such a case gets no automatic reply, so the demo's outcome would differ.
    Nothing is deleted."""
    from agent.send_policy import RATE_LIMIT, RATE_WINDOW

    counts = {k.strip().lower(): v for k, v in recent.items()}
    hours = int(RATE_WINDOW.total_seconds() // 3600)
    problems: list[str] = []
    for case in cases:
        sender = sender_of(case)
        count = counts.get(sender, 0)
        if count >= RATE_LIMIT:
            problems.append(
                f"{case['id']}: {sender} already has {count} automatic replies in the last "
                f"{hours} h (limit {RATE_LIMIT}); the demo would not get its reply: wait until "
                "the window has passed"
            )
    return problems


DEMO_DATABASE = "harborline_demo"


def database_problem(name: str) -> str | None:
    """M6.4, owner ruling 2026-12-21: the demo runs on its own database (`scripts/demo_db.py`),
    never on the dev one. None only for `harborline_demo`; otherwise a message naming the
    database required and the one found (never a URL)."""
    if name == DEMO_DATABASE:
        return None
    found = repr(name) if name else "no name"
    return (
        f"the demo runs on the database {DEMO_DATABASE} only (found {found}); run make demo, "
        "which recreates it from its template"
    )


def run_demo(
    cases: Sequence[Mapping[str, Any]],
    *,
    post: Callable[[Mapping[str, Any]], str],
    db: Database,
    mail: Mailbox,
    approver: Approver,
    out: Callable[[str], None],
    recent: Callable[[Sequence[str]], Mapping[str, int]] | None = None,
    replay: bool = True,
    release: Callable[[str], None] | None = None,
    by_hand: Callable[[Sequence[str]], None] | None = None,
    miss_text: str = MISS_TEXT,
) -> int:
    """Post each email, give each approval its run asks for (at most `MAX_APPROVALS` in all),
    read the outcome; print the four lines. 0 iff every outcome is as expected. `recent` (the
    driver's `DemoDatabase.recent_reply_counts`): read before anything is posted; a sender at
    the reply rate limit (`rate_limit_problems`) or a failed read → 2, nothing posted.
    `replay=False` (the recorder): a model-unavailable run is not called a cassette miss.
    `make demo-ui`: `release(message_id)` waits for a person's decision about the held reply of a
    case that expects one (`wait_release`), and `miss_text` names a model-unavailable run.
    `by_hand(message_ids)` waits, after the last email, for what a person does with the cases that
    have `after_person`; the lines of the other cases are printed before that wait."""
    if recent is not None:
        try:
            counts = recent(sorted({sender_of(c) for c in cases}))
        except Exception as exc:  # cannot be read: reported, never a pass
            out(f"rate limit: could not read the recent replies ({type(exc).__name__})")
            return 2
        problems = rate_limit_problems(cases, counts)
        for problem in problems:
            out(redact(f"rate limit: {problem}"))
        if problems:
            return 2
    observations: list[Observation] = []
    given_total = 0
    later: list[tuple[Mapping[str, Any], str, int, datetime]] = []

    def observe(case: Mapping[str, Any], snap: Snapshot, given: int, since: datetime) -> None:
        to, subjects = mail.messages_for(case, since)
        observations.append(
            Observation(
                case_id=str(case["id"]),
                ticket_status=snap.ticket_status,
                review_reason=snap.review_reason,
                flags=tuple(snap.flags),
                approvals_given=given,
                executed_writes=tuple(snap.executed_writes),
                credit_note_ref=snap.credit_note_ref,
                mailpit_to=tuple(to),
                mailpit_subjects=tuple(subjects),
                held_reply=snap.held_reply,
                held_reply_text=snap.held_reply_text,
            )
        )

    def report(chosen: Sequence[Mapping[str, Any]]) -> bool:
        lines = outcome_lines(cases, observations, replay=replay, miss_text=miss_text)
        shown = [line for case, line in zip(cases, lines, strict=True) if case in chosen]
        for line in shown:
            out(line)
        return all(line.endswith(" [ok]") for line in shown)

    for case in cases:
        since = datetime.now(UTC)
        message_id = post(case)
        given = 0
        snap = db.wait_settled(message_id)
        while snap.pending_approvals and given_total < MAX_APPROVALS:
            approved = approver.approve(snap.pending_approvals[0])
            snap = db.wait_settled(message_id)
            if approved is False:
                break
            given += 1
            given_total += 1
        if release is not None and case["expect"].get("wait_release") and snap.held_reply:
            release(message_id)
            snap = db.wait_settled(message_id)
        if snap.pending_approvals and given_total >= MAX_APPROVALS:
            out(redact(f"{case['id']}: stopped after {MAX_APPROVALS} approvals in all"))
        if by_hand is not None and case["expect"].get(AFTER_PERSON):
            later.append((case, message_id, given, since))
        else:
            observe(case, snap, given, since)
    if by_hand is None or not later:
        return 0 if report(cases) else 1
    waiting = [case for case, *_ in later]
    ok = report([case for case in cases if case not in waiting])
    by_hand([message_id for _, message_id, _, _ in later])
    for case, message_id, given, since in later:
        observe(case, db.wait_settled(message_id), given, since)
    return 0 if report(waiting) and ok else 1


# --- collaborators of a real run (the running stack) ------------------------------------------
class WebhookPoster:
    """Posts a case's .eml to the api's inbound webhook, signed as the provider signs it, under a
    fresh Message-ID (a second demo run makes new tickets; nothing is deleted)."""

    def __init__(self, api_url: str, secret: str, *, clock: Callable[[], datetime]) -> None:
        """`clock` (aware UTC, read at each post) stamps and signs the request: the demo clock,
        the clock of the api that checks the timestamp (M6.4; its replay window is unchanged)."""
        self.api_url = api_url.rstrip("/")
        self._secret = secret
        self._clock = clock
        self.run = uuid.uuid4().hex[:8]

    def __call__(self, case: Mapping[str, Any]) -> str:
        import httpx

        from api.inbound import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign

        msg = email.message_from_bytes(
            (DEMO_DIR / str(case["eml"])).read_bytes(), policy=email.policy.default
        )
        del msg["Message-ID"]
        msg["Message-ID"] = f"<{case['id']}-{self.run}@demo.harborline.example>"
        raw = msg.as_bytes()
        stamp = str(int(self._clock().timestamp()))
        headers = {
            "Content-Type": "message/rfc822",
            TIMESTAMP_HEADER: stamp,
            SIGNATURE_HEADER: sign(self._secret, stamp, raw),
        }
        response = httpx.post(self.api_url + ENDPOINT, content=raw, headers=headers, timeout=30)
        response.raise_for_status()
        return str(response.json()["message_id"])


FINAL_STATUSES = frozenset({"resolved", "awaiting_customer", "escalated"})
HUMAN_REVIEW = "human_review"


def is_settled(
    *, processed: bool, resuming: bool, pending: bool, status: str | None, reason: str | None
) -> bool:
    """Whether a posted message's run has come to rest (M6.4 demo driver). A pending approval:
    settled (the driver approves it). Otherwise the message must be processed, and when an
    approved request is being resumed the ticket must be in a final state the resume writes:
    resolved, awaiting_customer, escalated, or human_review with a reason (reply_required,
    guard_failed, ...). The state before the resume (awaiting_approval, or any other status)
    is not final, so a resume still running is never read as done."""
    if pending:
        return True
    if not processed:
        return False
    if not resuming:
        return True
    if status in FINAL_STATUSES:
        return True
    return status == HUMAN_REVIEW and bool(reason)


class DemoDatabase:
    """Reads a posted message's ticket from the demo database (read only)."""

    def __init__(self, database_url: str, *, timeout_s: float = 300.0) -> None:
        self._url = database_url
        self.timeout_s = timeout_s

    async def _read(self, message_id: str) -> tuple[bool, Snapshot]:
        from sqlalchemy import text

        from common.db import create_engine

        engine = create_engine(self._url)
        try:
            async with engine.connect() as conn:
                row = (
                    await conn.execute(
                        text(
                            "SELECT m.processed_at, t.id, t.status, t.status_reason, t.flags "
                            "FROM app.messages m JOIN app.tickets t ON t.id = m.ticket_id "
                            "WHERE m.id = :id"
                        ),
                        {"id": message_id},
                    )
                ).first()
                if row is None:
                    return False, Snapshot(None, None, (), (), (), None)
                processed, ticket_id, status, reason, flags = row
                requests = (
                    await conn.execute(
                        text(
                            "SELECT id, status FROM app.approval_requests "
                            "WHERE ticket_id = :t ORDER BY requested_at"
                        ),
                        {"t": ticket_id},
                    )
                ).all()
                events = (
                    await conn.execute(
                        text(
                            "SELECT payload FROM app.ticket_events "
                            "WHERE ticket_id = :t AND type = 'action.executed' ORDER BY id"
                        ),
                        {"t": ticket_id},
                    )
                ).all()
                newest = (
                    await conn.execute(
                        text(
                            "SELECT kind, status, body_text FROM app.reply_drafts "
                            "WHERE message_id = :id ORDER BY version DESC, created_at DESC LIMIT 1"
                        ),
                        {"id": message_id},
                    )
                ).first()
        finally:
            await engine.dispose()
        pending = tuple(str(r[0]) for r in requests if r[1] == "awaiting_approval")
        # a text that an approver changed stays `approved` while it waits for its release (M7b.2)
        waits = ("held", "approved") if status == HUMAN_REVIEW else ("held",)
        held = newest is not None and newest[0] == "reply" and newest[1] in waits
        resuming = any(r[1] == "approved" for r in requests)
        writes: list[str] = []
        credit_note: str | None = None
        for (payload,) in events:
            if payload.get("outcome") != "ok":
                continue
            writes.append(str(payload.get("action_type")))
            if payload.get("action_type") == "issue_credit_note":
                ids = payload.get("result_ids") or {}
                found = (
                    ids.get("number") or ids.get("credit_note_id")
                    if isinstance(ids, dict)
                    else None
                )
                credit_note = str(found) if found else "issued"
        snap = Snapshot(
            ticket_status=status,
            review_reason=reason,
            flags=tuple(flags or ()),
            pending_approvals=pending,
            executed_writes=tuple(writes),
            credit_note_ref=credit_note,
            held_reply=held,
            held_reply_text=str(newest[2] or "") if held and newest is not None else "",
        )
        settled = is_settled(
            processed=processed is not None,
            resuming=resuming,
            pending=bool(pending),
            status=status,
            reason=reason,
        )
        return settled, snap

    async def _recent(self, senders: Sequence[str]) -> dict[str, int]:
        from sqlalchemy import bindparam, text

        from agent.nodes.send_gate import COUNTED_KINDS, COUNTED_STATUSES
        from agent.send_policy import RATE_WINDOW
        from common.db import create_engine

        engine = create_engine(self._url)
        stmt = text(
            "SELECT lower(to_addr), count(*) FROM app.outbound_messages"
            " WHERE kind IN :kinds AND status IN :statuses AND lower(to_addr) IN :senders"
            " AND claimed_at > now() - make_interval(secs => :window) AND claimed_at <= now()"
            " GROUP BY lower(to_addr)"
        ).bindparams(
            bindparam("kinds", expanding=True),
            bindparam("statuses", expanding=True),
            bindparam("senders", expanding=True),
        )
        try:
            async with engine.connect() as conn:
                rows = await conn.execute(
                    stmt,
                    {
                        "kinds": list(COUNTED_KINDS),
                        "statuses": list(COUNTED_STATUSES),
                        "senders": list(senders),
                        "window": RATE_WINDOW.total_seconds(),
                    },
                )
                counts = {str(r[0]): int(r[1]) for r in rows}
                await conn.rollback()
        finally:
            await engine.dispose()
        return counts

    async def _current_database(self) -> str:
        from sqlalchemy import text

        from common.db import create_engine

        engine = create_engine(self._url)
        try:
            async with engine.connect() as conn:
                name = (await conn.execute(text("SELECT current_database()"))).scalar_one()
        finally:
            await engine.dispose()
        return str(name)

    def current_database(self) -> str:
        """`select current_database()` on the settings' database (M6.4: the demo runs on its
        own database only)."""
        return asyncio.run(self._current_database())

    def recent_reply_counts(self, senders: Sequence[str]) -> dict[str, int]:
        """Automatic replies (as `send_gate.recent_replies` counts them) to each sender over the
        REAL last 24 h (the database's `now()`; claims are on the wall clock), read only."""
        return asyncio.run(self._recent(senders)) if senders else {}

    async def _ticket(self, message_id: str) -> str:
        from sqlalchemy import text

        from common.db import create_engine

        engine = create_engine(self._url)
        try:
            async with engine.connect() as conn:
                found = await conn.execute(
                    text("SELECT ticket_id FROM app.messages WHERE id = :id"), {"id": message_id}
                )
                return str(found.scalar_one())
        finally:
            await engine.dispose()

    def ticket_of(self, message_id: str) -> str:
        return asyncio.run(self._ticket(message_id))

    def wait_settled(self, message_id: str) -> Snapshot:
        deadline = time.monotonic() + self.timeout_s
        while True:
            settled, snap = asyncio.run(self._read(message_id))
            if settled or time.monotonic() > deadline:
                return snap
            time.sleep(2.0)


class MailpitMailbox:
    """The replies in Mailpit (HTTP API v1) sent after `since` to the case's contact address
    or carrying its ticket subject; waits briefly for the SMTP hand-off."""

    def __init__(self, mailpit_url: str, *, wait_s: float = 10.0) -> None:
        self.mailpit_url = mailpit_url.rstrip("/")
        self.wait_s = wait_s

    def messages_for(
        self, case: Mapping[str, Any], since: datetime
    ) -> tuple[Sequence[str], Sequence[str]]:
        import httpx

        deadline = time.monotonic() + (self.wait_s if case["expect"]["reply"] else 2.0)
        to: list[str] = []
        subjects: list[str] = []
        sender = str(case["sender"]).lower()
        while True:
            data = httpx.get(self.mailpit_url + "/api/v1/messages", timeout=10).json()
            to, subjects = [], []
            for item in data.get("messages") or []:
                created = datetime.fromisoformat(str(item.get("Created")).replace("Z", "+00:00"))
                if created < since:
                    continue
                addresses = [str(a.get("Address", "")).lower() for a in item.get("To") or []]
                if sender not in addresses:
                    continue
                to += addresses
                subjects.append(str(item.get("Subject") or ""))
            if to or time.monotonic() > deadline:
                return to, subjects
            time.sleep(1.0)


class PatApprover:
    """Gives every key it can of an approval request through the decision API, with the
    supervisor's personal access token (kept here only)."""

    def __init__(self, api_url: str, credential: str) -> None:
        self.api_url = api_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {credential}"}

    def approve(self, approval_id: str) -> None:
        import httpx

        url = f"{self.api_url}/v1/approvals/{approval_id}"
        current = httpx.get(url, headers=self._headers, timeout=30)
        current.raise_for_status()
        body = {"decision": "approve", "revision": current.json()["revision"], "comment": "demo"}
        decided = httpx.post(url + "/decision", json=body, headers=self._headers, timeout=30)
        decided.raise_for_status()


class DraftAsker:
    """Takes a ticket and asks for a draft without an instruction, as a person does with "Draft
    with AI" (M8.0b); the text stays in the console and nothing is sent."""

    def __init__(self, api_url: str, credential: str, *, timeout_s: float = 150.0) -> None:
        self.api_url = api_url.rstrip("/")
        self.timeout_s = timeout_s
        self._headers = {"Authorization": f"Bearer {credential}"}

    def ask(self, ticket_id: str) -> str | None:
        """None when the draft is ready, else the reason why there is none."""
        import httpx

        url = f"{self.api_url}/v1/tickets/{ticket_id}"
        with httpx.Client(headers=self._headers, timeout=30) as client:
            client.post(f"{url}/takeover").raise_for_status()
            asked = client.post(f"{url}/draft-requests", json={})
            deadline = time.monotonic() + self.timeout_s
            while True:
                asked.raise_for_status()
                draft = asked.json()
                if draft["status"] != "queued" or time.monotonic() > deadline:
                    return None if draft["status"] == "ready" else str(draft["reason"])
                time.sleep(1.0)
                asked = client.get(f"{url}/draft-requests/{draft['id']}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.demo.driver", allow_abbrev=False)
    parser.add_argument("--api-url", default="http://127.0.0.1:18000")
    parser.add_argument("--mailpit-url", default="http://127.0.0.1:18025")
    parser.add_argument("--seed-dir", type=Path, default=SEED_DIR)
    parser.add_argument("--console", metavar="URL", help="a person decides in the console at URL")
    parser.add_argument("--console-file", type=Path, help="where the sign-in file is written")
    args = parser.parse_args(argv)
    if (args.console is None) != (args.console_file is None):
        parser.error("--console and --console-file go together")
    cases = load_cases()
    problems = preflight(cases, args.seed_dir)
    if problems:
        for problem in problems:
            print(redact(f"preflight: {problem}"), file=sys.stderr)
        return 2
    from common.config import get_settings

    settings = get_settings()
    db = DemoDatabase(settings.database_url.get_secret_value())
    try:
        problem = database_problem(db.current_database())
    except Exception as exc:  # the text of a connection error may carry the URL: never shown
        problem = f"could not read the database name ({type(exc).__name__}); " + str(
            database_problem("")
        )
    if problem is not None:
        print(f"database: {problem}", file=sys.stderr)
        return 2
    try:
        now = current_fingerprint()
    except Exception as exc:  # the stack cannot be read: reported, never a pass
        print(f"could not read commerce-mcp for the fingerprint ({type(exc).__name__})")
        now = ""
    recorded = check_recorded(RECORDED_PATH, now)
    if recorded:
        for problem in recorded:
            print(redact(f"recording: {problem}"), file=sys.stderr)
        return 2
    secret = settings.email_webhook_secret
    credential = os.environ.get(PAT_ENV, "")
    if secret is None or not (credential or args.console):
        print(
            f"make demo sets {PAT_ENV} and the settings carry the webhook secret", file=sys.stderr
        )
        return 2
    from evals.demo.record import demo_clock

    fixed = demo_clock()  # the api's fixed clock (make demo sets the same instant)
    post = WebhookPoster(args.api_url, secret.get_secret_value(), clock=lambda: fixed)
    mail = MailpitMailbox(args.mailpit_url)
    if args.console:
        from evals.demo.console import run_with_console

        return run_with_console(
            cases,
            post=post,
            db=db,
            mail=mail,
            out=lambda line: print(redact(line), flush=True),
            clock=fixed,
            address=args.console,
            mailbox=args.mailpit_url,
            file=args.console_file,
            database_url=settings.database_url.get_secret_value(),
        )
    code = run_demo(
        cases,
        post=post,
        db=db,
        mail=mail,
        approver=PatApprover(args.api_url, credential),
        out=lambda line: print(redact(line)),
        recent=db.recent_reply_counts,
    )
    return code


__all__ = [
    "MAX_APPROVALS",
    "MISS_TEXT",
    "RECORDING_UNAVAILABLE_TEXT",
    "Observation",
    "Snapshot",
    "check_recorded",
    "database_problem",
    "is_settled",
    "load_cases",
    "main",
    "outcome_lines",
    "preflight",
    "rate_limit_problems",
    "redact",
    "run_demo",
    "states_amount",
    "verify",
]

if __name__ == "__main__":
    raise SystemExit(main())
