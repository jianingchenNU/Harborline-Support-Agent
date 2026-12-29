"""A short lived mailbox/workspace link. No SMTP credentials, original mail or sender."""

import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import UUID

DB = Path("/data/pair/exchange.sqlite")
ALIAS = re.compile(r"hl[a-f0-9]{24}")
PENDING = ("waiting", "received", "analyzing", "ready", "queued", "sending")
TERMINAL = ("sent", "uncertain", "failed", "limited", "review")
ADDRESS = "harborlineexample+{}@gmail.com"


class Conflict(Exception):
    pass


def now():
    return int(time.time())


@contextmanager
def transaction(create=False):
    # A missing database must not turn an interactive recipient into a classic one.
    uri = DB.resolve().as_uri() + ("?mode=rwc" if create else "?mode=rw")
    with closing(sqlite3.connect(uri, uri=True, timeout=5, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA secure_delete=ON")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise


def init():
    with transaction(True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS exchange(
            seq INTEGER PRIMARY KEY, alias TEXT UNIQUE NOT NULL, owner TEXT NOT NULL,
            expires INTEGER NOT NULL, state TEXT NOT NULL, ticket_id TEXT UNIQUE,
            ticket_no INTEGER, reply TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',
            approval TEXT NOT NULL DEFAULT '', approved_hash TEXT NOT NULL DEFAULT '')""")
        db.execute("CREATE INDEX IF NOT EXISTS by_owner ON exchange(owner, seq DESC)")


def owner(workspace):
    if not re.fullmatch("[a-f0-9]{48}", workspace):
        raise Conflict
    return hashlib.sha256(("visitor/" + workspace).encode()).hexdigest()


def _sweep(db):
    # Retain routing tombstones and ticket ownership beyond both session lifetimes.
    ts = now()
    db.execute("DELETE FROM exchange WHERE expires<?", (ts - 86400,))
    db.execute(
        "UPDATE exchange SET reply='',approval='',approved_hash='' "
        "WHERE expires<=? AND state!='sending' AND reply!=''",
        (ts,),
    )


def _last(db, workspace):
    return db.execute(
        "SELECT * FROM exchange WHERE owner=? ORDER BY seq DESC LIMIT 1", (owner(workspace),)
    ).fetchone()


def _status(row):
    result = dict(
        state="idle",
        address="",
        expires=0,
        ticket_id="",
        ticket_no=0,
        reply="",
        reason="",
        approval="",
    )
    if not row:
        return result
    state = row["state"]
    if row["expires"] <= now() and state in PENDING and state != "sending":
        state = "expired"
    result.update(
        state=state,
        expires=row["expires"],
        ticket_id=row["ticket_id"] or "",
        ticket_no=row["ticket_no"] or 0,
        reason=row["reason"],
    )
    if state == "waiting":
        result["address"] = ADDRESS.format(row["alias"])
    if state in ("ready", "queued", "sending", "sent", "uncertain"):
        result["reply"] = row["reply"]
    if state == "ready":
        result["approval"] = row["approval"]
    return result


def status(workspace):
    with transaction() as db:
        _sweep(db)
        return _status(_last(db, workspace))


def register(workspace, alias, expires):
    if (
        not ALIAS.fullmatch(alias)
        or type(expires) is not int
        or not now() + 30 < expires <= now() + 7210
    ):
        raise Conflict
    with transaction() as db:
        if not DB.with_name("enabled").is_file():
            raise Conflict
        _sweep(db)
        if _status(_last(db, workspace))["state"] in PENDING:
            raise Conflict
        db.execute(
            "INSERT INTO exchange(alias,owner,expires,state) VALUES (?,?,?,'waiting')",
            (alias, owner(workspace), expires),
        )
        return _status(_last(db, workspace))


def scope(workspace):
    # Both role views may inspect their own tickets. Until the outbound policy
    # reaches a terminal decision the agent's message cannot be altered in the UI.
    with transaction() as db:
        rows = db.execute(
            "SELECT ticket_id,state,expires FROM exchange WHERE owner=? AND ticket_id IS NOT NULL",
            (owner(workspace),),
        ).fetchall()
        current = now()
        return (
            {r["ticket_id"] for r in rows},
            {
                r["ticket_id"]
                for r in rows
                if r["state"] == "sending" or (r["state"] in PENDING and r["expires"] > current)
            },
        )


def lookup(alias):
    with transaction() as db:
        return db.execute("SELECT 1 FROM exchange WHERE alias=?", (alias,)).fetchone() is not None


def alive(alias):
    with transaction() as db:
        row = db.execute("SELECT state,expires FROM exchange WHERE alias=?", (alias,)).fetchone()
        return bool(
            DB.with_name("enabled").is_file()
            and row
            and row["state"] in PENDING
            and row["expires"] > now()
        )


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def publish(alias, state, ticket_id=None, ticket_no=None, reply="", reason=""):
    if not re.fullmatch(r"[a-z0-9_]{0,96}", reason):
        return False
    with transaction() as db:
        row = db.execute("SELECT * FROM exchange WHERE alias=?", (alias,)).fetchone()
        if not row or row["state"] not in PENDING:
            return False
        before = row["state"]
        if before != "sending" and row["expires"] <= now():
            return False
        allowed = {
            "waiting": {"received"},
            "received": {"analyzing"},
            "analyzing": {"ready"},
            "ready": set(),
            "queued": set(),
            "sending": {"sent", "uncertain", "failed"},
        }
        if state not in allowed[before] and not (
            before != "sending" and state in {"review", "limited", "failed"}
        ):
            return False
        if state == "analyzing":
            if (
                not ticket_id
                or str(UUID(str(ticket_id))) != str(ticket_id)
                or type(ticket_no) is not int
                or ticket_no <= 0
            ):
                return False
            db.execute(
                "UPDATE exchange SET ticket_id=?,ticket_no=? WHERE alias=?",
                (str(ticket_id), ticket_no, alias),
            )
        if state == "ready":
            if (
                not row["ticket_id"]
                or not isinstance(reply, str)
                or not 1 <= len(reply) <= 4000
                or not reply.strip()
            ):
                return False
            db.execute(
                "UPDATE exchange SET reply=?,approval=? WHERE alias=?",
                (reply, secrets.token_hex(32), alias),
            )
        if state in TERMINAL:
            db.execute("UPDATE exchange SET approval='',approved_hash='' WHERE alias=?", (alias,))
        db.execute("UPDATE exchange SET state=?,reason=? WHERE alias=?", (state, reason, alias))
        return True


def confirm(workspace, approval):
    # The caller has already authenticated a Sam session. The only submitted
    # parameter is a one-use value bound to the displayed, immutable proposal.
    with transaction() as db:
        row = _last(db, workspace)
        if (
            not DB.with_name("enabled").is_file()
            or not row
            or row["state"] != "ready"
            or row["expires"] <= now()
            or not row["reply"]
            or not isinstance(approval, str)
            or not re.fullmatch("[0-9a-f]{64}", approval)
            or not hmac.compare_digest(row["approval"], approval)
        ):
            raise Conflict
        db.execute(
            "UPDATE exchange SET state='queued',approval='',approved_hash=? WHERE seq=?",
            (_hash(row["reply"]), row["seq"]),
        )
        return _status(_last(db, workspace))


def take(alias, reply):
    # Only the listener holds the original verified envelope in memory. A second
    # claim, changed proposal, or process restart cannot cause another delivery.
    with transaction() as db:
        row = db.execute("SELECT * FROM exchange WHERE alias=?", (alias,)).fetchone()
        if (
            not DB.with_name("enabled").is_file()
            or not row
            or row["state"] != "queued"
            or row["expires"] <= now()
            or not reply
            or not hmac.compare_digest(row["approved_hash"], _hash(reply))
            or row["reply"] != reply
        ):
            return False
        db.execute(
            "UPDATE exchange SET state='sending',approved_hash='' WHERE seq=?", (row["seq"],)
        )
        return True


def recover():
    with transaction() as db:
        db.execute(
            "UPDATE exchange SET state='uncertain',reason='interrupted_during_smtp',approval='',"
            "approved_hash='' WHERE state='sending'"
        )
        db.execute(
            "UPDATE exchange SET state='failed',reason='interrupted_before_smtp',approval='',"
            "approved_hash='' WHERE state IN ('received','analyzing','ready','queued')"
        )
        _sweep(db)
