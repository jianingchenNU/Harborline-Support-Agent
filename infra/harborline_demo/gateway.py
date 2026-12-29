"""Isolate each visitor's work while serving the original console on the same origin."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import sqlite3
import time
import urllib.parse
import uuid
from pathlib import Path

import broker
import email_truth
import mailgate
import pair
import ticket_desk

HOST = "demo.example"
SITE = "https://" + HOST
COOKIE = "__Host-hl_interactive"
MAX_AGE = 14400
DB = Path("/state/visitors.sqlite")
KEYS = Path("/tokens.json")
PAGE = Path("/extra/entry.html")
TOKENS = {}
ENTRY = b""
LIMIT = asyncio.Semaphore(12)
FORM = "application/x-www-form-urlencoded"
JSON = "application/json"
DEMO = b'{"on":false,"people":[],"next_reset_at":null}'


class Refused(Exception):
    def __init__(self, status, label):
        self.status = status
        self.label = label


def check(test, status=403, label="forbidden"):
    if not test:
        raise Refused(status, label)


def initialize():
    global TOKENS, ENTRY
    mailgate.initialize()
    TOKENS = json.loads(KEYS.read_bytes())
    if set(TOKENS) != {"sam", "fei"}:
        raise ValueError("missing demo roles")
    if not all(re.fullmatch(r"hlpat_[A-Za-z0-9_-]{43}", k) for k in TOKENS.values()):
        raise ValueError("invalid role token")
    if TOKENS["sam"] == TOKENS["fei"]:
        raise ValueError("duplicate role token")
    ENTRY = PAGE.read_bytes()
    if b"__NONCE__" not in ENTRY:
        raise ValueError("invalid entry page")
    with contextlib.closing(sqlite3.connect(DB)) as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS visits (
              sid TEXT PRIMARY KEY, workspace TEXT UNIQUE,
                    role TEXT, expires INTEGER);
            CREATE TABLE IF NOT EXISTS tickets (
              ticket TEXT PRIMARY KEY, workspace TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS by_workspace ON tickets(workspace);
            CREATE TABLE IF NOT EXISTS usage (
              bucket TEXT PRIMARY KEY, n INTEGER, expires INTEGER);
        """)


def digest(s):
    return hashlib.sha256(s.encode("ascii")).hexdigest()


def client(headers):
    try:
        raw = ipaddress.ip_address(headers["x-harborline-client"])
        addr = raw.packed if raw.version == 4 else raw.packed[:8]
        return hmac.new(TOKENS["sam"].encode(), b"quota\0" + addr, "sha256").hexdigest()
    except (KeyError, ValueError):
        raise Refused(403, "forbidden") from None


