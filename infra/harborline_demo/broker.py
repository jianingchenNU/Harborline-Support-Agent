"""Gateway to one *dedicated* Harborline live demo. No production or Gmail routes.

A Sam/Fei PAT authenticates the role only. The gateway supplies a server-side
visitor's owned ticket IDs separately, including across role switches. Never
forward arbitrary URLs, request headers, redirects, cookies, or global counts.
"""

from __future__ import annotations

import http.client
import json
import re
import unicodedata
from collections.abc import Callable
from contextlib import closing
from urllib.parse import parse_qsl, urlencode

import email_truth

UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
ID = re.compile(UUID)
TICKET = re.compile(rf"/v1/tickets/({UUID})(/.*)?")
APPROVAL = re.compile(rf"/v1/approvals/({UUID})(/decision)?")
TICKET_READ = re.compile(rf"/(?:reply-target|draft-requests/{UUID})")
TICKET_WRITE = re.compile(
    rf"/(?:takeover|close|replies|reply-check|draft-requests|"
    rf"drafts/{UUID}/(?:release|discard)|messages/{UUID}/sender-check)"
)
PEOPLE = {"sam": ("Sam", "supervisor"), "fei": ("Fei", "finance")}
BUYERS = {"B-17873", "B-12931", "B-16923", "B-16353"}
MAX_BODY = 4096
MAX_ANSWER = 4 * 1024 * 1024
JSON = "application/json"
TICKETS = "/v1/tickets"
APPROVALS = "/v1/approvals"
ME = "/v1/auth/me"
# api.console.tickets.TicketSummary. Used also when an older owned ticket is
# fetched by ID because newer visitors have filled the first global list page.
SUMMARY_FIELDS = [
    "id",
    "ticket_no",
    "status",
    "status_reason",
    "flags",
    "priority",
    "primary_intent",
    "assignee",
    "sla_due_at",
    "overdue",
    "has_held_reply",
    "new_message",
    "waits_for",
    "created_at",
    "updated_at",
]
STATUS = {
    "new",
    "triaged",
    "in_progress",
    "awaiting_approval",
    "awaiting_customer",
    "resolved",
    "closed",
    "escalated",
    "human_review",
    "reopened",
}
QUEUES = {"to_do", "mine", "review", "specialist", "awaiting_approval", "escalated"}
PAGE = 50
NEW_FIRST = 2**52


class Refused(Exception):
    def __init__(self, status=404, error="not_found", **details):
        super().__init__(status)
        self.status, self.answer = status, {"error": error, **details}


def _valid(value):
    if not value:
        raise Refused(422, "validation_error")


def _require(value):
    if not value:
        raise Refused()


def _encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(
        "utf-8"
    )


def _unique(pairs):
    result = dict(pairs)
    _valid(len(result) == len(pairs))
    return result


def _body(raw):
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        _valid(isinstance(obj, dict))
        _encode(obj)  # Reject non-finite floats and unpaired surrogates.
        return obj
    except (ValueError, RecursionError):
        raise Refused(422, "validation_error") from None


def _request(token, method, path, data=None):
    # Fixed host, no redirects, no client cookie, no automatic POST retries.
    headers = {"Authorization": "Bearer " + token, "Accept": JSON}
    if data is not None:
        headers["Content-Type"] = JSON
    with closing(
        http.client.HTTPConnection("api", 8000, timeout=65 if method == "POST" else 8)
    ) as c:
        c.request(method, path, body=None if data is None else _encode(data), headers=headers)
        r = c.getresponse()
        if r.getheader("Content-Type", "").split(";")[0].strip().lower() != JSON:
            raise Refused(502, "service_unavailable")
        raw = r.read(MAX_ANSWER + 1)
        if len(raw) > MAX_ANSWER:
            raise Refused(502, "service_unavailable")
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict):
            if r.status == 200:
                return data
            code = data.get("error")
            if (
                r.status in {400, 401, 403, 404, 409, 413, 422, 429, 503}
                and isinstance(code, str)
                and re.fullmatch("[a-z_]{1,64}", code)
            ):
                # Preserve fields the decision and reply forms need. Never relay
                # raw framework validation details, exception text or headers.
                fields = ("status", "revision", "reason", "findings", "decision", "rule_ids")
                raise Refused(r.status, code, **{k: data[k] for k in fields if k in data})
    raise Refused(502, "service_unavailable")


def _query(raw):
    try:
        pairs = parse_qsl(
            raw, keep_blank_values=True, strict_parsing=True, max_num_fields=5, errors="strict"
        )
    except ValueError:
        raise Refused(422, "validation_error") from None
    params = _unique(pairs)
    for key, value in params.items():
        _valid(re.fullmatch("[a-z_]{1,16}", key) and re.fullmatch("[a-zA-Z0-9_-]{1,96}", value))
        if key == "cursor":
            _valid(value.isdigit() and len(value) <= 19 and int(value) < 2**63)
    return params


