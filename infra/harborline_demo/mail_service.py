"""One Gmail consumer for two isolated Harborline workflows.

Both routes use the current verified ERP snapshot to render a small public summary.
Linked workspaces support follow-ups and a separate, checked staff reply.
Only this process has a real delivery path. Recipients, raw messages and credentials never enter the
public API. Restart discards pending envelopes without retrying SMTP.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import email.policy
import hmac
import http.client
import json
import logging
import os
import re
import sqlite3
import sys
import tempfile
import time
import unicodedata
from email.message import EmailMessage
from email.parser import BytesHeaderParser
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import UUID

if Path(__file__).parent == Path("/live/fix"):
    sys.path.insert(1, "/live")

import bridge as b
import desk_policy as policy
import desk_send
import dialog
import listener as old
import mailio
import order_context
import original_ai as ai
import pair
import transcript

if Path(__file__).parent == Path("/live/fix") and Path(mailio.__file__) != Path(
    "/live/fix/mailio.py"
):
    raise ImportError("unexpected mail transport")

API = "private-api"
BUYERS = {
    "RO-1013": ("B-12931", "rita.porter@robinson-and-sons.example"),
    "FI-1007": ("B-17873", "kayleigh.smith@fisher-llc.example"),
}
SUPPORT = "support@harborline.example"
RETENTION = 7 * 86400
LINK_CONFIG = Path("/run/paired.json")
PENDING = {}
SENDER_LIMIT = 30


def configure_rate():
    # Local to this listener process. Keep all other SendFacts holds and the
    # rolling window identical to the agent running in the two demo workers.
    from agent import send_policy

    if (
        send_policy.RATE_LIMIT not in (3, SENDER_LIMIT)
        or dt.timedelta(hours=24) != send_policy.RATE_WINDOW
        or b.MAX_PER_DAY != 100
    ):
        raise RuntimeError("unexpected policy")
    send_policy.RATE_LIMIT = SENDER_LIMIT
    for n, verified, allowed in (
        (0, True, True),
        (3, True, True),
        (SENDER_LIMIT - 1, True, True),
        (SENDER_LIMIT, True, False),
        (0, False, False),
    ):
        facts = send_policy.SendFacts(
            autonomy="L1", draft_kind="reply", recent_replies=n, sender_verified=verified
        )
        if send_policy.decide_send(facts).send is not allowed:
            raise RuntimeError("sender policy check")


def reserve(mail, gate):
    """Retain the two demos' original HMAC keys and claims across the update."""
    if not mailio.verified(mail) or not callable(gate):
        return None
    with old.private() as db:
        t = b.now()
        seed = db.execute("SELECT seed FROM mailbox WHERE id=1").fetchone()[0]

        def sign(value):
            return hmac.new(seed, value.encode(), "sha256").hexdigest()

        mid = sign("id:" + mail["message_id"])
        sender = sign("from:" + old.who(mail["sender"]))
        if db.execute("SELECT 1 FROM claims WHERE mid=?", (mid,)).fetchone():
            return None
        count, total = db.execute(
            "SELECT count(CASE WHEN sender=? THEN 1 END), count(*) FROM claims WHERE ts>?",
            (sender, t - 86400),
        ).fetchone()
        if count >= SENDER_LIMIT or total >= b.MAX_PER_DAY or not gate(count):
            return None
        db.execute(
            "INSERT INTO claims(mid,sender,ts,result) VALUES(?,?,?,?)", (mid, sender, t, "reserved")
        )
        return mid


def report_path():
    return old.DATA / "dispatch" / "dispatch.json"


