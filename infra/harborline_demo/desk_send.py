"""One-shot delivery of a Sam-confirmed reply to a verified, held Gmail turn.

Do not accept a recipient, destination header, or mail id from the console.
Resolve the original envelope again in read-only IMAP, cross-check the
listener's private claims, the complete receipt ledger and the ticket. No
replayed webhook, model call, release of a simulated draft or SMTP retry.
"""

import asyncio
import contextlib
import hmac
import re
from email import policy as mail_policy
from email.parser import BytesHeaderParser, BytesParser
from uuid import UUID

import desk_policy as policy


class _Blocked(Exception):
    """Only a fixed local reason code may leave the listener."""


@contextlib.contextmanager
def _stage(reason):
    try:
        yield
    except Exception:
        raise _Blocked(reason) from None


def _need(value):
    if not value:
        raise ValueError("manual delivery unavailable")


def _active(app, o):
    _need(app.b.ACTIVE.is_file() and policy.active())
    _need(type(o["expires"]) is int and app.pair.now() < o["expires"])


def _snapshot(app, o):
    _active(app, o)
    _need(app.pair.ALIAS.fullmatch(o["alias"]) and re.fullmatch("[a-f0-9]{64}", o["owner"]))
    _need(type(o["ordinal"]) is int and 1 <= o["ordinal"] <= 20)
    _need(type(o["ticket_no"]) is int and o["ticket_no"] > 0)
    for key in ("ticket", "message_id", "user_id", "reply_id"):
        _need(str(UUID(o[key])) == o[key])
    with app.pair.transaction() as db:
        row = db.execute(
            """SELECT seq FROM exchange WHERE alias=? AND owner=?
            AND ticket_id=? AND ticket_no=? AND expires=? AND state='sending'
            AND reason='sam_sending'""",
            (o["alias"], o["owner"], o["ticket"], o["ticket_no"], o["alias_expires"]),
        ).fetchone()
        _need(row)
        turns = [
            dict(r)
            for r in db.execute(
                """SELECT ordinal,message_id,subject,inbound,
            received,state,reason,outbound,completed FROM mail_turns
            WHERE seq=? AND ticket=? ORDER BY ordinal LIMIT 21""",
                (row[0], o["ticket"]),
            )
        ]
    now = app.pair.now()
    _need(len(turns) == o["ordinal"] and turns[-1]["message_id"] == o["message_id"])
    _need(o["expires"] <= turns[0]["received"] + app.transcript.TTL)
    _need(policy.prior_turns_ok(turns))
    for index, turn in enumerate(turns, 1):
        _need(
            turn["ordinal"] == index
            and now - app.transcript.TTL < turn["received"] <= now
            and o["alias_expires"] - app.b.LIFETIME <= turn["received"] < o["alias_expires"]
        )
        if index == o["ordinal"]:
            _need(
                turn["state"] == "sending"
                and turn["reason"] == "sam_sending"
                and not turn["outbound"]
            )
        else:
            _need(turn["completed"])
    return turns


async def _messages(linked, o):
    """Only existing app_listener grants; never read hidden credentials or expand rights."""
    import asyncpg

    con = await asyncpg.connect(linked.dsn, timeout=4, command_timeout=4)
    try:
        async with con.transaction(readonly=True):
            staff = await con.fetchval("""SELECT has_column_privilege(
                current_user,'app.tickets','assignee_id','SELECT')""")
            # On the original release only the gateway may read the assignee.
            # It attests Sam at confirmation. Check it again here if permitted.
            staff_clause = " AND t.assignee_id=$3" if staff else ""
            args = (UUID(o["ticket"]), o["ticket_no"]) + ((o["user_id"],) if staff else ())
            select_inbound = """SELECT m.id,m.message_id,m.in_reply_to,m.body_text,
                   m.from_addr,m.buyer_id,m.processed_at IS NOT NULL AS done,
                   (m.sender_verified AND m.buyer_id=t.buyer_id) AS verified,
                   m.classification->>'injection_suspected' AS injection,
                   (t.flags='["human_requested"]'::jsonb AND m.classification IS NULL)
                       AS human_requested
                FROM app.tickets t JOIN app.messages m ON m.ticket_id=t.id
                WHERE t.id=$1 AND t.ticket_no=$2 AND t.status IN ('in_progress','resolved')
                  AND t.flags IN ('[]'::jsonb,'["human_requested"]'::jsonb)
                  AND t.escalated_to IS NULL
                  AND m.direction='inbound'"""
            rows = await con.fetch(select_inbound + staff_clause + " LIMIT 21", *args)
            return [dict(r) for r in rows]
    finally:
        await con.close(timeout=2)


