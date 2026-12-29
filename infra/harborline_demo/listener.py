"""Persistent cursor, one-time claims and non-identifying status metadata."""

import re
import secrets
from pathlib import Path

import bridge as b

DATA = Path("/data")
CREDS = Path("/run/keys/live.json")


def private():
    return b.transaction(DATA / "worker.sqlite")


def init():
    b.init()
    with private() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS mailbox(
                   id INTEGER PRIMARY KEY, validity INTEGER, cursor INTEGER, seed BLOB,
                   last TEXT DEFAULT 'starting')""")
        db.execute(
            "INSERT OR IGNORE INTO mailbox(id,validity,cursor,seed) VALUES(1,0,0,?)",
            (secrets.token_bytes(32),),
        )
        db.execute("""CREATE TABLE IF NOT EXISTS claims(
                   mid TEXT PRIMARY KEY, sender TEXT, ts INTEGER, result TEXT)""")
    b.recover()


def record(validity, cursor, code="ok"):
    with private() as db:
        db.execute(
            "UPDATE mailbox SET validity=?,cursor=?,last=? WHERE id=1", (validity, cursor, code)
        )
        db.execute("DELETE FROM claims WHERE ts<?", (b.now() - 7 * 86400,))


def who(address):
    local, domain = address.lower().split("@")
    if domain in ("gmail.com", "googlemail.com"):
        return local.split("+")[0].replace(".", "") + "@gmail.com"
    return local.split("+")[0] + "@" + domain


def cleanup_label(value):
    return value if isinstance(value, str) and re.fullmatch("[a-zA-Z0-9_-]{1,45}", value) else ""


def summary(result):
    conf = result.get("confidence")
    return dict(
        intent=cleanup_label(result.get("intent")),
        urgency=cleanup_label(result.get("urgency")),
        confidence=round(conf * 100) if isinstance(conf, (int, float)) and 0 <= conf <= 1 else -1,
    )