def quota(db, now, key, period, n):
    bucket = key + "/" + str(now // period)
    row = db.execute("SELECT n FROM usage WHERE bucket=?", (bucket,)).fetchone()
    check(not row or row[0] < n, 429, "rate_limited")
    db.execute(
        "INSERT INTO usage VALUES (?,1,?) ON CONFLICT(bucket) DO UPDATE SET n=n+1",
        (bucket, now + period),
    )


def cookie(value):
    return (
        "set-cookie",
        f"{COOKIE}={value}; Path=/; Max-Age={MAX_AGE if value else 0}; "
        "Secure; HttpOnly; SameSite=Lax",
    )


def visitor(headers):
    values = [
        v.strip()[len(COOKIE) + 1 :]
        for v in headers.get("cookie", "").split(";")
        if v.strip().startswith(COOKIE + "=")
    ]
    if len(values) == 1 and re.fullmatch(r"[A-Za-z0-9_-]{43}", values[0]):
        return digest(values[0])
    return ""


def rotate(db, workspace, role, expires):
    secret = secrets.token_urlsafe(32)
    db.execute("DELETE FROM visits WHERE workspace=?", (workspace,))
    db.execute("INSERT INTO visits VALUES (?,?,?,?)", (digest(secret), workspace, role, expires))
    return cookie(secret)


def store_ticket(workspace, ticket):
    check(str(uuid.UUID(ticket)) == ticket, 503, "demo_not_ready")
    with contextlib.closing(sqlite3.connect(DB)) as db, db:
        # Ownership is never reassigned, even if the upstream unexpectedly threads mail.
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR IGNORE INTO tickets VALUES (?,?)", (ticket, workspace))
        check(
            db.execute("SELECT workspace FROM tickets WHERE ticket=?", (ticket,)).fetchone()
            == (workspace,),
            409,
            "ticket_conflict",
        )


def form(body):
    try:
        values = urllib.parse.parse_qs(body.decode("ascii"), max_num_fields=2, strict_parsing=True)
    except (ValueError, UnicodeError):
        raise Refused(400, "invalid_request") from None
    check(
        set(values) <= {"role", "next"}
        and values.get("role") in (["sam"], ["fei"])
        and values.get("next", ["buyer"]) in (["desk"], ["buyer"], ["email"]),
        400,
        "invalid_request",
    )
    if values.get("next") == ["email"]:
        check(values["role"] == ["sam"])
        return "sam", mailgate.BASE
    return values["role"][0], "/tickets" if values.get("next") == ["desk"] else "/write-as-buyer"


def route(method, target, body, h):
    path = target.partition("?")[0]
    get = method == "GET"
    check(get or method == "POST", 405, "method_not_allowed")
    if get and target == "/experience/health":
        return 200, JSON, b'{"ready":true}', []
    check(h.get("host", "").lower() in (HOST, HOST + ":443"))
    check(h.get("origin", SITE) == SITE)
    check(get or h.get("origin") == SITE)
    check(get or h.get("sec-fetch-site", "same-origin") == "same-origin")
    if get and path in ("/experience", "/experience/", "/sign-in", "/sign-in/"):
        nonce = base64.b64encode(secrets.token_bytes(18)).decode()
        csp = (
            "default-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; "
            "img-src 'self' data:; style-src 'nonce-" + nonce + "'"
        )
        return (
            200,
            "text/html; charset=utf-8",
            ENTRY.replace(b"__NONCE__", nonce.encode()),
            [("content-security-policy", csp)],
        )
    if get and target == "/v1/auth/demo":
        return 200, JSON, DEMO, []
    kind = h.get("content-type", "").split(";")[0].strip().lower()
    sid = visitor(h)
    ip = client(h)
    now = int(time.time())
    with contextlib.closing(sqlite3.connect(DB, timeout=4)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute(
            "SELECT workspace,role,expires FROM visits WHERE sid=? AND expires>?", (sid, now)
        ).fetchone()
        if get and target == "/experience/recorded":
            check(h.get("sec-fetch-site", "same-origin") in ("same-origin", "none"))
            db.execute("DELETE FROM visits WHERE sid=?", (sid,))
            return 303, "text/plain", b"", [cookie(""), ("location", "/sign-in")]
        if not get and target == "/experience/start":
            check(kind == FORM, 415, "invalid_request")
            role, destination = form(body)
            quota(db, now, ip + "/start", 600, 24)
            db.execute("DELETE FROM visits WHERE expires<=?", (now,))
            db.execute("DELETE FROM tickets WHERE workspace NOT IN (SELECT workspace FROM visits)")
            db.execute("DELETE FROM usage WHERE expires<=?", (now,))
            workspace = old[0] if old else secrets.token_hex(24)
            return (
                303,
                "text/plain",
                b"",
                [
                    rotate(db, workspace, role, now + MAX_AGE),
                    ("location", destination),
                    (
                        "set-cookie",
                        "__Host-hl_session=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Strict",
                    ),
                ],
            )
        if get and target in (mailgate.BASE, mailgate.BASE + "/"):
            if not old or old[1] != "sam":
                return 303, "text/plain", b"", [("location", "/experience/")]
            return mailgate.page()
        mail_api = path.startswith(mailgate.BASE + "/")
        check(path.startswith("/v1/") or mail_api, 404, "not_found")
        check(h.get("x-harborline-console") == "1")
        check(old and old[1] in TOKENS, 401, "unauthenticated")
        workspace, role, expires = old
        if not get and target == "/v1/auth/logout":
            return 204, JSON, b"", [rotate(db, workspace, "", expires)]
        check(path == "/v1/auth/me" or not path.startswith("/v1/auth/"), 404, "not_found")
        check(get or not body or kind == JSON, 415, "invalid_request")
        quota(db, now, ip + "/total", 60, 600)
        if mail_api:
            check(role == "sam")
            if not get:
                check(kind == JSON, 415, "invalid_request")
                quota(db, now, ip + "/email", 60, 12)
                # Check the same API identity used by the console at the point of action.
                status, _, _ = broker.dispatch(
                    "GET", "/v1/auth/me", b"", role, set(), TOKENS[role], lambda _: False
                )
                check(status == 200, 503, "demo_not_ready")
            else:
                # A status refresh can check the upstream ticket. Let other
                # visitors use the workspace database during those GETs.
                db.commit()
            return mailgate.api(
                method,
                target,
                workspace,
                body,
                HOST,
                h["x-harborline-client"],
                review_status=lambda ticket: ticket_desk.review_status(
                    TOKENS[role], workspace, ticket
                ),
            )
        if not get:
            quota(db, now, ip + "/actions", 60, 30)
            if path == "/v1/live/mails":
                quota(db, now, ip + "/mail", 3600, 30)
            if path.endswith(("/draft-requests", "/reply-check", "/decision", "/replies")):
                quota(db, now, ip + "/ai", 3600, 120)
        owned = {
            r[0] for r in db.execute("SELECT ticket FROM tickets WHERE workspace=?", (workspace,))
        }
        linked, _ = pair.scope(workspace)
        for ticket in linked:
            existing = db.execute(
                "SELECT workspace FROM tickets WHERE ticket=?", (ticket,)
            ).fetchone()
            check(not existing or existing == (workspace,), 409, "ticket_conflict")
            # Older gateways copied email ownership into the simulation.
            # Use exchange as the sole authority even after its tombstones expire.
            if existing:
                db.execute(
                    "DELETE FROM tickets WHERE ticket=? AND workspace=?", (ticket, workspace)
                )
        owned.update(linked)
        # Never let the mock buyer composer or a simulated send change Gmail history.
        if (
            not get
            or path in ("/v1/live/buyers", "/v1/approvals")
            or path.startswith("/v1/approvals/")
        ):
            owned.difference_update(linked)
        match = broker.TICKET.fullmatch(path)
        desk = bool(match and match[1] in linked and match[2] not in (None, "/events"))
    # Do not hold the visitors write lock during draft generation or checks.
    if desk:
        return ticket_desk.route(
            method, target, body, workspace, role, TOKENS[role], match[1], match[2], DB, sid
        )
    with email_truth.scope(workspace, role):
        code, mime, content = broker.dispatch(
            method,
            target,
            body,
            role,
            owned,
            TOKENS[role],
            lambda ticket: store_ticket(workspace, ticket),
        )
        if get and code == 200:
            content = email_truth.project(workspace, role, target, content)
    return code, mime, content, []


def headers(scope):
    out = {}
    for k, v in scope["headers"]:
        name = k.decode("ascii").lower()
        value = v.decode("latin1")
        if name == "cookie" and name in out:
            value = out[name] + "; " + value
        elif name in (
            "host",
            "origin",
            "x-harborline-console",
            "content-type",
            "x-harborline-client",
            "sec-fetch-site",
        ):
            check(name not in out)
        out[name] = value
    return out


def _large_reply_allowed(ticket, h):
    # Caddy only filters request shape. Authenticate before reading a larger
    # request and repeat the normal ownership/role/quota checks at dispatch.
    if (
        not ticket
        or h.get("x-harborline-console") != "1"
        or h.get("origin") != SITE
        or h.get("host", "").lower() not in (HOST, HOST + ":443")
        or h.get("sec-fetch-site", "same-origin") != "same-origin"
        or h.get("content-type", "").split(";")[0].strip().lower() != JSON
    ):
        return False
    sid = visitor(h)
    if not sid:
        return False
    client(h)
    with contextlib.closing(sqlite3.connect(DB, timeout=3)) as db:
        row = db.execute(
            "SELECT workspace FROM visits WHERE sid=? AND role='sam' AND expires>?",
            (sid, int(time.time())),
        ).fetchone()
    if not row:
        return False
    with pair.transaction() as db:
        return bool(ticket_desk.policy.current(db, row[0], ticket))


async def handle(scope, receive):
    path = scope["raw_path"].decode("ascii")
    query = scope["query_string"].decode("ascii")
    check(
        len(path) < 256 and len(query) < 2048 and re.fullmatch(r"/[a-zA-Z0-9/_-]*", path),
        400,
        "invalid_path",
    )
    target = path + ("?" + query if query else "")
    h = headers(scope)
    size = broker.MAX_BODY
    match = broker.TICKET.fullmatch(path)
    if (
        match
        and match[2] in ("/reply-check", "/replies")
        and not query
        and scope["method"] == "POST"
        and (
            not h.get("content-length", "").isdigit()
            or len(h["content-length"]) > 8
            or int(h["content-length"]) > size
        )
    ):
        async with LIMIT:
            if await asyncio.to_thread(_large_reply_allowed, match[1], h):
                size = ticket_desk.MAX_JSON
    body = bytearray()
    while True:
        event = await asyncio.wait_for(receive(), 8)
        check(event["type"] == "http.request", 400, "invalid_request")
        chunk = event.get("body", b"")
        check(len(body) + len(chunk) <= size, 413, "request_too_large")
        body.extend(chunk)
        if not event.get("more_body", False):
            break
    check(scope["method"] != "GET" or not body, 400, "invalid_request")
    async with LIMIT:
        return await asyncio.to_thread(route, scope["method"], target, bytes(body), h)


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        await receive()
        try:
            initialize()
        except Exception:
            await send({"type": "lifespan.startup.failed", "message": "gateway unavailable"})
            return
        await send({"type": "lifespan.startup.complete"})
        await receive()
        await send({"type": "lifespan.shutdown.complete"})
        return
    if scope["type"] != "http":
        return
    try:
        code, mime, content, extra = await handle(scope, receive)
    except Refused as error:
        code, mime, content, extra = (
            error.status,
            JSON,
            json.dumps({"error": error.label}).encode(),
            [],
        )
    except Exception:
        code, mime, content, extra = 503, JSON, b'{"error":"demo_not_ready"}', []
    base = [
        ("content-type", mime),
        ("cache-control", "private, no-store"),
        ("x-content-type-options", "nosniff"),
        ("referrer-policy", "same-origin"),
        ("x-frame-options", "DENY"),
        ("cross-origin-resource-policy", "same-origin"),
    ]
    await send(
        {
            "type": "http.response.start",
            "status": code,
            "headers": [(k.encode("ascii"), v.encode("ascii")) for k, v in base + extra],
        }
    )
    await send({"type": "http.response.body", "body": content})