def _target(path, params):
    return path + ("?" + urlencode(params) if params else "")


def _special_queue(get, queue, lowest):
    """Review/specialist membership uses private notification rows. Ask the API."""
    params = {"queue": queue}
    ids = set()
    for _ in range(32):
        page = get(_target(TICKETS, params))
        ids.update(item["id"] for item in page["items"])
        cursor = page["next_cursor"]
        if cursor is None or int(cursor) <= lowest:
            return ids
        params["cursor"] = str(int(cursor))
    raise Refused(503, "service_unavailable")


def _tickets(get, owned, user_id, params):
    _valid(params.keys() <= {"status", "queue", "flag", "reason", "cursor"})
    queue = params.get("queue")
    _valid(queue is None or queue in QUEUES)
    _valid("status" not in params or params["status"] in STATUS)
    rows = {}
    if owned:
        for row in get(TICKETS)["items"]:
            if row["id"] in owned:
                rows[row["id"]] = row
        for ticket in sorted(owned - rows.keys()):
            row = get(TICKETS + "/" + ticket)
            _require(row["id"] == ticket)
            rows[ticket] = row

    # Same semantics as api.console.tickets: counts are over all owned tickets,
    # independent of filters, pagination, and the site-wide response counts.
    counts = {"mine": 0, "to_do": 0}
    special = set()
    if rows and queue in {"specialist", "review"}:
        special = _special_queue(get, queue, min(r["ticket_no"] for r in rows.values()))
    email_truth.prepare(rows, special, queue)
    before = int(params.get("cursor", 2**63))
    selected = []
    for row in rows.values():
        mine = (
            (row["assignee"] or {}).get("user_id") == user_id
            and row["status"] != "closed"
            and (row["status"] != "resolved" or row["new_message"])
        )
        todo = row["waits_for"] is not None
        counts["mine"] += int(mine)
        counts["to_do"] += int(todo)
        position = row["ticket_no"] + (NEW_FIRST if queue == "mine" and row["new_message"] else 0)
        if (
            position >= before
            or (queue == "mine" and not mine)
            or (queue == "to_do" and not todo)
            or (queue in {"specialist", "review"} and row["id"] not in special)
            or (queue in {"awaiting_approval", "escalated"} and row["status"] != queue)
            or ("flag" in params and params["flag"] not in row["flags"])
            or ("status" in params and params["status"] != row["status"])
            or ("reason" in params and params["reason"] != row["status_reason"])
        ):
            continue
        selected.append((position, {k: row[k] for k in SUMMARY_FIELDS}))
    selected.sort(key=lambda item: item[0], reverse=True)
    cursor = str(selected[PAGE - 1][0]) if len(selected) > PAGE else None
    return {"items": [row for _, row in selected[:PAGE]], "counts": counts, "next_cursor": cursor}


def _buyers(get, owned):
    buyers = get("/v1/live/buyers")["items"]
    seen = set()
    for buyer in buyers:
        _require(buyer["buyer_id"] in BUYERS)
        buyer["tickets"] = [t for t in buyer["tickets"] if t["ticket_id"] in owned]
        seen.update(t["ticket_id"] for t in buyer["tickets"])
    # The original endpoint limits to 10 per buyer before visitor filtering.
    for ticket in sorted(owned - seen):
        detail = get(TICKETS + "/" + ticket)
        _require(detail["id"] == ticket)
        if detail["status"] == "closed":
            continue
        mails = [m for m in detail["messages"] if m["direction"] == "inbound"]
        for buyer in buyers:
            if any(m["from_addr"] == buyer["email"] for m in mails):
                buyer["tickets"].append(
                    {
                        "ticket_id": ticket,
                        "ticket_no": detail["ticket_no"],
                        "subject": mails[0]["subject"],
                    }
                )
    for buyer in buyers:
        buyer["tickets"].sort(key=lambda t: t["ticket_no"], reverse=True)
    return {"items": buyers}


