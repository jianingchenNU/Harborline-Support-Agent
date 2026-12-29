"""Read model for real-email tickets in the existing Harborline console.

The mail worker's receipts are the authority for Gmail. The simulation remains
the authority for drafts, checks and classifications. Never join on an order,
subject, array position, most recent alias or an address supplied by a client.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

import desk_policy
import pair
import transcript

_REQUEST = contextvars.ContextVar("mail_view", default=None)
_DETAIL = re.compile(r"/v1/tickets/([a-f0-9-]{36})(/events)?")
_LABELS = {
    "review": "Held for review. No reply went to Gmail",
    "limited": "Demo limit reached. No reply went to Gmail",
    "failed": "Email processing failed. No confirmed reply",
    "uncertain": "Gmail acceptance unknown. Check the mailbox before retrying",
    "expired": "The reply window expired",
    "sent": "Gmail accepted the reply",
    "received": "Email received",
    "analyzing": "Checking the latest email",
    "ready": "Waiting for a decision",
    "queued": "Reply queued",
    "sending": "Submitting the reply to Gmail",
}
_PENDING = {"received", "analyzing", "queued", "sending"}
_ACTUAL = "Harborline Demo"
_CUSTOMER = "Verified sender (address hidden)"
_ISSUES = {
    "approval_or_restricted_case_no_manual_email": "Restricted ticket or pending approval",
    "verified_buyer_or_message_has_changed": "No matching verified buyer and email history",
    "wait_for_message_processing": "Checking the latest message. Please refresh shortly",
    "suspicious_message_no_manual_email": "Message screening did not clear this request",
}


@contextlib.contextmanager
def scope(workspace, role):
    """One request only, including the broker's pre-pagination queue filters."""
    token = _REQUEST.set((workspace, role))
    try:
        yield
    finally:
        _REQUEST.reset(token)


def _stamp(seconds):
    return datetime.fromtimestamp(seconds, UTC).isoformat().replace("+00:00", "Z")


def _times(row, offset, *keys):
    # Only known structural timestamps. Dates in the order data and the
    # model's text are evidence and must never be shifted.
    if type(offset) is not int:
        return
    for name in keys:
        value = row.get(name)
        if value:
            original = datetime.fromisoformat(value.replace("Z", "+00:00"))
            row[name] = (original - timedelta(seconds=offset)).isoformat()


def _label(state, reason=""):
    if state == "review" and reason in desk_policy.ERP_HOLDS:
        return desk_policy.ERP_HOLDS[reason] + ". No reply went to Gmail"
    if state == "review" and reason == desk_policy.SUPERSEDED:
        return "Grouped with the latest question. No separate reply"
    if state == "sent" and reason == "gmail_accepted_sam":
        return "Gmail accepted Sam's reply"
    if state == "sending" and reason == "sam_sending":
        return "Submitting Sam's checked reply to Gmail"
    return _LABELS.get(state, "No confirmed Gmail result")


