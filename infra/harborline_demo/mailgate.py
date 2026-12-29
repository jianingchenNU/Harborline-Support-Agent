"""Sam's read-only receipt view and address issuer. No send endpoint here."""

import base64
import hashlib
import http.client
import ipaddress
import json
import re
import secrets
from contextlib import closing
from pathlib import Path

import desk_policy
import pair
import transcript

PAGE = Path("/extra/email.html")
HTML = b""
JSON = "application/json"
ADDRESS = re.compile(r"harborlineexample\+(hl[0-9a-f]{24})@gmail\.com")
BASE = "/experience/email"
AUTO_REPLY = "safe-new-only"


def initialize():
    global HTML
    pair.DB = Path("/pair/exchange.sqlite")
    with pair.transaction() as db:
        db.execute("SELECT ticket_id,state FROM exchange LIMIT 0")
        db.execute("SELECT ticket,ordinal FROM mail_turns LIMIT 0")
        db.execute("SELECT ticket,state FROM desk_orders LIMIT 0")
    HTML = PAGE.read_bytes()
    if b"__NONCE__" not in HTML:
        raise RuntimeError("email-template")


def result(data, code=200):
    if data.get("state") == "waiting":
        # Separate subject for each new conversation. Different demos for the same PO
        # can otherwise appear together at a mail client. This tag grants no access.
        tag = hashlib.sha256(data["address"].encode("ascii")).hexdigest()[:6]
        data["sample_tag"] = "".join(chr(65 + int(k, 16)) for k in tag)
    return code, JSON, json.dumps(data, ensure_ascii=False).encode(), []


def session(host, remote):
    # Reuse the existing one-use alias issuer with its own health and rate checks.
    # The associated classic access token is never stored or returned.
    with closing(http.client.HTTPConnection("harborline-live-web", 8080, timeout=3)) as conn:
        conn.request(
            "POST",
            "/live/session",
            body=b"",
            headers={
                "Host": host,
                "Origin": "https://" + host,
                "Sec-Fetch-Site": "same-origin",
                "X-Harborline-Client": str(ipaddress.ip_address(remote)),
            },
        )
        r = conn.getresponse()
        if r.status == 429:
            return None
        if r.status != 201 or r.getheader("Content-Type", "").split(";")[0] != JSON:
            raise RuntimeError("alias-service")
        payload = json.loads(r.read(4097))
    match = ADDRESS.fullmatch(payload.get("address", ""))
    if not match or payload.get("state") != "waiting":
        raise RuntimeError("invalid-mailbox")
    return match[1], payload["expires"]


def page():
    nonce = base64.b64encode(secrets.token_bytes(18)).decode()
    csp = (
        "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; "
        "img-src 'self' data:; connect-src 'self'; style-src 'nonce-"
        + nonce
        + "'; script-src 'nonce-"
        + nonce
        + "'"
    )
    return (
        200,
        "text/html; charset=utf-8",
        HTML.replace(b"__NONCE__", nonce.encode()),
        [
            ("content-security-policy", csp),
            ("cross-origin-opener-policy", "same-origin"),
            ("x-robots-tag", "noindex, nofollow, noarchive"),
        ],
    )


def strict_object(pairs):
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError("duplicate")
    return d


def api(method, target, workspace, body, host, remote, *, review_status=None):
    if method == "GET" and target == BASE + "/status":
        view = pair.status(workspace)
        view["desk_available"] = False
        view["can_reply"] = bool(
            view["state"] == "sent"
            and view["expires"] > pair.now()
            and view["reason"]
            in {"gmail_accepted_thread_ai_text", "gmail_accepted_thread_shipping_summary"}
            and pair.DB.with_name("enabled").is_file()
        )
        if view["ticket_id"]:
            log = transcript.read(workspace, view["ticket_id"])
            if not log or (log["state"] != view["state"] and view["state"] != "expired"):
                return result({"error": "refresh"}, 409)
            view["desk_available"] = log["desk_available"]
            if log["desk_available"] and review_status:
                check = review_status(view["ticket_id"])
                view["desk_status"] = check
                view["desk_available"] = check in ("available", "owned")
            view["turns"] = [
                {
                    key: t[key]
                    for key in (
                        "ordinal",
                        "received",
                        "subject",
                        "inbound",
                        "state",
                        "reason",
                        "completed",
                        "outbound",
                    )
                }
                for t in log["turns"]
            ]
            # Only actual Gmail acceptances should appear as replies, even on old clients.
            if view["state"] != "sent":
                view["reply"] = ""
            elif log["turns"] and log["turns"][-1]["state"] == "sent":
                view["reply"] = log["turns"][-1]["outbound"]
        return result(view)
    if method != "POST" or target != BASE + "/create":
        return result({"error": "not_found"}, 404)
    try:
        data = json.loads(body.decode("utf-8"), object_pairs_hook=strict_object)
        if not isinstance(data, dict):
            raise ValueError()
    except (ValueError, RecursionError):
        return result({"error": "invalid_request"}, 400)
    try:
        if not pair.DB.with_name("enabled").is_file():
            return result({"error": "not_ready"}, 503)
        # A browser with the old manual-approval page must refresh first.
        replacing = data.pop("replace_ticket", None)
        if data != {"delivery": AUTO_REPLY}:
            return result({"error": "reload_required"}, 409 if not data else 400)
        existing = pair.status(workspace)
        if existing["state"] in pair.PENDING:
            return api("GET", BASE + "/status", workspace, b"", host, remote)
        if existing["state"] == "review" and existing["ticket_id"]:
            detail = transcript.read(workspace, existing["ticket_id"])
            if detail and detail["desk_available"] and replacing != existing["ticket_id"]:
                return result({"error": "choose_new_thread"}, 409)
            if replacing is not None and replacing != existing["ticket_id"]:
                return result({"error": "refresh"}, 409)
        elif existing["state"] == "sent" and existing["expires"] > pair.now():
            if replacing != existing["ticket_id"] or not replacing:
                return result({"error": "choose_new_thread"}, 409)
        elif replacing is not None:
            return result({"error": "refresh"}, 409)
        inbox = session(host, remote)
        if not inbox:
            return result({"error": "rate_limited"}, 429)
        return result(register(workspace, *inbox, expected=existing, replacing=replacing))
    except pair.Conflict:
        return result({"error": "stale_request"}, 409)


def register(workspace, alias, expires, expected, replacing=None):
    # Compare and swap protects an open thread from stale tabs and double clicks.
    if (
        not pair.ALIAS.fullmatch(alias)
        or type(expires) is not int
        or not pair.now() + 30 < expires <= pair.now() + 7210
    ):
        raise pair.Conflict
    with pair.transaction() as db:
        if not pair.DB.with_name("enabled").is_file():
            raise pair.Conflict
        pair._sweep(db)
        old = pair._status(pair._last(db, workspace))
        if old["state"] in pair.PENDING or any(
            old[k] != expected[k] for k in ("state", "ticket_id", "expires")
        ):
            raise pair.Conflict
        if (
            old["state"] == "review"
            and desk_policy.current(db, workspace, old["ticket_id"])
            and replacing != old["ticket_id"]
        ):
            raise pair.Conflict
        db.execute(
            "INSERT INTO exchange(alias,owner,expires,state) VALUES (?,?,?,'waiting')",
            (alias, pair.owner(workspace), expires),
        )
        return pair._status(pair._last(db, workspace))
