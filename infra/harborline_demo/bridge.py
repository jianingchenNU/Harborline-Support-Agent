"""Live demo only. The bridge never holds raw messages, sender addresses, IPs, or credentials."""

import hashlib
import hmac
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

HOST = "demo.example"
ORIGIN = "https://" + HOST
DB = Path("/bridge/status.sqlite")
LIFETIME = 7200
ACTIVE = Path("/switch/enabled")
MAX_PER_DAY = 100


def now():
    return int(time.time())


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


@contextmanager
def transaction(path=None):
    con = sqlite3.connect(path or DB, isolation_level=None, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA trusted_schema=OFF")
        con.execute("PRAGMA secure_delete=ON")
        con.execute("BEGIN IMMEDIATE")
        yield con
        con.commit()
    finally:
        con.close()


def init():
    with transaction() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS sessions (
          token TEXT PRIMARY KEY, alias TEXT UNIQUE, client TEXT, created INTEGER, expires INTEGER,
          state TEXT DEFAULT 'waiting', intent TEXT DEFAULT '', reply TEXT DEFAULT '',
          urgency TEXT DEFAULT '', confidence INTEGER DEFAULT -1)""")
        db.execute(
            "CREATE TABLE IF NOT EXISTS health (id INTEGER PRIMARY KEY, ts INTEGER, ok INTEGER)"
        )
        db.execute("CREATE TABLE IF NOT EXISTS seed (id INTEGER PRIMARY KEY, secret BLOB)")
        db.execute("INSERT OR IGNORE INTO seed VALUES(1,?)", (secrets.token_bytes(32),))


def heartbeat(ok):
    with transaction() as db:
        db.execute("INSERT OR REPLACE INTO health VALUES (1,?,?)", (now(), int(ok)))
        db.execute("DELETE FROM sessions WHERE expires<=?", (now(),))


def ready(db):
    row = db.execute("SELECT ts,ok FROM health WHERE id=1").fetchone()
    return bool(row and row["ok"] and 0 <= now() - row["ts"] < 180)


def present(row):
    # No recipient, sender, body, or debug data.
    return dict(
        address="harborlineexample+" + row["alias"] + "@gmail.com",
        expires=row["expires"],
        state=row["state"],
        intent=row["intent"],
        reply=row["reply"],
        urgency=row["urgency"],
        confidence=None if row["confidence"] < 0 else row["confidence"] / 100,
    )


def create(ip):
    start = now()
    with transaction() as db:
        if not ACTIVE.is_file() or not ready(db):
            return 503, {}
        db.execute("DELETE FROM sessions WHERE expires<=?", (start,))
        seed = db.execute("SELECT secret FROM seed WHERE id=1").fetchone()[0]
        client = hmac.new(seed, ip.encode(), "sha256").hexdigest()
        if (
            db.execute("SELECT count(*) FROM sessions WHERE client=?", (client,)).fetchone()[0]
            >= 24
            or db.execute("SELECT count(*) FROM sessions").fetchone()[0] >= 160
        ):
            return 429, {}
        token = secrets.token_urlsafe(32)
        alias = "hl" + secrets.token_hex(12)
        db.execute(
            "INSERT INTO sessions(token,alias,client,created,expires) VALUES(?,?,?,?,?)",
            (digest(token), alias, client, start, start + LIFETIME),
        )
        row = db.execute("SELECT * FROM sessions WHERE alias=?", (alias,)).fetchone()
        return 201, dict(present(row), token=token)


def lookup(token):
    with transaction() as db:
        row = db.execute("SELECT * FROM sessions WHERE token=?", (digest(token),)).fetchone()
        if not row or row["expires"] <= now():
            return 410, {}
        return 200, present(row)


def waiting(alias):
    if not ACTIVE.is_file():
        return False
    with transaction() as db:
        return bool(
            db.execute(
                "SELECT 1 FROM sessions WHERE alias=? AND expires>? AND state='waiting'",
                (alias, now()),
            ).fetchone()
        )


def change(alias, expect, state, intent="", reply="", urgency="", confidence=-1):
    with transaction() as db:
        return (
            db.execute(
                """UPDATE sessions SET state=?,intent=?,reply=?,urgency=?,confidence=?
                              WHERE alias=? AND state=? AND expires>?""",
                (state, intent, reply, urgency, confidence, alias, expect, now()),
            ).rowcount
            == 1
        )


def recover():
    with transaction() as db:
        db.execute("UPDATE sessions SET state='uncertain' WHERE state='sending'")
        db.execute("UPDATE sessions SET state='failed' WHERE state IN ('received','analyzing')")
