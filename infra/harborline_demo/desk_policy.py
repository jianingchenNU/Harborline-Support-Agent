# Match literal CJK punctuation and typographic apostrophes in buyer mail.
# ruff: noqa: RUF001
"""Short-lived manual delivery ledger. No Gmail address, key, or raw mail.

Only the console can insert a confirmed order. Only the listener may consume it.
The receipt ledger remains the single authority on accepted message bodies.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import unicodedata
from uuid import UUID

import pair

SUPERSEDED = "superseded_by_followup"
BUYERS = {
    "B-12931": "rita.porter@robinson-and-sons.example",
    "B-17873": "kayleigh.smith@fisher-llc.example",
}
# api.approvals.service.take_over assigns a resolved ticket without changing
# its status. Only Gmail's own *unanswered review* can use this path.
UNASSIGNED = {"human_review", "awaiting_customer", "resolved"}
ASSIGNED = {"in_progress", "resolved"}
ERP_HOLDS = {
    "erp_missing": "This message has no complete ERP shipment record",
    "erp_mismatch": "The ERP order or shipping route does not match this request",
    "erp_conflict": "The order status and shipment events disagree",
    "erp_unsupported": "This order status needs a staff check",
}
REASONS = {
    *ERP_HOLDS,
    "human_review",
    "policy_hold",
    "output_guard",
    "arrival_needs_evidence",
    "signature_or_length",
}
FAILURES = {
    "sam_verification_failed",
    "sam_mailbox_check_failed",
    "sam_thread_check_failed",
    "sam_transport_failed",
    "sam_ticket_check_failed",
    "sam_claim_failed",
    "sam_output_check_failed",
}
TTL = 14400
SEND_TTL = 120
SAMPLE = "Thanks for reaching out. I am reviewing your request. No refund has been approved."
SIGNATURE = "\n\nHarborline Customer Support"
DISCLOSURE = "\nWritten with AI assistance and reviewed by a person."
NOTICE = "\nDemo only. No order or payment was changed. This demo conversation is now closed."

# The same content limits apply before review and in the transport. These
# patterns identify disallowed operations, never prescribe a language or answer.
MAX_CHARS = 20_000
MAX_JSON = 128_000
_LINK = re.compile(
    r"@|(?:https?|ftp|file|data|javascript|mailto|tel):|www\.|"
    r"(?<![\w-])(?:[a-z0-9-]+\.)+(?:com|org|net|info|biz|top|co|cn|io|de|me|app|"
    r"uk|us|xyz|ru|ly|dev|site|online|link|help|shop|cc|ai|edu|gov)\b"
    r"|(?:\d{1,3}\.){3}\d{1,3}\b|(?im:^[ \t]*(?:bcc|cc|reply-to|to|from|subject)\s*:)"
)
_CREDENTIAL = re.compile(
    r"\b(?:passwords?|passcode|one[ -]time (?:code|password)|security code|verification code|"
    r"credentials?|account number|bank (?:account|details|transfer)|routing number|credit card|"
    r"debit card|wire transfer|payment details|api[ _-]?key|cvv|iban|crypto wallet|"
    r"sk-ant-|hlpat_|pay (?:us|me|now)|send (?:a )?payment)\b|"
    r"密码|密碼|验证码|驗證碼|银行账|銀行帳|银行卡|銀行卡|信用卡|转账|轉帳|汇款|匯款|付款码|付款碼|"
    r"contraseña|mot de passe|passwort|暗証番号|パスワード|비밀번호"
)
_AMOUNT = re.compile(
    r"[$€£¥₹₩₽₪₫₱%]\s*\d|\d\s*[$€£¥₹₩₽₪₫₱%]|"
    r"(?:\b(?:usd|gbp|eur|rmb|cny|jpy|cad|aud)\s*[0-9]|[0-9]\s*(?:dollars?|"
    r"euros?|pounds?|usd|gbp|eur|rmb|cny|jpy|cad|aud)\b)"
    r"|[0-9]\s*(?:元|美元|人民币|人民幣|欧元|英镑)"
)
_COMMIT = re.compile(
    r"\b(?:approv(?:al|e[ds]?|ing)|authori[sz](?:e[ds]?|ing)|grant(?:ed)?|"
    r"issu(?:e[ds]?|ing)|process(?:ed|ing)?|guarantee[d]?|paid|promise[ds]?|"
    r"arrang(?:e[ds]?|ing)|confirm(?:ed|ing)?|provid(?:e[ds]?|ing)|sent|eligible|entitled|"
    r"credit(?:ed|ing)?|successful|complete[d]?|will receive|will get)\b"
)
_MONEY = re.compile(
    r"\b(?:refunds?|reimbursement|credit note|compensation|payment|discount|"
    r"store credit|repayment|payout|rebate)\b"
)
_POSITIVE = re.compile(
    r"\b(?:will|shall|can|have|are|we'll|we've|i'll|i've|has|was|already|been)\s+(?:now\s+|be\s+)?"
    r"(?:refund(?:ed|ing)?|reimburse[d]?|compensat(?:e|ed)|credit(?:ed)?|pay|sent)\b"
)
_NEG = re.compile(
    r"\b(?:cannot|can not|can't|won't|do not|don't|not|no|never|unable to|haven't|hasn't|"
    r"haven not|have not|has not|isn't|couldn't|without|not yet|cannot yet)\s+"
    r"(?:(?:a|an|the|your|any|been|be|yet|currently|already|in a position to|"
    r"able to|now|fully|to)\s+){0,5}"
    r"(?:approv\w*|issu\w*|guarantee\w*|provid\w*|process\w*|grant\w*|"
    r"authori[sz]\w*|confirm\w*|promise\w*|eligible|entitled|refund\w*|credit\w*|compensat\w*|pay)\b"
)
_NON_EN = re.compile(
    r"(?:退款|退费|退費|赔偿|賠償|支付|補償|补偿|返金|환불).{0,14}"
    r"(?:获批|獲批|已批准|已核准|已通过|成功|到账|到帳|已发放|已發放|已完成|已退还|已受理|承認済|완료)|"
    r"(?:已经|已經|已|确认|確認|同意|批准|保证|保證|将|將|承诺|承諾|为您办理|為您辦理|符合).{0,12}"
    r"(?:退款|退費|退费|支付|赔偿|賠償|補償|补偿)|(?:会|會)(?:为您|為您|给您|給您|全额|全額)?退款|"
    r"返金(?:を承認|します|いたします)|환불(?:이 승인|해 드|됩니다)|"
    r"(?:reembols\w*|rembours\w*|erstatt\w*|rimborso|reembolso|возврат).{0,30}"
    r"(?:aprob\w+|autor[izs]\w+|garanti\w*|effectu\w*|genehmigt|bestätigt|approvato|одобрен)|"
    r"(?:será|vamos a|hemos|nous allons|nous avons|wir werden|"
    r"erhalten sie).{0,20}(?:reembols\w*|rembours\w*|erstatt\w*)"
)


_SENT_LOGISTICS = re.compile(
    r"\b(?:(?:the |your |our )?(?:order|parcel|package|shipment|shipping documents?|goods)"
    r"(?: (?:po )?(?:ro-1013|fi-1007))? (?:(?:has|have) (?:already )?been|"
    r"was|were) (?:already )?sent|"
    r"(?:we have|i have|we've|i've) (?:already )?sent (?:you )?(?:the |your )?"
    r"(?:shipping confirmation|order confirmation|shipment update|tracking update|"
    r"shipping documents?|parcel|package|order|shipment))\b"
)
_REVIEW_ONLY = re.compile(
    r"(?:您好[,，。!！]\s*)?(?:我们|我方|客服|我们这边)?(?:"
    r"(?:已经|已)?(?:收到|收悉)(?:您的|你的|您提交的|这份|该)?退款(?:申请|请求|咨询)|"
    r"(?:目前|现)?(?:正在|在)(?:核实|审查|审核|复核|评估)(?:您的|该|这份)?退款(?:申请|请求)|"
    r"(?:您的|该|这份)?退款(?:申请|请求)(?:目前|仍)?(?:正在|尚在|还在)?(?:复核中|审核中|审查中|待复核|待审核))"
    r"(?:\s*[,，。]\s*(?:我们)?(?:仍在|正在)(?:复核|审核|评估|审查)中?)?"
)


def risk(text):
    if not isinstance(text, str) or not text.strip():
        return "Write a reply before sending."
    if len(text) > MAX_CHARS:
        return "The reply exceeds the 20,000 character editor limit."
    if any(
        c not in "\n\t"
        and (
            unicodedata.category(c) in ("Cc", "Cs")
            or c in "\u200b\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff"
        )
        for c in text
    ):
        return "Remove hidden control characters from the reply."
    plain = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    if _LINK.search(plain):
        return "Remove links, email addresses and mail headers. The verified recipient is fixed."
    value = " ".join(plain.split())
    if _CREDENTIAL.search(value) or re.search(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)", value):
        return "Remove payment instructions, credentials or sensitive personal details."
    if _AMOUNT.search(value):
        return "The demo cannot approve or quote a financial amount or discount."
    for clause in re.split(r"[\n.!?。！？；;，,]|\b(?:but|however|although|and then)\b", value):
        if not clause:
            continue
        en = _NEG.sub(" ", clause)
        en = re.sub(
            (
                r"\bno (?:refund|credit|payment|compensation) has been "
                r"(?:approved|issued|authorized|processed)\b"
            ),
            " ",
            en,
        )
        cn = re.sub(
            r"(?:没有|沒有|尚未|未|无法|無法|不能|不予|不会|不會|不代表|不保证|不保證|不承诺|未能)"
            r"(?:向您|为您|給您|给您)?(?:确认|確認|承诺|承諾|保证|保證|批准|同意|提供|处理|进行|办理|发放|安排)?"
            r"(?:任何|这笔|該筆|全额|全額|一定|能够|可以|会|會|提供|办理|获得|獲得){0,3}(?:退款|退費|退费|补偿|赔偿|支付)",
            " ",
            clause,
        )
        if (
            _POSITIVE.search(_SENT_LOGISTICS.sub(" ", en))
            or (_MONEY.search(en) and _COMMIT.search(en))
            or (_NON_EN.search(cn) and not _REVIEW_ONLY.fullmatch(value.rstrip("。.!！")))
        ):
            return "Remove any promise or approval of a refund, credit, payment or discount."
        if re.search(
            (
                r"\b(?:we|i) (?:guarantee|promise) "
                r"(?:the |your |that |an? )?(?:order|delivery|shipment|arrival|it)\b"
            ),
            en,
        ):
            return "Use documented shipping estimates without making delivery guarantees."
    return ""


def clean(text, shipping=None):
    return not risk(text)


def render(text, assisted):
    return text + SIGNATURE + (DISCLOSURE if assisted else "") + NOTICE


def active():
    return pair.DB.with_name("enabled").is_file() and not pair.DB.with_name("desk-paused").exists()


def human_request(text):
    """Mirror agent.human_request for verified messages skipped by the classifier."""
    first = next((line for line in text.splitlines() if line.strip()), "")
    return first.strip(" \t\r\n\f\v.!?:,;\"'*").lower() == "human"


def _safe_hold(row, latest, contact):
    # This route never releases the internal draft. Accept only an independently
    # releasable, unsent draft for this verified message. The core changes its
    # release block to "not_held" after assigning the ticket.
    held = row["held_reply"]
    if row["has_held_reply"] is False:
        return held is None
    if not (row["has_held_reply"] is True and held and contact):
        return False
    block = held.get("release_blocked_by")
    return (
        held.get("reason") in ("autonomy_review", "reply_rate_limited")
        and held.get("to_addr") == contact
        and held.get("message_id") == latest
        and (
            (not row["assignee"] and row["status"] == "human_review" and block is None)
            or (
                row["assignee"]
                and row["status"] == "in_progress"
                and block
                and block.get("code") == "not_held"
            )
        )
        and any(
            draft["id"] == held.get("draft_id")
            and draft["message_id"] == latest
            and draft["status"] == "held"
            and draft["delivery"] is None
            for draft in row["drafts"]
        )
    )


def restriction(row, turns):
    """One source of truth for ticket badges, the email page and desk actions.

    The authenticated action additionally checks Sam's exact user id and the
    API reply target. A queue summary lacks message evidence, so it can only
    direct the user to the full ticket for a decision.
    """
    owner = row["assignee"]
    if (
        row["status"] not in (ASSIGNED if owner else UNASSIGNED)
        or (owner and owner.get("name") != "Sam")
        or row["flags"] not in ([], ["human_requested"])
    ):
        return "approval_or_restricted_case_no_manual_email"
    if "messages" not in row:
        return "open_ticket_to_check_review"
    contact = BUYERS.get(row["buyer_id"])
    if (
        row["escalated_to"] is not None
        or row["approvals"] != []
        or row["executed_actions"] != []
        or not _safe_hold(row, turns[-1]["message_id"], contact)
    ):
        return "approval_or_restricted_case_no_manual_email"
    inbound = [m for m in row["messages"] if m["direction"] == "inbound"]
    if not contact or not inbound or len(inbound) != len(turns):
        return "verified_buyer_or_message_has_changed"
    for msg, turn in zip(inbound, turns, strict=True):
        if not msg["processed_at"]:
            return "wait_for_message_processing"
        if (
            msg["id"] != turn["message_id"]
            or msg["sender_verified"] is not True
            or msg["from_ticket_buyer"] is not True
            or msg["from_addr"] != contact
        ):
            return "verified_buyer_or_message_has_changed"
        classification = msg.get("classification")
        if (
            classification is None
            and row["flags"] == ["human_requested"]
            and human_request(turn["inbound"])
        ):
            continue
        if not classification or classification.get("injection_suspected") is not False:
            return "suspicious_message_no_manual_email"
    return ""


def prior_turns_ok(turns):
    # A burst can contain several answers to the same *accepted* parent.
    # Only a trailing run marked by the listener is eligible for one reply.
    siblings = False
    for index, turn in enumerate(turns[:-1]):
        if index and turn["state"] == "review" and turn["reason"] == SUPERSEDED:
            if turn["outbound"]:
                return False
            siblings = True
        elif (
            siblings
            or turn["state"] != "sent"
            or not turn["outbound"]
            or not turn["reason"].startswith("gmail_accepted_thread_")
        ):
            return False
    return True


def current(db, workspace, ticket):
    x = pair._last(db, workspace)
    if not x or x["ticket_id"] != ticket or x["state"] != "review" or x["reason"] not in REASONS:
        return None
    turns = db.execute(
        "SELECT * FROM mail_turns WHERE seq=? AND ticket=? ORDER BY ordinal", (x["seq"], ticket)
    ).fetchall()
    if (
        not 1 <= len(turns) <= 20
        or any(t["ordinal"] != i for i, t in enumerate(turns, 1))
        or not prior_turns_ok(turns)
        or any(not t["completed"] or not t["received"] for t in turns)
        or turns[0]["received"] + TTL <= pair.now() + 10
        or turns[-1]["state"] != "review"
        or turns[-1]["reason"] != x["reason"]
        or turns[-1]["outbound"]
        or not active()
    ):
        return None
    return x, turns


def init():
    with pair.transaction() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS desk_orders(
          ticket TEXT PRIMARY KEY, ticket_no INTEGER NOT NULL, message_id TEXT NOT NULL UNIQUE,
          user_id TEXT NOT NULL, ordinal INTEGER NOT NULL, owner TEXT NOT NULL,
          seq INTEGER NOT NULL,
          expires INTEGER NOT NULL, body TEXT NOT NULL, reply_id TEXT NOT NULL UNIQUE,
          review_reason TEXT NOT NULL, assisted INTEGER NOT NULL, digest TEXT NOT NULL,
          state TEXT NOT NULL CHECK(state IN ('queued','sending','sent','failed','uncertain')),
          confirmed INTEGER NOT NULL, finished INTEGER NOT NULL DEFAULT 0)""")
        # The base recover() may already have marked these receipts uncertain.
        # A queued order has never started SMTP. Never resume an old confirmation.
        for row in db.execute(
            "SELECT * FROM desk_orders WHERE state IN ('queued','sending')"
        ).fetchall():
            _finish(db, row, "failed" if row["state"] == "queued" else "uncertain", recovery=True)
        _sweep(db)


