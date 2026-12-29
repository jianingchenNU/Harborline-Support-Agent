"""Bind each active correspondence to its verified envelope and last delivered parent.

Only keyed tags, the public sample order and internal ticket references survive.
An SMTP retry, guessed alias, or user-supplied ticket reference cannot start a turn.
"""

import contextlib
import hmac
import json
import re
import sqlite3
from types import SimpleNamespace
from uuid import UUID

import bridge as b
import desk_policy
import listener as old
import mailio
import pair

OPEN = "gmail_accepted_thread_"


def _tag(db, *fields):
    key = db.execute("SELECT seed FROM mailbox WHERE id=1").fetchone()[0]
    return hmac.new(
        key, json.dumps(fields, ensure_ascii=True).encode("ascii"), "sha256"
    ).hexdigest()


def init():
    with old.private() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS ref_chains(
            alias_key TEXT PRIMARY KEY, proof TEXT NOT NULL, expires INTEGER NOT NULL)""")
        db.execute("DELETE FROM ref_chains WHERE expires<=?", (b.now(),))
        db.execute("""CREATE TABLE IF NOT EXISTS live_threads(
            alias_key TEXT PRIMARY KEY, expires INTEGER NOT NULL, proof TEXT NOT NULL,
            ticket_id TEXT NOT NULL UNIQUE, ticket_no INTEGER NOT NULL, ref TEXT NOT NULL,
            history TEXT NOT NULL)""")
        db.execute("DELETE FROM live_threads WHERE expires<=?", (b.now(),))


def remember(mail, parent, ticket, ref, history):
    """Called only after SMTP success, before publishing a sent state."""
    with pair.transaction() as db:
        row = db.execute(
            """SELECT expires FROM exchange WHERE alias=? AND ticket_id=? AND ticket_no=?
                          AND state='sending' AND expires>?""",
            (mail["alias"], str(ticket[0]), ticket[1], b.now()),
        ).fetchone()
        if not row or len(history) >= 20:
            return False
        expires = row["expires"]
    with old.private() as db:
        key = _tag(db, "alias", mail["alias"])
        proof = _tag(
            db,
            "parent",
            mail["alias"],
            mail["sender"],
            mailio.normalized_subject(mail.subject),
            parent,
            str(ticket[0]),
            ticket[1],
            ref,
            history,
        )
        db.execute("DELETE FROM live_threads WHERE expires<=?", (b.now(),))
        db.execute(
            """INSERT INTO live_threads VALUES(?,?,?,?,?,?,?)
                      ON CONFLICT(alias_key) DO UPDATE SET
                        history=excluded.history, proof=excluded.proof
                      WHERE ticket_id=excluded.ticket_id AND ticket_no=excluded.ticket_no
                        AND ref=excluded.ref AND expires=excluded.expires""",
            (key, expires, proof, str(ticket[0]), ticket[1], ref, json.dumps(history)),
        )
        if db.execute("SELECT changes()").fetchone()[0] != 1:
            return False
        proof = _tag(db, "chain", key, (*mail.references, mail["message_id"], parent))
        db.execute("INSERT OR REPLACE INTO ref_chains VALUES(?,?,?)", (key, proof, expires))
        return True


def _active(db, alias, *, overlapping=False):
    return db.execute(
        """SELECT x.ticket_id,x.ticket_no,x.expires FROM exchange x
         WHERE x.alias=? AND x.expires>? AND x.state=? AND x.reason IN (?,?)
         AND x.seq=(SELECT max(seq) FROM exchange WHERE owner=x.owner)""",
        (
            alias,
            b.now(),
            "analyzing" if overlapping else "sent",
            "" if overlapping else OPEN + "ai_text",
            "" if overlapping else OPEN + "shipping_summary",
        ),
    ).fetchone()


def accept_alias(alias, *, overlapping=False):
    if b.waiting(alias):
        return True
    if not b.ACTIVE.is_file() or not pair.DB.with_name("enabled").is_file():
        return False
    with pair.transaction() as db:
        return bool(_active(db, alias, overlapping=overlapping))


def _load(db, alias, sender, topic, parent):
    row = db.execute(
        "SELECT * FROM live_threads WHERE alias_key=? AND expires>?",
        (_tag(db, "alias", alias), b.now()),
    ).fetchone()
    if not row or row["ref"] not in {"RO-1013", "FI-1007"}:
        return None
    history = json.loads(row["history"])
    if (
        not isinstance(history, list)
        or not 1 <= len(history) < 20
        or len(set(history)) != len(history)
        or any(not re.fullmatch(r"[0-9a-f]{64}", v) for v in history)
    ):
        return None
    expected = _tag(
        db,
        "parent",
        alias,
        sender,
        topic,
        parent,
        row["ticket_id"],
        row["ticket_no"],
        row["ref"],
        history,
    )
    if not hmac.compare_digest(row["proof"], expected):
        return None
    for mid in history:
        if not db.execute("SELECT 1 FROM claims WHERE mid=? AND result='sent'", (mid,)).fetchone():
            return None
    return SimpleNamespace(
        history=history,
        ref=row["ref"],
        expires=row["expires"],
        ticket=(UUID(row["ticket_id"]), row["ticket_no"]),
    )


def accept_followup(alias, sender, topic, parent):
    with old.private() as db:
        return _load(db, alias, sender, topic, parent) is not None


def _supersede(db, mail, pending, saved):
    # Both messages refer to the same *last accepted Gmail reply*. A pending
    # draft is never treated as sent. Keep the internal inbound chain linear.
    if (
        pending.phase != "analyzing"
        or not pending.prior
        or not mailio.verified(pending.mail)
        or pending.mail.parent_mid != mail.parent_mid
        or pending.alias != mail["alias"]
        or pending.ticket[:2] != saved.ticket
        or pending.history[: len(saved.history)] != saved.history
        or len(pending.history) + 1 >= 20
    ):
        return False
    held = db.execute(
        """UPDATE paired.mail_turns SET state='review',reason=?,completed=?
           WHERE seq=(SELECT seq FROM paired.exchange WHERE alias=?) AND ticket=?
             AND ordinal=? AND message_id=? AND state='analyzing' AND completed=0
             AND outbound=''""",
        (
            desk_policy.SUPERSEDED,
            b.now(),
            pending.alias,
            str(saved.ticket[0]),
            len(pending.history) + 1,
            pending.turn_id,
        ),
    ).rowcount
    if (
        held != 1
        or db.execute(
            "UPDATE claims SET result='review' WHERE mid=? AND result='reserved'", (pending.mid,)
        ).rowcount
        != 1
    ):
        return False
    saved.history = [*pending.history, pending.mid]
    return True


def resume(mail, pending=None):
    # Recheck the complete envelope after IMAP body retrieval. Serialize this
    # transition with address creation, deduplication and both status views.
    if not mailio.verified(mail) or not mail.parent_mid:
        return None
    alias = mail["alias"]

    def uri(path):
        return path.resolve().as_uri() + "?mode=rw"

    with contextlib.closing(
        sqlite3.connect(uri(old.DATA / "worker.sqlite"), uri=True, timeout=5, isolation_level=None)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("ATTACH DATABASE ? AS paired", (uri(pair.DB),))
        db.execute("ATTACH DATABASE ? AS bridge", (uri(b.DB),))
        db.execute("BEGIN IMMEDIATE")
        if not b.ACTIVE.is_file() or not pair.DB.with_name("enabled").is_file():
            return None
        current = _active(db, alias, overlapping=pending is not None)
        if not current:
            return None
        saved = _load(
            db, alias, mail["sender"], mailio.normalized_subject(mail.subject), mail.parent_mid
        )
        if not saved or (str(saved.ticket[0]), saved.ticket[1], saved.expires) != tuple(current):
            return None
        addr_key = _tag(db, "alias", alias)
        ancestry = db.execute(
            "SELECT proof FROM ref_chains WHERE alias_key=? AND expires>?", (addr_key, b.now())
        ).fetchone()
        if ancestry:
            mail.bind_ancestry(
                lambda ids: hmac.compare_digest(ancestry[0], _tag(db, "chain", addr_key, ids))
            )
        key = db.execute("SELECT seed FROM mailbox WHERE id=1").fetchone()[0]
        mid = hmac.new(key, ("id:" + mail["message_id"]).encode(), "sha256").hexdigest()
        if db.execute("SELECT 1 FROM claims WHERE mid=?", (mid,)).fetchone():
            return None
        state = "sent"
        if pending is not None:
            if not _supersede(db, mail, pending, saved):
                return None
            state = "analyzing"
        if (
            db.execute(
                """UPDATE bridge.sessions SET state='received',reply='' WHERE alias=?
                         AND state=? AND expires=? AND expires>?""",
                (alias, state, saved.expires, b.now()),
            ).rowcount
            != 1
        ):
            return None
        if (
            db.execute(
                """UPDATE paired.exchange SET state='received',reply='',reason='',approval='',
                         approved_hash='' WHERE alias=? AND state=? AND expires>?""",
                (alias, state, b.now()),
            ).rowcount
            != 1
        ):
            return None
        db.commit()
        return saved


def internal(mid):
    return "<live-" + mid[:40] + "@harborline.example>"