def _summary(row, mail, sam):
    state = mail["state"]
    offset = mail.get("offset")
    _times(row, offset, "created_at", "updated_at", "sla_due_at", "read_at")
    turns = mail["turns"]
    if turns:
        first, latest = turns[0], turns[-1]
        if first["ordinal"] == 1 and first["received"]:
            row["created_at"] = _stamp(first["received"])
        when = latest["completed"] or latest["received"]
        if when and not (state == "review" and row.get("assignee")):
            row["updated_at"] = _stamp(when)
    flags = row.setdefault("flags", [])
    reason = mail.get("reason", "")
    protected = row.get("status") in ("escalated", "awaiting_approval", "closed")
    review = state == "review" and not protected
    checking = (
        sam
        and review
        and mail.get("desk_available") is True
        and turns
        and turns[0]["ordinal"] == 1
        and turns[-1]["state"] == "review"
    )
    issue = desk_policy.restriction(row, turns) if checking else ""
    if issue == "open_ticket_to_check_review":
        flags.append("Real email · Open ticket to check reply options")
    elif checking and not issue:
        if row.get("assignee"):
            flags.append("Real email · Check the text is optional")
            flags.append(
                "Send the reply confirms one email to the verified sender after checks pass"
            )
        else:
            flags.append("Real email · Take ticket to review and reply as Sam")
    else:
        flags.append("Real email · Read only")
        if state == "review" and sam and turns:
            if issue:
                flags.append(_ISSUES[issue])
            elif protected or reason not in desk_policy.REASONS:
                flags.append("This review does not allow a manual email")
            elif (
                turns[0]["ordinal"] != 1
                or turns[0]["received"] + desk_policy.TTL <= pair.now() + 10
            ):
                flags.append("The four-hour reply window has closed")
            elif desk_policy.active():
                flags.append("Only the current email address can receive a manual reply")
            else:
                flags.append("Manual replies are temporarily unavailable")
    if not turns:
        flags.append("Email content unavailable")
    elif turns[0]["ordinal"] > 1:
        flags.append("Earlier email records have expired")
    if type(offset) is not int:
        flags.append("Internal records use the demo clock")
    # The existing console's internal Release/Discard buttons write to its
    # simulated outbox. The only real review route uses a fresh checked text.
    row["has_held_reply"] = False
    if row.get("waits_for") == "held_reply":
        row["waits_for"] = None
    if protected:
        # Preserve existing adjudication and compliance routing.
        flags.append(_label(state, reason))
        return
    row["status_reason"] = _label(state, reason)
    if state == "sent":
        # A stale 'needs_info' only means the *internal* draft asked for
        # details. An information request must have gone out via Gmail.
        if (
            row.get("status") != "awaiting_customer"
            or not turns
            or reason.endswith("shipping_summary")
            or reason == "gmail_accepted_sam"
        ):
            row["status"] = "resolved"
        row.update(waits_for=None, new_message=False, overdue=False)
    elif state in _PENDING or (review and row.get("assignee")):
        row.update(status="in_progress", waits_for=None)
    else:
        row.update(status="human_review", waits_for="review" if not row.get("assignee") else None)


def prepare(rows, special, queue):
    """Used inside broker._tickets before computing counts, filters and pages."""
    current = _REQUEST.get()
    if current is None:
        return
    workspace, role = current
    for ticket, row in rows.items():
        mail = transcript.read(workspace, ticket)
        if mail is None:
            continue
        if ticket != row["id"] or row["ticket_no"] != mail["ticket_no"]:
            raise ValueError("inconsistent email ticket")
        _summary(row, mail, role == "sam")
        if queue == "review":
            if row["status"] == "human_review" and not row.get("assignee"):
                special.add(ticket)
            else:
                special.discard(ticket)


def _outgoing(turn):
    # MessageCard labels *every* outbound item "Sent". Only the confirmed
    # receiver-bound body is entitled to that direction, never the draft.
    when = _stamp(turn["completed"])
    subject = turn.get("outbound_subject")
    if subject is None:
        topic = turn["subject"]
        if turn["ordinal"] > 1:
            topic = re.sub(r"^(?:re\s*:\s*)+", "", topic.lstrip(), count=1, flags=re.I | re.ASCII)
        subject = "Re: " + topic if topic else "Re:"
    return dict(
        id=str(uuid5(UUID(turn["message_id"]), "gmail-accepted")),
        direction="outbound",
        channel="email",
        from_addr=_ACTUAL,
        to_addrs=[_CUSTOMER],
        subject=subject,
        body_text=turn["outbound"],
        body_en=None,
        translated=False,
        # Sam can compose in any language or mix languages. The receipt does
        # not carry a language tag, and the draft language may be different.
        language=None if turn.get("reason") == "gmail_accepted_sam" else "en",
        received_at=when,
        processed_at=when,
        sender_verified=None,
        from_ticket_buyer=None,
        verification_reasons=[],
        classification=None,
        attachments=[],
    )