def _mail(get, post, data, owned, claim):
    _valid(data and data.keys() <= {"buyer_id", "ticket_id", "subject", "text", "photo"})
    _valid(isinstance(data.get("buyer_id"), str) and data["buyer_id"] in BUYERS)
    _valid(data.get("photo") is None)
    subject, text = data.get("subject"), data.get("text")
    _valid(isinstance(subject, str) and subject.strip() and len(subject) <= 200)
    _valid(isinstance(text, str) and text.strip() and "\x00" not in text)
    # Inbound._find_thread recognises [HL-#nnn] even without a ticket_id.
    # Reject the delimiter and MIME encoded words *before* calling the API.
    normalized = unicodedata.normalize("NFKC", subject)
    _valid(
        not any(
            c in "[]=" or unicodedata.category(c)[0] == "C" or c in "\u2028\u2029"
            for c in normalized
        )
    )
    parent = data.get("ticket_id")
    if parent is not None:
        _require(isinstance(parent, str) and parent in owned)
    outcome = post("/v1/live/mails", data)
    ticket, number = outcome["ticket_id"], outcome["ticket_no"]
    _require(ID.fullmatch(ticket) and type(number) is int and number > 0)
    if ticket != parent:
        # Confirm the actual creation events, not just an ID in a response.
        # A reply to a closed ticket can yield a *new* linked ticket.
        _require(ticket not in owned)
        events = get(f"{TICKETS}/{ticket}/events")["items"]
        _require(
            events
            and events[0]["type"] == "ticket.created"
            and events[0]["payload"].get("ticket_no") == number
        )
        index, source = 1, "none"
        if parent is not None:
            _require(
                len(events) > 1
                and events[1]["type"] == "ticket.linked"
                and events[1]["payload"].get("previous_ticket_id") == parent
            )
            index, source = 2, "in_reply_to"
        _require(
            len(events) > index
            and events[index]["type"] == "message.received"
            and events[index]["payload"].get("threaded_by") == source
            and sum(e["type"] == "message.received" for e in events) == 1
        )
        if claim(ticket) is False:
            raise Refused(409, "service_unavailable")
    return {"ticket_id": ticket, "ticket_no": number}


def _dispatch(method, target, body, role, owned, token, claim):
    _require(
        method in {"GET", "POST"}
        and len(target) <= 1024
        and target.isascii()
        and not re.search(r"[\x00-\x20\x7f#]", target)
    )
    if len(body) > MAX_BODY:
        raise Refused(413, "validation_error")
    path, _, raw = target.partition("?")
    _valid(not body if method == "GET" else not raw)
    params = _query(raw)
    data = _body(body) if body else None
    if (
        role not in PEOPLE
        or not re.fullmatch(r"hlpat_[A-Za-z0-9_-]{43}", token)
        or not all(ID.fullmatch(t) for t in owned)
    ):
        raise Refused(401, "unauthenticated")

    def get(url):
        return _request(token, "GET", url)

    def post(url, obj):
        return _request(token, "POST", url, obj)

    user = get(ME)
    name, required = PEOPLE[role]
    if (
        user.get("name") != name
        or user.get("roles") != [required]
        or not ID.fullmatch(user["user_id"])
    ):
        raise Refused(403, "role_not_permitted")
    read = method == "GET"
    if read and path == ME and not params:
        return {key: user[key] for key in ("user_id", "name", "roles")}
    if read and path == "/v1/live" and not params:
        return get(path)
    if read and path == "/v1/live/buyers" and not params:
        return _buyers(get, owned)
    if not read and path == "/v1/live/mails":
        return _mail(get, post, data, owned, claim)
    if read and path == TICKETS:
        return _tickets(get, owned, user["user_id"], params)
    if read and path == APPROVALS:
        _valid(params.keys() <= {"status", "role"})
        if not owned:
            return {"items": []}
        queue = get(_target(path, params))
        return {"items": [item for item in queue["items"] if item["ticket_id"] in owned]}
    match = APPROVAL.fullmatch(path)
    if match and not params:
        approval, decision = match.groups()
        _require(owned and read == (decision is None))
        detail = get(f"{APPROVALS}/{approval}")
        _require(detail["id"] == approval and detail["ticket_id"] in owned)
        return detail if read else post(path, data)

    match = TICKET.fullmatch(path)
    if match:
        ticket, suffix = match.groups()
        _require(ticket in owned)
        if read and suffix == "/events":
            _valid(params.keys() <= {"cursor"})
            events = get(_target(path, params))
            for event in events["items"]:
                event["trace_url"] = None
                payload = event["payload"]
                if any(
                    k in payload and payload[k] not in owned
                    for k in ("previous_ticket_id", "to_ticket_id")
                ):
                    event["payload"] = {}
            return events
        _valid(not params)
        if read and not suffix:
            detail = get(path)
            _require(detail["id"] == ticket)
            return detail
        if read and TICKET_READ.fullmatch(suffix or ""):
            return get(path)
        if not read and TICKET_WRITE.fullmatch(suffix or ""):
            # Sub-resources (draft, sender, suggestion, approval, etc.) are also
            # checked against this exact ticket by the original API.
            return post(path, data)
    raise Refused()


def dispatch(
    method: str,
    target: str,
    body: bytes,
    role: str,
    owned: set[str],
    token: str,
    claim: Callable[[str], None],
) -> tuple[int, str, bytes]:
    """Call after gateway session, Origin, CSRF, body size and rate checks.

    claim(id) atomically links an unclaimed ticket to the caller or raises.
    Returning False also refuses a conflicting claim. No request is retried.
    """
    try:
        result = _dispatch(method, target, body, role, set(owned), token, claim)
        return 200, JSON, _encode(result)
    except Refused as error:
        return error.status, JSON, _encode(error.answer)
    except Exception:
        # No private URL, response, bearer token or input text in client errors.
        return 502, JSON, b'{"error":"service_unavailable"}'