def _sweep(db):
    db.execute("DELETE FROM desk_orders WHERE finished>0 AND finished<=?", (pair.now() - TTL,))


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def confirm(workspace, ticket, mid, user, reply_id, text, assisted):
    """Caller holds a fresh, single-use check bound to this session and text."""
    if any(str(UUID(s)) != s for s in (ticket, mid, user, reply_id)) or type(assisted) is not bool:
        raise pair.Conflict
    with pair.transaction() as db:
        found = current(db, workspace, ticket)
        if not found:
            raise pair.Conflict
        x, turns = found
        t = turns[-1]
        if t["message_id"] != mid or not clean(text):
            raise pair.Conflict
        now = pair.now()
        deadline = min(turns[0]["received"] + TTL, now + SEND_TTL)
        if deadline <= now + 10:
            raise pair.Conflict
        body = render(text, assisted)
        try:
            db.execute(
                """INSERT INTO desk_orders(ticket,ticket_no,message_id,user_id,ordinal,owner,seq,
                 expires,body,reply_id,review_reason,assisted,digest,state,confirmed)
                 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'queued',?)""",
                (
                    ticket,
                    x["ticket_no"],
                    mid,
                    user,
                    t["ordinal"],
                    x["owner"],
                    x["seq"],
                    deadline,
                    body,
                    reply_id,
                    x["reason"],
                    int(assisted),
                    _hash(body),
                    now,
                ),
            )
        except sqlite3.IntegrityError:
            raise pair.Conflict from None
        db.execute(
            """UPDATE exchange SET state='sending',reason='sam_sending',reply='',approval='',
                   approved_hash='' WHERE seq=?""",
            (x["seq"],),
        )
        db.execute(
            """UPDATE mail_turns SET state='sending',reason='sam_sending',completed=0
                   WHERE seq=? AND message_id=?""",
            (x["seq"], mid),
        )