def _ticket(app, linked, o, turns):
    rows = asyncio.run(_messages(linked, o))
    matched = {str(row["id"]): row for row in rows}
    _need(len(matched) == len(rows) == len(turns))
    parent = None
    buyer = None
    ordered = []
    for turn in turns:
        msg = matched[turn["message_id"]]
        _need(
            msg["done"] is True
            and msg["verified"] is True
            and (
                msg["injection"] == "false"
                or (
                    msg["injection"] is None
                    and msg.get("human_requested") is True
                    and policy.human_request(turn["inbound"])
                    and policy.human_request(msg["body_text"])
                )
            )
            and msg["in_reply_to"] == parent
        )
        actual = (msg["buyer_id"], msg["from_addr"])
        _need(actual in app.BUYERS.values() and (buyer is None or actual == buyer))
        buyer = actual
        parent = msg["message_id"]
        ordered.append(msg)
    return ordered


def _search(m, client, *args):
    data = m._request(client, "SEARCH", None, *args)
    _need(len(data) == 1 and type(data[0]) is bytes and len(data[0]) <= 256)
    parts = data[0].split()
    _need(all(uid.isdigit() and 0 < int(uid) < 2**32 for uid in parts))
    ids = sorted(int(uid) for uid in parts)
    _need(len(set(ids)) == len(ids))
    return ids


def _claims(app, o, turns, records, client):
    """Match every inbox UID by the private keyed id, never by matching a subject."""
    m = app.mailio
    with app.old.private() as db:
        valid, cursor, seed = db.execute(
            "SELECT validity,cursor,seed FROM mailbox WHERE id=1"
        ).fetchone()
    _need(valid == m._select(client)[0] and 0 < cursor < 2**32)
    ids = _search(m, client, "TO", app.pair.ADDRESS.format(o["alias"]))
    _need(len(ids) == len(turns) and ids[-1] <= cursor)

    def digest(value):
        return hmac.new(seed, value.encode(), "sha256").hexdigest()

    inbox = []
    for index, (uid, turn, rec) in enumerate(zip(ids, turns, records, strict=True)):
        _active(app, o)
        raw = m._fetch(client, uid, True)
        _need(raw)
        msg = BytesHeaderParser(policy=mail_policy.default).parsebytes(raw)
        ident = m._identity(msg, following=bool(index))
        _need(ident and ident[0] == o["alias"])
        thread = m._reply_headers(msg, ident) if index else None
        topic = m.normalized_subject(m._one(msg, "Subject"))
        _need(
            not index
            or (thread and ident[1] == inbox[0]["identity"][1] and topic == inbox[0]["topic"])
        )
        mid = digest("id:" + ident[2])
        sender = digest("from:" + app.old.who(ident[1]))
        _need(rec["message_id"] == app.dialog.internal(mid))
        with app.old.private() as db:
            claim = db.execute(
                "SELECT ts,result FROM claims WHERE mid=? AND sender=?", (mid, sender)
            ).fetchone()
        _need(
            claim
            and claim[1] == ("sent" if turn["state"] == "sent" else "review")
            and turn["received"] <= claim[0] <= min(turn["received"] + 15, app.pair.now())
        )
        inbox.append(dict(identity=ident, thread=thread, topic=topic, mid=mid, sender=sender))
    # Reparse only the current incoming body. The verified object, never an
    # address or a Message-ID supplied by a caller, is what mailio.send gets.
    last = inbox[-1]
    raw = m._fetch(client, ids[-1], False)
    _need(raw)
    mail = m._plain(
        raw, last["identity"], (lambda *args: args == last["thread"]) if last["thread"] else None
    )
    _need(m.verified(mail) and bool(mail.parent_mid) == bool(last["thread"]))
    return mail, inbox, valid, ids


def _content(app, linked, mail, turn, record):
    subject = app.ai._clean(linked.guards, mail.subject) if mail.subject else ""
    raw = mail["text"]
    full = app.linked_text(linked.guards, mail, raw)
    content = (
        raw if mail.parent_mid else raw.removeprefix("Subject: " + mail.subject.strip() + "\n\n")
    )
    clean = app.ai._clean(linked.guards, content)
    _need(clean and full and turn["inbound"] == clean and turn["subject"] == subject)
    (ref,) = (
        key
        for key, value in app.BUYERS.items()
        if value == (record["buyer_id"], record["from_addr"])
    )
    if mail.parent_mid:
        full = app.order_context.normalize_followup(full, ref, record["buyer_id"])
    _need(full and record["body_text"].replace("\r\n", "\n").rstrip("\n") == full)


def _select_sent(client):
    """Gmail exposes localised folder names via the IMAP special-use flag."""
    if client.select('"[Gmail]/Sent Mail"', readonly=True)[0] == "OK":
        return
    result, folders = client.list('""', "*")
    _need(result == "OK")
    candidates = []
    for entry in folders:
        if type(entry) is not bytes or len(entry) > 2048 or not entry.isascii():
            continue
        # Preserve IMAP's original wire quoting and modified UTF-7. Never pass
        # arbitrary unquoted controls, literals or additional command arguments.
        found = re.fullmatch(
            rb'\(([^()\r\n]*)\)\s+(?:NIL|"[^"\r\n]*")\s+("(?:[^"\\\x00-\x1f\x7f]|\\["\\])*"'
            rb"|[a-zA-Z0-9./&,+_-]+)",
            entry,
        )
        if found and rb"\sent" in found[1].lower().split():
            candidates.append(found[2].decode("ascii"))
    _need(len(candidates) == 1 and client.select(candidates[0], readonly=True)[0] == "OK")