def publish():
    # Only this directory is mounted in the authenticated console, read-only.
    path = report_path()
    with old.private() as db:
        db.execute("DELETE FROM dispatch WHERE received < ?", (b.now() - RETENTION,))
        events = [
            dict(row)
            for row in db.execute(
                "SELECT ticket_id,ticket_no,received,updated,state,reason FROM dispatch "
                "ORDER BY received DESC,id DESC LIMIT 100"
            )
        ]
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        json.dump({"events": events}, f)
    try:
        temp.chmod(0o644)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def init():
    old.init()
    dialog.init()
    PENDING.clear()
    pair.recover()
    transcript.init()
    transcript.recover()
    policy.init()
    directory = report_path().parent
    if not directory.exists():
        directory.mkdir()
        directory.chmod(0o755)
    with old.private() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS dispatch(
            id INTEGER PRIMARY KEY, ticket_id TEXT UNIQUE, ticket_no INTEGER,
            received INTEGER, updated INTEGER, state TEXT, reason TEXT)""")
        db.execute("CREATE TABLE IF NOT EXISTS private_poll(id INTEGER PRIMARY KEY, ts INTEGER)")
        db.execute(
            "UPDATE dispatch SET state='uncertain',reason='interrupted_during_smtp',"
            "updated=? WHERE state='sending'",
            (b.now(),),
        )
        db.execute(
            "UPDATE dispatch SET state='failed',reason='interrupted_before_smtp',"
            "updated=? WHERE state='analyzing'",
            (b.now(),),
        )
        db.execute("UPDATE claims SET result='uncertain' WHERE result='sending'")
        db.execute("UPDATE claims SET result='failed' WHERE result='reserved'")
    publish()


def event(state, reason):
    with old.private() as db:
        index = db.execute(
            "INSERT INTO dispatch(received,updated,state,reason) VALUES(?,?,?,?)",
            (b.now(), b.now(), state, reason),
        ).lastrowid
    publish()
    return index


def update(index, state, reason, mid=None, ticket=None):
    with old.private() as db:
        if ticket:
            db.execute(
                "UPDATE dispatch SET ticket_id=?,ticket_no=? WHERE id=?",
                (str(ticket[0]), ticket[1], index),
            )
        if mid:
            # The transition out of reserved must commit before SMTP starts.
            expected = "sending" if state in ("sent", "uncertain") else "reserved"
            if state == "failed":
                db.execute(
                    "UPDATE claims SET result='failed' WHERE mid=? AND result IN "
                    "('sending','reserved')",
                    (mid,),
                )
            elif (
                db.execute(
                    "UPDATE claims SET result=? WHERE mid=? AND result=?", (state, mid, expected)
                ).rowcount
                != 1
            ):
                raise RuntimeError("already claimed")
        if index is not None:
            db.execute(
                "UPDATE dispatch SET updated=?,state=?,reason=? WHERE id=?",
                (b.now(), state, reason, index),
            )
    if index is not None:
        publish()


def inbound(text, mid, ref, timestamp):
    # Analogous to api.live_demo.build_mail. Neither the sender nor the model
    # controls any header, thread key, ticket number, authentication or recipient.
    msg = EmailMessage(policy=email.policy.SMTP)
    msg["Date"] = format_datetime(dt.datetime.fromtimestamp(timestamp, dt.UTC))
    msg["Message-ID"] = "<live-" + mid[:40] + "@harborline.example>"
    msg["To"] = SUPPORT
    msg["Subject"] = f"Live email demo | {ref or 'Guest'} | {mid[:8]}"
    msg["X-Harborline-Demo"] = "Filtered simulation, fictional buyer"
    if ref:
        _, address = BUYERS[ref]
        domain = address.partition("@")[2]
        msg["From"] = "Demo buyer <" + address + ">"
        msg["Authentication-Results"] = (
            f"mx.harborline.example; spf=pass smtp.mailfrom={domain}; dkim=pass header.d={domain}"
        )
    else:
        # Unknown or mixed orders are never mapped to a trusted buyer.
        msg["From"] = "Guest <visitor-" + mid[:20] + "@guest.example>"
    msg.set_content(text)
    return msg


# Correlate all turns with our internal, verified inbound IDs. Only this
# turn's checked final draft can supply evidence. No
# generated prose even leaves the database. Only the matched view is read.
# A separate credential has SELECT on only the referenced private columns.
QUERY = """
SELECT t.status,t.status_reason,m.processed_at,m.classification,
       m.body_text AS inbound_text, o.id AS outbound_id, d.id AS draft_id, d.kind AS draft_kind,
       ((SELECT count(*) FROM app.messages z WHERE z.ticket_id=t.id)=2*cardinality($7::text[])
        AND (SELECT count(*) FROM app.outbound_messages x WHERE x.ticket_id=t.id)
            =cardinality($7::text[])
        AND (SELECT count(DISTINCT z.message_id) FROM app.messages z WHERE z.ticket_id=t.id
             AND z.direction='inbound' AND z.from_addr=$6 AND z.sender_verified AND z.buyer_id=$5
             AND z.message_id=ANY($7::text[]))=cardinality($7::text[])
        AND NOT EXISTS (SELECT 1 FROM app.reply_drafts a WHERE a.ticket_id=t.id AND
             (a.author IS DISTINCT FROM 'agent' OR a.status NOT IN ('ready','superseded')
              OR (a.message_id=m.id AND a.id<>d.id AND a.status IS DISTINCT FROM 'superseded'))))
       AS autonomous,
       (m.sender_verified AND m.buyer_id=$5 AND t.buyer_id=$5
        AND t.escalated_to IS NULL AND t.flags='[]'::jsonb
        AND (SELECT count(*) FROM app.messages z WHERE z.ticket_id=t.id
             AND z.direction='inbound')=cardinality($7::text[])) AS trusted,
       o.status AS delivery,
       CASE WHEN o.status='sent' AND o.kind='reply' AND o.to_addr=m.from_addr
         AND d.author='agent' AND d.status='ready' AND d.findings='[]'::jsonb
         AND d.kind IN ('reply','clarifying_question')
         AND EXISTS (SELECT 1 FROM app.messages r WHERE r.ticket_id=t.id
              AND r.direction='outbound' AND r.in_reply_to=m.message_id
              AND r.to_addrs=jsonb_build_array(m.from_addr)
              AND r.from_addr='support@harborline.example' AND r.body_text=d.body_text)
       THEN TRUE ELSE FALSE END AS draft_checked,
       v.erp AS erp