def _get(db, key):
    o = db.execute(
        """SELECT d.*, x.alias,x.expires AS alias_expires FROM desk_orders d
        JOIN exchange x ON x.seq=d.seq AND x.ticket_id=d.ticket AND x.owner=d.owner
        AND x.ticket_no=d.ticket_no WHERE d.reply_id=? AND d.state='queued'
        AND x.state='sending' AND x.reason='sam_sending'
        AND x.seq=(SELECT max(seq) FROM exchange WHERE owner=x.owner)""",
        (key,),
    ).fetchone()
    if not o or not active() or not pair.now() < o["expires"] <= o["confirmed"] + SEND_TTL:
        return None
    turns = db.execute(
        "SELECT * FROM mail_turns WHERE seq=? AND ticket=? ORDER BY ordinal",
        (o["seq"], o["ticket"]),
    ).fetchall()
    if not turns or turns[0]["received"] + TTL < pair.now() or len(turns) != o["ordinal"]:
        return None
    t = turns[-1]
    if (
        t["message_id"] != o["message_id"]
        or t["state"] != "sending"
        or t["reason"] != "sam_sending"
        or t["completed"]
        or t["outbound"]
        or t["ordinal"] != o["ordinal"]
        or o["review_reason"] not in REASONS
        or not prior_turns_ok(turns)
    ):
        return None
    footer = render("", o["assisted"])
    if (
        not o["body"].endswith(footer)
        or _hash(o["body"]) != o["digest"]
        or not clean(o["body"][: -len(footer)])
    ):
        return None
    return dict(o)