def _chain(app, o, client, mail, inbox, turns):
    """Verify all earlier accepted outbound parents and reject any existing answer."""
    m = app.mailio
    _select_sent(client)
    chain = []
    for pos, item in enumerate(inbox):
        _active(app, o)
        _, sender, mid = item["identity"]
        _need(m._ID.fullmatch(mid))
        if pos:
            _need(chain and item["thread"][3] == chain[-1])
        ids = _search(m, client, "HEADER", "In-Reply-To", '"' + mid + '"')
        if pos + 1 == len(inbox) or turns[pos]["reason"] == policy.SUPERSEDED:
            # No sibling may have received a separate answer. Its successor
            # must reference the same verified parent, never the sibling.
            _need(not ids)
            continue
        (uid,) = ids
        raw = m._fetch(client, uid, False)
        _need(raw)
        sent = BytesParser(policy=mail_policy.default).parsebytes(raw)
        parent = inbox[pos + 1]["thread"][3]
        refs = m._one(sent, "References").split()
        _need(
            not sent.defects
            and not any(k in sent for k in ("Cc", "Bcc", "Resent-To"))
            and m._address(sent, "From") == m.ACCOUNT
            and m._address(sent, "To") == sender
            and m._address(sent, "Reply-To") == app.pair.ADDRESS.format(o["alias"])
            and m._one(sent, "Message-ID") == parent
            and m._one(sent, "In-Reply-To") == mid
            and m._one(sent, "Auto-Submitted") == "auto-replied"
            and m.normalized_subject(m._one(sent, "Subject")) == item["topic"]
            and refs in ([*chain, mid], [*chain[-1:], mid])
            and sent.get_content_type() == "text/plain"
            and not sent.is_attachment()
        )
        body = sent.get_content(errors="strict").replace("\r\n", "\n").removesuffix("\n")
        _need(not sent.defects and body == turns[pos]["outbound"])
        chain = [*refs, parent]
    if chain:
        _need(mail.parent_mid == chain[-1])
        mail.bind_ancestry(lambda refs: list(refs) == chain)


def _resolve(app, linked, password, o):
    _need(linked.linked is True and linked.host == "api")
    turns = _snapshot(app, o)
    with _stage("sam_output_check_failed"):
        body = o["body"]
        _need(
            app.mailio.manual_body(body)
            and "@" not in body
            and not linked.guards.pii(body, recipient=None)
            and not linked.guards.injection(body).suspected
        )
    with _stage("sam_ticket_check_failed"):
        records = _ticket(app, linked, o, turns)
    m = app.mailio
    with _stage("sam_mailbox_check_failed"):
        client = m._imap(password)
    try:
        with _stage("sam_mailbox_check_failed"):
            mail, inbox, valid, ids = _claims(app, o, turns, records, client)
        with _stage("sam_ticket_check_failed"):
            _content(app, linked, mail, turns[-1], records[-1])
        with _stage("sam_thread_check_failed"):
            _chain(app, o, client, mail, inbox, turns)
        with _stage("sam_mailbox_check_failed"):
            _need(m._select(client)[0] == valid)
            _need(_search(m, client, "TO", app.pair.ADDRESS.format(o["alias"])) == ids)
    finally:
        m._close_imap(client)
    with _stage("sam_ticket_check_failed"):
        _need(_ticket(app, linked, o, turns) == records and _snapshot(app, o) == turns)
    return mail, inbox[-1]["mid"], inbox[-1]["sender"]


def advance(app, linked, password):
    """One queue item per poll. Both independent claims commit before submission."""
    o = policy.next_order()
    if not o:
        return
    state = "failed"
    reason = "sam_verification_failed"
    locked = False
    try:
        mail, mid, sender = _resolve(app, linked, password, o)
        reason = "sam_claim_failed"
        _active(app, o)
        _need(app.mailio.verified(mail) and policy.claim(o))
        with app.old.private() as db:
            _need(
                db.execute(
                    """UPDATE claims SET result='sending'
                WHERE mid=? AND sender=? AND result='review'""",
                    (mid, sender),
                ).rowcount
                == 1
            )
        locked = True
        outbound_id = app.mailio.new_thread_id()
        _active(app, o)
        reason = "sam_transport_failed"
        state = "uncertain"
        try:
            app.mailio.send(password, mail, o["body"], thread_id=outbound_id, manual=True)
        except app.mailio.MailError as exc:
            if exc.code != "smtp_send":
                state = "failed"
        else:
            state = "sent"
    except _Blocked as exc:
        reason = str(exc)
    except Exception:  # noqa: S110 - only the fixed reason may be recorded
        # No addresses, private headers or remote exception text in diagnostics.
        pass
    finally:
        if locked:
            with contextlib.suppress(Exception):
                app.update(None, state, "sam_manual", mid=mid)
        if state == "failed":
            policy.finish(o, state, reason=reason)
        else:
            policy.finish(o, state)