FROM app.messages m JOIN app.tickets t ON t.id=m.ticket_id
LEFT JOIN app.outbound_messages o ON o.ticket_id=t.id AND o.message_id=m.id
LEFT JOIN app.reply_drafts d ON d.id=o.draft_id AND d.ticket_id=t.id AND d.message_id=m.id
LEFT JOIN app.demo_mail_order_v4 v ON v.draft_id=d.id AND v.ticket_id=t.id AND v.message_id=m.id
WHERE t.id=$1 AND t.ticket_no=$2 AND m.id=$3 AND m.message_id=$4
  AND m.direction='inbound' AND m.from_addr=$6
LIMIT 2
"""


class Backend:
    def __init__(self, linked=False):
        self.linked = linked
        if linked:
            cfg = json.loads(LINK_CONFIG.read_bytes())
            self.secret = cfg["secret"].encode("ascii")
            self.offset = cfg["offset"]
            dsn = cfg["dsn"]
            self.host = "api"
            database = "interactive-postgres"
        else:
            self.secret = os.environ["EMAIL_WEBHOOK_SECRET"].encode()
            self.offset = int(os.getenv("HARBORLINE_CLOCK_OFFSET_SECONDS") or 0)
            dsn = os.environ["DATABASE_URL"]
            self.host = API
            database = "private-postgres"
        self.dsn = dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
        url = urlsplit(self.dsn)
        if (
            url.scheme != "postgresql"
            or url.path != "/harborline_demo"
            or url.username != "app_listener"
            or url.hostname != database
            or url.port != 5432
            or not url.password
            or type(self.offset) is not int
            or url.query
            or url.fragment
            or len(self.secret) < 32
        ):
            raise ValueError("listener config")
        # Import only the deterministic guards, not the provider or the graph.
        from agent.send_policy import SendFacts, decide_send
        from guards.injection import detect_injection
        from guards.output import pii_findings

        self.guards = SimpleNamespace(injection=detect_injection, pii=pii_findings)
        self.rate = lambda n: (
            decide_send(SendFacts(autonomy="L1", draft_kind="reply", recent_replies=n)).send
        )

    def request(self, method, path, body=None, headers=None):
        # Exact internal destination. No proxies or redirects.
        with contextlib.closing(http.client.HTTPConnection(self.host, 8000, timeout=8)) as conn:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, response.read(8192)

    def ingest(self, msg, active):
        raw = msg.as_bytes()
        for attempt in range(3):
            if not active():
                return None
            stamp = str(b.now() + self.offset)
            mac = hmac.new(self.secret, stamp.encode() + b"." + raw, "sha256").hexdigest()
            try:
                code, data = self.request(
                    "POST",
                    "/v1/inbound/email/generic",
                    raw,
                    {
                        "Content-Type": "message/rfc822",
                        "X-Harborline-Timestamp": stamp,
                        "X-Harborline-Signature": "v1=" + mac,
                    },
                )
            except (OSError, http.client.HTTPException):
                code = 503
            if code == 200:
                obj = json.loads(data)
                n = obj["ticket_no"]
                if obj["status"] in {"accepted", "duplicate"} and type(n) is int and n > 0:
                    return UUID(obj["ticket_id"]), n, UUID(obj["message_id"])
            if code < 500 or attempt == 2:
                break
            # Retry webhook only, with the very same deterministic Message-ID.
            time.sleep(1 + attempt)
        raise RuntimeError("private webhook")

    async def _query(self, params):
        import asyncpg

        con = await asyncpg.connect(self.dsn, timeout=5, command_timeout=5)
        try:
            async with con.transaction(readonly=True):
                rows = await con.fetch(QUERY, *params)
                if len(rows) == 1:
                    row = dict(rows[0])
                    row["classification"] = json.loads(row["classification"] or "{}")
                    row["erp"] = json.loads(row["erp"]) if row["erp"] else None
                    return row
                return None
        finally:
            await con.close(timeout=3)

    def read(self, ticket, msg, ref, history=()):
        buyer = BUYERS[ref][0] if ref else ""
        current = str(msg["Message-ID"])
        ids = [dialog.internal(mid) for mid in history] + [current]
        return asyncio.run(
            self._query((*ticket, current, buyer, msg["From"].addresses[0].addr_spec, ids))
        )

    def check(self):
        if self.request("GET", "/readyz")[0] != 200:
            raise RuntimeError("private API")
        asyncio.run(self._query((UUID(int=0), 0, UUID(int=0), "", "", "", [""])))


def metadata(result):
    primary = result.get("primary", {})
    return old.summary(
        {
            "intent": primary.get("intent"),
            "urgency": result.get("urgency"),
            "confidence": primary.get("confidence"),
        }
    )


def screen(backend, row, text, ref):
    """A model's choice of phrasing cannot prove an order fact or change the decision.

    The core's reviewed draft and simulated send are prerequisites only. The
    address, classification, exact inbound and ERP snapshot belong to this turn.
    """
    c = row.get("classification")
    if not isinstance(c, dict) or not isinstance(c.get("primary"), dict):
        return "", "policy_hold"
    score = c["primary"]
    intent, conf = score.get("intent"), score.get("confidence")
    if (
        ref not in BUYERS
        or row.get("trusted") is not True
        or row.get("autonomous") is not True
        or row.get("draft_checked") is not True
        or not row.get("outbound_id")
        or not row.get("draft_id")
        or row.get("delivery") != "sent"
        or not row.get("processed_at")
        or not isinstance(row.get("inbound_text"), str)
        or row["inbound_text"].replace("\r\n", "\n").rstrip("\n") != text.rstrip("\n")
        or set(ai._DEMO_ID.findall(text)) != {ref}
        or c.get("injection_suspected") is not False
        or type(conf) not in (int, float)
        or not 0.8 <= conf <= 1.0
        or c.get("secondary") != []
        or c.get("urgency") not in ("low", "normal")
        or not isinstance(c.get("entities"), dict)
        or c["entities"].get("amounts") != []
        or sensitive(text)
    ):
        return "", "policy_hold"

    outcome = row.get("status"), row.get("status_reason"), row.get("draft_kind")
    if intent == "order_status" and outcome == ("resolved", None, "reply"):
        arrival = order_context.arrival_question(text)
        body, kind = order_context.choose_shipping(row.get("erp"), ref, arrival=arrival)
    elif intent == "damage_claim" and outcome == (
        "awaiting_customer",
        "needs_info",
        "clarifying_question",
    ):
        # No free-form advice, uploads or claim promise. Only a request for
        # clarification after this turn independently proves actual delivery.
        facts = row.get("erp")
        delivery, reason = order_context.choose_shipping(facts, ref, arrival=False)
        if not delivery:
            return "", reason
        if facts["order"]["status"] != "DELIVERED":
            return "", "erp_conflict"
        body = "Which item was damaged, and what damage did you notice on the item or packaging?"
        kind = "ai_text"  # Existing non-shipping receipt code for thread compatibility.
    else:
        return "", "policy_hold"
    if not body:
        return "", kind
    if not ai.safe_summary(backend.guards, body, ref):
        return "", "output_guard"
    return body + ai._FOOTER, kind


EXTRA_HOLD = re.compile(
    r"\b(?:complain\w*|disput\w*|chargeback\w*|escalat\w*|litigat\w*|fraud\w*|"
    r"contest\w*|attorney\w*|cash|reversal\w*|financ\w*|billed|billing|refund\w*|"
    r"manager|supervisor|human|payback|operator|compensat\w*|damages|"
    r"real (?:agent|person)|speak (?:to|with)|talk (?:to|with))\b|"
    r"退款|退货|索赔|赔偿|赔付|退钱|返款|争议|纠纷|投诉|人工|拒付|扣款|律师|诉讼|补偿|补发|換貨|换货",
    re.I,
)


def sensitive(raw):
    normal = unicodedata.normalize("NFKC", raw)
    normal = "".join(
        c for c in normal if c.isspace() or not unicodedata.category(c).startswith("C")
    )
    return bool(ai._RISK.search(normal) or EXTRA_HOLD.search(" ".join(normal.split())))


def automatic(backend, row, text, ref, *, turn=1):
    reply, kind = screen(backend, row, text, ref)
    if not reply:
        return "", kind
    # Only the linked transport monitors replies. Never change the classic footer.
    if not reply.endswith(ai._FOOTER):
        return "", "output_guard"
    continuation = (
        "This conversation has reached its 20-message limit and is now closed. "
        if turn >= 20
        else "To continue, reply to the latest email within two hours of creating the address. "
    )
    footer = (
        "\n\n— Harborline AI demo\nThis is a simulation. No real order or claim was changed. "
        + continuation
        + "Please do not send personal details or attachments."
    )
    return reply.removesuffix(ai._FOOTER) + footer, kind


def claim_automatic(alias, ticket, proposal, kind, draft_id):
    # Never turn a previous review, failed send or waiting approval into a new
    # delivery. Only the listener holding the fresh envelope can claim it.
    if not proposal or len(proposal) > 4000 or kind not in {"shipping_summary", "ai_text"}:
        return False
    with pair.transaction() as db:
        if not pair.DB.with_name("enabled").is_file() or not b.ACTIVE.is_file():
            return False
        updated = (
            db.execute(
                """UPDATE exchange SET state='sending',reply=?,reason=?
             WHERE alias=? AND ticket_id=? AND ticket_no=? AND state='analyzing' AND expires>?
               AND reply='' AND approval='' AND approved_hash=''
               AND seq=(SELECT max(x.seq) FROM exchange x WHERE x.owner=exchange.owner)
             """,
                (proposal, "automatic_" + kind, alias, str(ticket[0]), ticket[1], pair.now()),
            ).rowcount
            == 1
        )
        if updated:
            transcript.claim(db, ticket, draft_id)
        return updated


_HUMAN_TERMS = re.compile(
    r"\b(?:human|manager|supervisor|operator|real (?:agent|person)|speak (?:to|with)|"
    r"talk (?:to|with))\b|人工(?:客服)?",
    re.I,
)


def linked_text(guards, mail, raw):
    """The worker checks the first non-empty line for an explicit HUMAN command."""
    if not mail.parent_mid and mail.subject.strip():
        prefix = "Subject: " + mail.subject.strip() + "\n\n"
        content = raw.removeprefix(prefix).strip()
        if raw.startswith(prefix) and order_context.human_request(content):
            command, _, rest = content.partition("\n")
            raw = command + "\n\n" + prefix + rest
    return ai._clean(guards, raw)


class LinkedMail:
    """One verified envelope with a single automatic submission at most.

    Never reconstruct an envelope from a database or browser payload. Keep the
    address and Message-ID in the original verified object until completion.
    """

    def __init__(self, mail, backend, prior=None, *, overlapping=False):
        self.alias = mail["alias"]
        self.prior = prior
        self.overlapping = overlapping
        self.history = prior.history if prior else []
        self.mail = mail
        self.backend = backend
        self.phase = "received"
        self.mid = None
        self.detail = {}
        self.deadline = time.monotonic() + b.LIFETIME
        self.failure = "input_filter_error"
        self.received = b.now()
        self.turn_id = self.draft_id = self.accepted = ""

    def active(self):
        return (
            b.ACTIVE.is_file()
            and time.monotonic() < self.deadline
            and mailio.verified(self.mail)
            and self.mail["alias"] == self.alias
            and pair.alive(self.alias)
            and b.change(self.alias, self.phase, self.phase, **self.detail)
        )

    def finish(self, state, reason):
        # Remove first: even a broken DB write following SMTP must never cause a resend.
        PENDING.pop(self.alias, None)
        try:
            if self.mid:
                update(None, state, reason, mid=self.mid)
        finally:
            try:
                b.change(self.alias, self.phase, state, **self.detail)
            finally:
                if self.turn_id:
                    transcript.finish(
                        self.alias, self.turn_id, state, reason, self.draft_id, self.accepted
                    )
                else:
                    pair.publish(self.alias, state, reason=reason)

    def start(self):
        if (not self.prior and not pair.publish(self.alias, "received")) or not self.active():
            return self.finish("failed", "session_closed")
        self.mid = reserve(self.mail, self.backend.rate)
        if not self.mid:
            return self.finish("limited", "duplicate_or_rate_limit")
        raw = self.mail.pop("text")
        self.text = linked_text(self.backend.guards, self.mail, raw)
        if not self.text:
            return self.finish("review", "input_privacy_guard")
        # Keep the customer's sanitized text separate from the model's context.
        subject = ai._clean(self.backend.guards, self.mail.subject) if self.mail.subject else ""
        content = raw
        if not self.prior and self.mail.subject.strip():
            content = raw.removeprefix("Subject: " + self.mail.subject.strip() + "\n\n")
        received_text = ai._clean(self.backend.guards, content)
        if not received_text:
            return self.finish("review", "input_privacy_guard")
        refs = set(ai._DEMO_ID.findall(self.text))
        self.hold = self.overlapping or self.mail.inline or sensitive(raw)
        # A human request holds delivery without making a single known buyer
        # anonymous. Other risks and mixed references still prevent first-turn
        # association. Never strip these words from the message sent to the worker.
        can_bind = len(refs) == 1 and not sensitive(_HUMAN_TERMS.sub(" ", raw))
        self.ref = next(iter(refs)) if can_bind else None
        if self.ref and not order_context.normalize_followup(
            self.text, self.ref, BUYERS[self.ref][0]
        ):
            self.hold = True
            self.ref = None
        if self.prior:
            if refs - {self.prior.ref}:
                return self.finish("review", "different_order")
            self.ref = self.prior.ref
            self.text = order_context.normalize_followup(self.text, self.ref, BUYERS[self.ref][0])
            if not self.text:
                return self.finish("review", "different_order")
        self.msg = inbound(self.text, self.mid, self.ref, b.now() + self.backend.offset)
        if self.prior:
            self.msg["In-Reply-To"] = self.msg["References"] = dialog.internal(self.history[-1])
        if not b.change(self.alias, self.phase, "analyzing"):
            return self.finish("failed", "session_closed")
        self.phase = "analyzing"
        self.failure = "inbound_webhook_failed"
        self.ticket = self.backend.ingest(self.msg, self.active)
        if not self.ticket or not self.active():
            return self.finish("failed", "session_closed")
        self.failure = "ticket_correlation_failed"
        if self.prior and self.ticket[:2] != self.prior.ticket:
            return self.finish("review", "ticket_correlation_failed")
        if not transcript.begin(
            self.alias,
            self.ticket,
            len(self.history) + 1,
            subject,
            received_text,
            self.received,
            self.backend.offset,
            overlapping=self.overlapping,
        ):
            return self.finish("failed", self.failure)
        self.turn_id = str(self.ticket[2])
        self.analysis_deadline = time.monotonic() + 150
        PENDING[self.alias] = self

    def poll(self, password):
        if PENDING.get(self.alias) is not self:
            return
        if not self.active():
            return self.finish("failed", "session_closed")
        self.failure = "ticket_read_failed"
        row = self.backend.read(self.ticket, self.msg, self.ref, self.history)
        if not row:
            return self.finish("review", "ambiguous_ticket")
        # The worker intentionally skips classification for a HUMAN command.
        self.detail = metadata(row["classification"] or {})
        self.draft_id = str(row.get("draft_id") or "")
        if row["status_reason"] == "budget_exceeded":
            return self.finish("limited", "budget_exceeded")
        if row["status"] in {"awaiting_approval", "escalated", "closed"}:
            return self.finish("review", row["status"])
        # A ticket may still carry the previous turn's status. Only expose a
        # takeover after this message has its own sender and processing result.
        if not row["processed_at"]:
            if time.monotonic() >= self.analysis_deadline:
                return self.finish("review", "worker_timeout")
            return
        if row["status"] == "human_review":
            return self.finish("review", row["status"])
        if self.hold:
            return self.finish("review", "policy_hold")
        # Processing can commit before the mock outbound worker finishes.
        # Continue polling without generating another draft.
        if row["delivery"] in (None, "pending", "queued", "sending"):
            if time.monotonic() >= self.analysis_deadline:
                return self.finish("review", "worker_timeout")
            return
        if row["delivery"] == "failed":
            return self.finish("failed", "internal_delivery_failed")
        self.failure = "output_filter_error"
        reply, kind = automatic(
            self.backend,
            row,
            self.text,
            self.ref,
            turn=len(self.history) + 1,
        )
        if not reply:
            return self.finish("review", kind)
        self.failure = "reply_changed"
        current = self.backend.read(self.ticket, self.msg, self.ref, self.history)
        if (
            not current
            or current != row
            or automatic(
                self.backend,
                current,
                self.text,
                self.ref,
                turn=len(self.history) + 1,
            )
            != (reply, kind)
        ):
            return self.finish("review", self.failure)
        self.failure = "send_claim_failed"
        if (
            not self.active()
            or not claim_automatic(self.alias, self.ticket, reply, kind, self.draft_id)
            or not b.change(self.alias, self.phase, "sending", **self.detail)
        ):
            return self.finish("failed", "session_closed")
        self.phase = "sending"
        update(None, "sending", "gmail_submitting", mid=self.mid)
        if not self.active():
            return self.finish("failed", "session_closed")
        # No retries from here, including when the final SMTP response is lost.
        parent = mailio.new_thread_id()
        PENDING.pop(self.alias, None)
        try:
            mailio.send(password, self.mail, reply, thread_id=parent)
        except mailio.MailError as exc:
            if exc.code == "smtp_send":
                return self.finish("uncertain", "gmail_delivery_unknown")
            return self.finish(
                "failed", "gmail_auth" if exc.code == "smtp_auth" else "gmail_connection"
            )
        except Exception:
            return self.finish("uncertain", "gmail_delivery_unknown")
        self.accepted = reply.strip()
        threaded = False
        with contextlib.suppress(Exception):
            threaded = dialog.remember(
                self.mail, parent, self.ticket, self.ref, [*self.history, self.mid]
            )
        self.finish("sent", (dialog.OPEN if threaded else "gmail_accepted_") + kind)


def advance(password):
    # Each pending ticket gets a turn. No backlog of browser approvals.
    for alias, item in list(PENDING.items()):
        try:
            item.poll(password)
        except Exception:
            if PENDING.get(alias) is item:
                item.finish("failed", item.failure)
            else:
                raise


def handle(mail, password, backend, linked=None):
    if not mailio.verified(mail):
        return
    alias = mail["alias"]
    if mail.parent_mid:
        if not linked:
            return
        pending = PENDING.get(alias)
        prior = dialog.resume(mail, pending)
        if prior:
            # The old draft was closed in the same transaction that admitted
            # this sibling. Commit the new webhook and receipt before record().
            PENDING.pop(alias, None)
            item = LinkedMail(mail, linked, prior, overlapping=pending is not None)
            try:
                item.start()
            except Exception:
                item.finish("failed", item.failure)
        return
    if not b.waiting(alias):
        return
    # No lookup error, retired workspace, or missing secondary configuration
    # can silently turn a paired session into automatic private delivery.
    selected = pair.lookup(alias)
    if type(selected) is not bool:
        raise RuntimeError("alias routing unavailable")
    if not b.change(alias, "waiting", "received"):
        return
    if selected:
        item = LinkedMail(mail, linked)
        try:
            item.start()
        except Exception:
            item.finish("failed", item.failure)
        return
    index = event("analyzing", "received")
    mid = reserve(mail, backend.rate)
    if not mid:
        update(index, "limited", "duplicate_or_rate_limit")
        b.change(alias, "received", "limited")
        return
    phase, detail = "received", {}

    def active():
        return b.ACTIVE.is_file() and b.change(alias, phase, phase, **detail)

    def finish(state, reason, reply=""):
        update(index, state, reason, mid=mid)
        b.change(alias, phase, state, reply=reply, **detail)

    failure = "input_filter_error"
    try:
        if not b.change(alias, phase, "analyzing"):
            return finish("failed", "session_closed")
        phase = "analyzing"
        text = ai._clean(backend.guards, mail["text"])
        if not text:
            return finish("review", "input_privacy_guard")
        refs = set(ai._DEMO_ID.findall(text))
        ref = next(iter(refs)) if len(refs) == 1 and not ai._RISK.search(mail["text"]) else None
        msg = inbound(text, mid, ref, b.now() + backend.offset)
        failure = "inbound_webhook_failed"
        ticket = backend.ingest(msg, active)
        if not ticket:
            return finish("failed", "session_closed")
        failure = "ticket_correlation_failed"
        update(index, "analyzing", "private_ticket_created", ticket=ticket)
        end = time.monotonic() + 150
        failure = "private_ticket_read_failed"
        while active():
            row = backend.read(ticket, msg, ref)
            if not row:
                return finish("review", "ambiguous_ticket")
            detail = metadata(row["classification"])
            if row["status_reason"] == "budget_exceeded":
                return finish("limited", "budget_exceeded")
            if row["status"] in {"human_review", "awaiting_approval", "escalated", "closed"}:
                return finish("review", row["status"])
            if row["processed_at"] and row["delivery"] not in (
                None,
                "pending",
                "queued",
                "sending",
            ):
                break
            if time.monotonic() >= end:
                return finish("review", "private_worker_timeout")
            b.heartbeat(True)
            time.sleep(3)
        else:
            return finish("failed", "session_closed")
        failure = "output_filter_error"
        if row["delivery"] == "failed":
            return finish("failed", "internal_delivery_failed")
        reply, kind = screen(backend, row, text, ref)
        if not reply:
            return finish("review", kind)
        if backend.read(ticket, msg, ref) != row:
            return finish("review", "reply_changed")
        if not active() or not b.change(alias, phase, "sending", **detail):
            return finish("failed", "session_closed")
        phase = "sending"
        failure = "send_claim_failed"
        update(index, "sending", "gmail_submitting", mid=mid)
        if not active():
            return finish("failed", "session_closed")
    except Exception:
        return finish("failed", failure)
    # No retry beyond this point, including on a disconnect after SMTP DATA.
    try:
        mailio.send(password, mail, reply)
    except mailio.MailError as exc:
        if exc.code == "smtp_send":
            return finish("uncertain", "gmail_delivery_unknown")
        return finish("failed", "gmail_auth" if exc.code == "smtp_auth" else "gmail_connection")
    except Exception:
        return finish("uncertain", "gmail_delivery_unknown")
    finish("sent", "gmail_accepted_" + kind, reply)


def ignored(uid):
    # Only diagnose mail for an open, exact one-use alias. No raw header leaves
    # memory and no failed sender can consume or alter a visitor's session.
    data = mailio._fetch(mailio._cached, uid, True)
    if not data:
        return
    msg = BytesHeaderParser(policy=email.policy.default).parsebytes(data)
    match = mailio._ADDR.fullmatch(mailio._address(msg, "To").lower())
    if match and b.waiting(match[1]) and pair.lookup(match[1]) is False:
        reason = "message_format" if mailio._identity(msg) else "sender_or_envelope"
        event("waiting", reason)


def step(password, backend, linked=None):
    with old.private() as db:
        validity, cursor = db.execute("SELECT validity,cursor FROM mailbox WHERE id=1").fetchone()
        expired = db.execute(
            "SELECT 1 FROM dispatch WHERE received<? LIMIT 1", (b.now() - RETENTION,)
        ).fetchone()
        if not db.execute("SELECT 1 FROM private_poll WHERE id=1").fetchone():
            # Cutover only: baseline at UIDNEXT. Never replay the old inbox.
            validity, cursor = 0, 0
    if expired:
        publish()

    def take(v, uid, mail):
        if mail and b.ACTIVE.is_file():
            handle(mail, password, backend, linked)
        elif not mail and b.ACTIVE.is_file():
            with contextlib.suppress(*mailio._PARSER_ERRORS, mailio.MailError):
                ignored(uid)
        old.record(v, uid)
        beat()

    def accept_alias(alias):
        pending = PENDING.get(alias)
        return dialog.accept_alias(alias, overlapping=bool(pending and pending.prior))

    position = mailio.poll(password, validity, cursor, take, accept_alias, dialog.accept_followup)
    old.record(*position)
    beat()
    if PENDING:
        # SEARCH is bounded. A newer question can be in the next batch or
        # have arrived while this batch was handed to the internal webhook.
        current, next_uid = mailio._select(mailio._cached)
        if current != position[0] or current != validity:
            for item in list(PENDING.values()):
                item.finish("failed", "mailbox_changed")
            return
        if position[1] < next_uid - 1:
            return
    advance(password)
    if linked is not None and b.ACTIVE.is_file():
        desk_send.advance(sys.modules[__name__], linked, password)


def beat():
    if b.now() // 60 != getattr(beat, "minute", None):
        with pair.transaction() as db:
            transcript.sweep(db)
        beat.minute = b.now() // 60
    with old.private() as db:
        db.execute("INSERT OR REPLACE INTO private_poll VALUES(1,?)", (b.now(),))
    b.heartbeat(True)


def healthy():
    for path, sql in [
        (old.DATA / "worker.sqlite", "SELECT ts,1 FROM private_poll WHERE id=1"),
        (b.DB, "SELECT ts,ok FROM health WHERE id=1"),
    ]:
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute(sql).fetchone()
            if not row or not row[1] or not 0 <= b.now() - row[0] < 210:
                return False
    return True


def run():
    if sys.argv[1:] == ["health"]:
        return 0 if healthy() else 1
    if sys.argv[1:] == ["status"]:
        print(report_path().read_text())
        return 0
    configure_rate()
    backend = Backend()
    linked = Backend(linked=True)
    if sys.argv[1:] == ["check"]:
        backend.check()
        linked.check()
        if not all(
            item.rate(SENDER_LIMIT - 1) and not item.rate(SENDER_LIMIT)
            for item in (backend, linked)
        ):
            raise RuntimeError("sender limit")
        print("PER_SENDER_24H=" + str(SENDER_LIMIT))
        print("AUTO_REPLY=safe-new-only")
        print("THREADING=reply")
        print("PRIVATE_MAIL=ok")
        return 0
    if len(sys.argv) != 1:
        return 2
    import fcntl

    with (old.DATA / "private-listener.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        password = json.loads(old.CREDS.read_bytes())["gmail"]
        init()
        failures = 0
        while True:
            try:
                step(password, backend, linked)
                failures = 0
            except Exception as exc:
                failures += 1
                code = exc.code if isinstance(exc, mailio.MailError) else "private_listener_error"
                with old.private() as db:
                    db.execute("UPDATE mailbox SET last=? WHERE id=1", (code,))
                b.heartbeat(False)
                if not PENDING:
                    init()
            time.sleep(8 if failures == 0 else min(150, 10 * 2 ** min(failures, 4)))


if __name__ == "__main__":
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        sys.exit(run())
    except Exception as exc:
        print("PRIVATE_MAIL=error_" + type(exc).__name__, flush=True)
        sys.exit(1)