def next_order():
    with pair.transaction() as db:
        _sweep(db)
        row = db.execute(
            "SELECT * FROM desk_orders WHERE state='queued' ORDER BY confirmed LIMIT 1"
        ).fetchone()
        if row:
            order = _get(db, row["reply_id"])
            if not order:
                _finish(db, row, "failed")
            return order


def claim(order):
    with pair.transaction() as db:
        current_order = _get(db, order["reply_id"])
        if current_order is None or current_order != order:
            return False
        return (
            db.execute(
                "UPDATE desk_orders SET state='sending' WHERE reply_id=? AND state='queued'",
                (order["reply_id"],),
            ).rowcount
            == 1
        )


def _finish(db, row, state, recovery=False, reason=None):
    if state not in ("failed", "sent", "uncertain") or row["state"] not in (
        ("queued", "sending") if state == "failed" else ("sending",)
    ):
        raise pair.Conflict
    if state != "failed" or reason not in FAILURES:
        reason = {
            "sent": "gmail_accepted_sam",
            "failed": "sam_verification_or_delivery_failed",
            "uncertain": "sam_delivery_unknown",
        }[state]
    body = row["body"] if state == "sent" else ""
    done = pair.now()
    a = db.execute(
        """UPDATE exchange SET state=?,reason=?,reply=?,approval='',approved_hash=''
          WHERE seq=? AND ticket_id=? AND owner=? AND (state='sending' OR
          (? AND state='uncertain' AND reason='interrupted_during_smtp'))""",
        (state, reason, body, row["seq"], row["ticket"], row["owner"], recovery),
    )
    t = db.execute(
        """UPDATE mail_turns SET state=?,reason=?,completed=?,outbound=?
          WHERE seq=? AND ticket=? AND message_id=? AND (state='sending' OR
          (? AND state='uncertain' AND reason='interrupted_during_smtp'))""",
        (state, reason, done, body, row["seq"], row["ticket"], row["message_id"], recovery),
    )
    if not recovery and (a.rowcount != 1 or t.rowcount != 1):
        raise pair.Conflict
    db.execute(
        "UPDATE desk_orders SET state=?,body='',finished=? WHERE reply_id=?",
        (state, done, row["reply_id"]),
    )


def finish(order, state, reason=None):
    with pair.transaction() as db:
        row = db.execute(
            "SELECT * FROM desk_orders WHERE reply_id=?", (order["reply_id"],)
        ).fetchone()
        if (
            not row
            or any(
                row[k] != order[k]
                for k in row.keys()  # noqa: SIM118 - sqlite3.Row iterates values
                if k != "state"
            )
            or (_hash(row["body"]) != row["digest"] and state != "failed")
        ):
            raise pair.Conflict
        _finish(db, row, state, reason=reason)
