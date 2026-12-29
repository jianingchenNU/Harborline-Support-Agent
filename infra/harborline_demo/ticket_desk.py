"""Explicit Sam takeover and human approval for one visitor-owned verified review.

The original application handles ownership, case context, AI and reply checking.
Its mock /replies endpoint is deliberately never used for a real email.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sqlite3
import threading

import broker
import desk_policy as policy
import pair
import transcript

VERSION = "compose-v1"
LOCKS = [threading.Lock() for _ in range(128)]
BUYERS = {
    "B-12931": "rita.porter@robinson-and-sons.example",
    "B-17873": "kayleigh.smith@fisher-llc.example",
}
POST = {"/takeover", "/draft-requests", "/reply-check", "/replies"}
POLL = re.compile("/draft-requests/(" + broker.UUID + ")")
TARGET = (
    "Verified original sender (real Gmail). Write in your own words, "
    "in the language of your choice. "
    "Check the text previews issues. Send the reply checks the current text, submits once and ends "
    "this demo conversation. No payments, approvals, private data or links."
)
INSTRUCTION = (
    "Answer the buyer's latest question in the requested language, otherwise use their language. "
    "Use only this ticket's facts. Clearly label planned dates as estimates. "
    "Do not authorize refunds, promise outcomes or include a signature. "
)
MAX_JSON = policy.MAX_JSON


def require(ok, code="review_changed_refresh_the_ticket", status=422):
    if not ok:
        raise broker.Refused(status, code)


def uuid(s):
    return type(s) is str and bool(broker.ID.fullmatch(s))


def block(text):
    return dict(check="real_email", effect="block", detail=text, passage=None, confirmable=None)


def _sam(token):
    u = broker._request(token, "GET", broker.ME)
    require(
        u.get("name") == "Sam" and u.get("roles") == ["supervisor"] and uuid(u.get("user_id")),
        "role_not_permitted",
        403,
    )
    return u["user_id"]


@contextlib.contextmanager
def _session(path, sid, workspace):
    # Serialize the final check/commit with logout, role switch and alias creation.
    # Do not hold this lock over model calls.
    with contextlib.closing(sqlite3.connect(path, timeout=4)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        require(
            db.execute(
                "SELECT 1 FROM visits WHERE sid=? AND workspace=? AND role='sam' AND expires>?",
                (sid, workspace, pair.now()),
            ).fetchone(),
            "unauthenticated",
            401,
        )
        db.execute("""CREATE TABLE IF NOT EXISTS compose_checks(
                   ticket TEXT PRIMARY KEY,sid TEXT NOT NULL,mid TEXT NOT NULL,
                   user_id TEXT NOT NULL,digest TEXT NOT NULL,expires INTEGER NOT NULL)""")
        db.execute("DELETE FROM compose_checks WHERE expires<=?", (pair.now(),))
        yield db


def _context(token, workspace, user, ticket, *, take=False):
    path = broker.TICKETS + "/" + ticket
    log = transcript.read(workspace, ticket)
    if not log:
        raise broker.Refused()
    if log["state"] == "sending":
        raise broker.Refused(422, "reply_already_submitted_check_messages")
    require(log["state"] == "review", "only_a_current_human_review_can_be_taken")
    require(log["desk_available"], "review_expired_or_unavailable_do_not_resend")
    turns = log["turns"]
    row = broker._request(token, "GET", path)
    require(row.get("id") == ticket and row.get("ticket_no") == log["ticket_no"])
    require(
        row["status"] in ("human_review", "awaiting_customer", "in_progress")
        and row["escalated_to"] is None
        and row["has_held_reply"] is False
        and row["held_reply"] is None
        and row["approvals"] == []
        and row["executed_actions"] == []
        and row["flags"] == [],
        "approval_or_restricted_case_no_manual_email",
    )
    contact = BUYERS.get(row["buyer_id"])
    messages = [m for m in row["messages"] if m["direction"] == "inbound"]
    require(
        contact
        and len(messages) == len(turns)
        and messages
        and all(
            m["id"] == t["message_id"]
            and m["sender_verified"] is True
            and m["from_ticket_buyer"] is True
            and m["from_addr"] == contact
            and m["processed_at"]
            for m, t in zip(messages, turns, strict=True)
        ),
        "verified_buyer_or_message_has_changed",
    )
    require(
        not (messages[-1].get("classification") or {}).get("injection_suspected"),
        "suspicious_message_no_manual_email",
    )
    owner = row["assignee"]
    if owner is None:
        require(take and row["status"] != "in_progress", "take_the_ticket_before_writing")
    else:
        require(
            owner.get("user_id") == user
            and owner.get("name") == "Sam"
            and row["status"] == "in_progress",
            "not_ticket_owner",
            403,
        )
    mid = turns[-1]["message_id"]
    dest = broker._request(token, "GET", path + "/reply-target")
    require(
        dest.get("message_id") == mid and dest.get("to_addr") == contact,
        "verified_buyer_or_message_has_changed",
    )
    return row, turns, mid


def _draft(data, mid, requested=None):
    require(
        data.get("message_id") == mid
        and uuid(data.get("id"))
        and (requested is None or requested == data["id"])
        and data.get("status") in ("queued", "ready", "failed"),
        "draft_target_changed",
    )
    return {
        k: data[k]
        for k in ("id", "message_id", "status", "reason", "language", "body_text", "findings")
    }


def _check(token, path, text):
    # Keep the original application's distinction between code warnings and
    # blocking findings. No amount confirmations or fund operations on this route.
    reason = policy.risk(text)
    if reason:
        return dict(findings=[block(reason)], model_check="not_checked", model_findings=[])
    res = broker._request(token, "POST", path + "/reply-check", {"reply_text": text})
    require(
        isinstance(res.get("findings"), list)
        and res.get("model_check") in ("checked", "not_checked")
        and isinstance(res.get("model_findings"), list),
        "text_checks_unavailable",
    )
    findings = []
    for f in res["findings"]:
        require(
            isinstance(f, dict)
            and f.get("effect") in ("block", "warning")
            and isinstance(f.get("detail"), str),
            "text_checks_unavailable",
        )
        item = dict(f)
        if item.get("confirmable") or item.get("check") in (
            "amount_mismatch",
            "unauthorized_discount",
            "unreadable_amount",
            "unapproved_amount",
        ):
            item["effect"] = "block"
            item["confirmable"] = None
            item["detail"] = (
                "Financial commitments are disabled in this demo. Remove the amount or discount."
            )
        findings.append(item)
    if not any(f["effect"] == "block" for f in findings):
        if res["model_check"] != "checked":
            findings.append(
                block(
                    "The model check is unavailable. Nothing was sent. "
                    "Try again later or check the demo budget."
                )
            )
        for f in res["model_findings"]:
            require(
                isinstance(f, dict) and isinstance(f.get("detail"), str), "text_checks_unavailable"
            )
            if f.get("check") != "tone":
                findings.append(
                    block("Check this against the ticket records. " + f["detail"][:400])
                )
    res["findings"] = findings
    return res


def _blocked(result):
    return any(f["effect"] == "block" for f in result["findings"])


def _review_key(text, row, turns):
    # Bind a single-use success to the facts and sender reviewed, not volatile
    # response fields such as read_at or overdue, nor merely the subject or PO.
    context = {
        k: row.get(k)
        for k in (
            "id",
            "ticket_no",
            "status",
            "status_reason",
            "updated_at",
            "assignee",
            "buyer_id",
            "flags",
            "escalated_to",
            "messages",
            "approvals",
            "executed_actions",
            "held_reply",
            "drafts",
            "case_files",
        )
    }
    wire = json.dumps(
        [VERSION, text, context, turns],
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(wire).hexdigest()


def _dispatch(method, target, body, workspace, role, token, ticket, suffix, visitors, sid):
    require(role == "sam", "role_not_permitted", 403)
    path = broker.TICKETS + "/" + ticket
    poll = POLL.fullmatch(suffix)
    require(
        target == path + suffix
        and uuid(ticket)
        and len(body) <= (MAX_JSON if suffix in ("/reply-check", "/replies") else broker.MAX_BODY)
        and (
            (method == "GET" and not body and (poll or suffix == "/reply-target"))
            or (method == "POST" and suffix in POST)
        ),
        "this_action_is_disabled_for_real_email",
    )
    if suffix == "/takeover":
        require(not body, "validation_error")
    data = broker._body(body) if body else {}

    def call(method, url, obj=None):
        return broker._request(token, method, url, obj)

    with LOCKS[int(ticket[:4], 16) % len(LOCKS)]:
        with _session(visitors, sid, workspace):
            pass
        user = _sam(token)
        row, turns, mid = _context(token, workspace, user, ticket, take=suffix == "/takeover")
        if suffix == "/takeover":
            if row["assignee"] is None:
                with _session(visitors, sid, workspace):
                    with pair.transaction() as db:
                        require(policy.current(db, workspace, ticket))
                    result = call("POST", target)
                require(
                    result["assignee_id"] == user
                    and result["ticket_id"] == ticket
                    and result["open_approvals"] == [],
                    "takeover_changed_refresh_the_ticket",
                )
                row, _, _ = _context(token, workspace, user, ticket)
            return dict(ticket_id=ticket, status=row["status"], assignee_id=user, open_approvals=[])
        if suffix == "/reply-target":
            return dict(message_id=mid, to_addr=TARGET)
        if poll:
            proposal = _draft(call("GET", target), mid, poll[1])
            if proposal["status"] == "ready":
                # The original guard uses the evidence of the latest AI draft.
                # A new set of facts must not use an older text check.
                with _session(visitors, sid, workspace) as db:
                    db.execute("DELETE FROM compose_checks WHERE ticket=?", (ticket,))
            return proposal
        if suffix == "/draft-requests":
            instruction = data.get("instruction", "")
            require(
                set(data) <= {"instruction"}
                and isinstance(instruction, str)
                and len(instruction) <= 500
                and not re.search(
                    r"[\x00-\x08\x0b-\x1f@]|https?://|[0-9]{6}|sk-ant-", instruction, re.I
                ),
                "use_a_short_instruction_without_personal_details",
            )
            with _session(visitors, sid, workspace) as db:
                db.execute("DELETE FROM compose_checks WHERE ticket=?", (ticket,))
            prompt = (
                INSTRUCTION + instruction if len(INSTRUCTION + instruction) <= 500 else instruction
            )
            return _draft(call("POST", target, {"instruction": prompt}), mid)
        text = data.get("reply_text")
        require(isinstance(text, str) and text.strip(), "validation_error")
        text = text.replace("\r\n", "\n").strip()
        key = _review_key(text, row, turns)
        if suffix == "/reply-check":
            require(set(data) == {"reply_text"}, "validation_error")
            with _session(visitors, sid, workspace) as db:
                db.execute("DELETE FROM compose_checks WHERE ticket=?", (ticket,))
            result = _check(token, path, text)
            if not _blocked(result):
                with _session(visitors, sid, workspace) as db:
                    db.execute(
                        "INSERT OR REPLACE INTO compose_checks VALUES(?,?,?,?,?,?)",
                        (ticket, sid, mid, user, key, pair.now() + policy.CHECK_TTL),
                    )
            return result
        # This is the existing React form's explicit 'Send the reply' action.
        require(
            suffix == "/replies"
            and set(data)
            <= {"message_id", "reply_id", "reply_text", "confirmed_amounts", "suggestion_id"}
            and data.get("message_id") == mid
            and uuid(data.get("reply_id"))
            and data.get("confirmed_amounts") == [],
            "only_the_verified_latest_sender_is_allowed",
        )
        suggestion = data.get("suggestion_id")
        if suggestion is not None:
            require(uuid(suggestion), "validation_error")
            ref = _draft(call("GET", path + "/draft-requests/" + suggestion), mid, suggestion)
            require(ref.get("status") == "ready" and ref.get("body_text"), "draft_not_ready")
        with _session(visitors, sid, workspace) as db:
            checked = (
                db.execute(
                    "DELETE FROM compose_checks WHERE ticket=? AND sid=? AND mid=? AND "
                    "user_id=? AND digest=? AND expires>?",
                    (ticket, sid, mid, user, key, pair.now()),
                ).rowcount
                == 1
            )
        # An explicit send is a request to check and deliver exactly this body.
        # If the preview is stale or never ran, run the same checks inline.
        if not checked:
            result = _check(token, path, text)
            if _blocked(result):
                raise broker.Refused(422, "reply_text_rejected", findings=result["findings"])
        require(_sam(token) == user)
        fresh, fresh_turns, latest = _context(token, workspace, user, ticket)
        require(
            latest == mid and key == _review_key(text, fresh, fresh_turns),
            "ticket_changed_review_the_latest_message",
        )
        with _session(visitors, sid, workspace):
            policy.confirm(
                workspace, ticket, mid, user, data["reply_id"], text, suggestion is not None
            )
        return dict(draft_id=data["reply_id"], status="released", send_enqueued=True)


def route(*args):
    try:
        return 200, broker.JSON, broker._encode(_dispatch(*args)), []
    except broker.Refused as exc:
        return exc.status, broker.JSON, broker._encode(exc.answer), []
    except pair.Conflict:
        return 422, broker.JSON, broker._encode({"error": "review_changed_refresh_the_ticket"}), []
    except Exception:
        return 503, broker.JSON, b'{"error":"demo_not_ready"}', []