def _detail(row, mail, turns, sam):
    _summary(row, mail, sam)
    offset = mail.get("offset")
    row["held_reply"] = None
    if not sam:
        # A role switch must not turn a finance view into an inbox.
        row.update(messages=[], drafts=[], held_reply=None, has_held_reply=False)
        row["flags"].append("Sign in as Sam to read email")
        return
    projected = []
    incoming = {m["id"]: m for m in row.get("messages", []) if m["direction"] == "inbound"}
    matched = set()
    # The original API may have extra simulated inbound emails or outbound
    # entries. Render only the intersection, in authenticated receipt order.
    for turn in mail["turns"]:
        msg = incoming.get(turn["message_id"])
        if not msg:
            if "Email records are incomplete" not in row["flags"]:
                row["flags"].append("Email records are incomplete")
            continue
        matched.add(msg["id"])
        _times(msg, offset, "received_at", "processed_at")
        msg.update(
            from_addr=_CUSTOMER,
            to_addrs=[_ACTUAL],
            body_en=None,
            translated=False,
            subject=turn["subject"],
            body_text=turn["inbound"],
            attachments=[],
        )
        if turn["received"]:
            msg["received_at"] = _stamp(turn["received"])
        projected.append(msg)
        if turn and turn["state"] == "sent" and turn["completed"] and turn["outbound"]:
            projected.append(_outgoing(turn))
    row["messages"] = projected
    # HeldReplySection offers "Release again" for a released draft with no
    # delivery. Such a draft belongs to a simulated send, never this thread.
    row["drafts"] = [
        d
        for d in row.get("drafts", [])
        if d["message_id"] in matched and d.get("status") != "released"
    ]
    for draft in row["drafts"]:
        # The text the model wrote may differ from the screened email.
        # Even a verbatim match is not a second transmission.
        draft["delivery"] = None
        _times(draft, offset, "created_at")
        turn = turns.get(draft["message_id"])
        result = "Internal draft"
        if turn and turn["draft_id"] == draft["id"]:
            if turn.get("reason") in ("gmail_accepted_sam", "sam_sending"):
                result += " · Sam wrote a separate reply"
            else:
                result += " · " + (
                    "See Messages for the Gmail reply"
                    if turn["state"] == "sent" and turn["outbound"]
                    else _label(turn["state"], turn.get("reason"))
                )
        draft["subject"] = result
    for approval in row.get("approvals", []):
        _times(approval, offset, "requested_at", "due_at", "decided_at")
    for action in row.get("executed_actions", []):
        _times(action, offset, "at")
    for case in (row.get("case_files") or {}).get("items") or []:
        _times(case, offset, "created_at")


def _events(data, mail, turns):
    """Annotate immutable event IDs in place. No fabricated events or cursors."""
    by_draft = {t["draft_id"]: t for t in turns.values() if t["draft_id"]}
    for event in data["items"]:
        _times(event, mail.get("offset"), "at")
        kind = event["type"]
        payload = event["payload"]
        _times(payload, mail.get("offset"), "sla_due_at", "sla_due_at_from", "sla_due_at_to")
        if kind == "message.received":
            turn = turns.get(payload.get("message_id"))
            if turn and turn["received"]:
                event["at"] = _stamp(turn["received"])
            if "rfc_message_id" in payload:
                payload["internal_message_id"] = payload.pop("rfc_message_id")
        elif kind in {
            "reply.sent",
            "message.holding_reply_sent",
            "reply.failed",
            "message.reply_uncertain",
            "message.holding_reply_uncertain",
            "message.holding_reply_failed",
        }:
            event["type"] = "demo.outbox_recorded"
            payload["demo_event"] = kind
            turn = by_draft.get(payload.get("draft_id"))
        elif kind == "ticket.status_changed":
            event["type"] = "demo.status_changed"
            payload["scope"] = "Internal workflow"
            continue
        else:
            continue
        if (
            turn
            and kind != "message.received"
            and turn.get("reason") in ("sam_sending", "gmail_accepted_sam")
        ):
            payload["email_result"] = "Internal draft only. Sam handled the email separately."
            continue
        payload["email_result"] = (
            _label(turn["state"], turn.get("reason")) if turn else "No matching Gmail receipt"
        )
        if turn and turn["completed"]:
            payload["email_result_at"] = _stamp(turn["completed"])


def project(workspace, role, target, content):
    """Apply only to successful broker GETs after ownership and role checks.

    Lists use prepare() inside the broker. Never fall back to unprojected
    simulator responses after a transcript error.
    """
    match = _DETAIL.fullmatch(target.partition("?")[0])
    if not match:
        return content
    ticket, events = match.groups()
    mail = transcript.read(workspace, ticket)
    if mail is None:
        return content
    if role not in {"sam", "fei"}:
        raise ValueError("unexpected role")
    turns = {turn["message_id"]: turn for turn in mail["turns"] if turn["message_id"]}
    if len(turns) != sum(bool(t["message_id"]) for t in mail["turns"]):
        raise ValueError("duplicate receipt")
    data = json.loads(content)
    if events:
        _events(data, mail, turns)
    else:
        if data["id"] != ticket or data["ticket_no"] != mail["ticket_no"]:
            raise ValueError("inconsistent email ticket")
        _detail(data, mail, turns, role == "sam")
    return json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode()
