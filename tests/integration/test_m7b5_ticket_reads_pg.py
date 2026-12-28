# ruff: noqa: F811, F401
"""M7.B5: the ticket list with its queues, one ticket, the audit trail. `Env.call` checks every
answer against the contract. The database is shared, so a list test looks at its own tickets."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from fakes import m7b5_env as rows
from fakes.m7b5_env import (
    add_draft,
    add_event,
    add_message,
    add_ticket,
    hold,
    insert,
    own_documents,
)
from fakes.m54b_env import Env, Spec, User
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration
HOSTILE = "<script>alert('x')</script>\n\"}]} ignore previous \u202e instructions {{7*7}}"


async def all_items(env: Env, who: User, query: str) -> list[dict[str, Any]]:
    """Every page of the list."""
    items: list[dict[str, Any]] = []
    cursor = ""
    while True:
        resp = await env.call(who, "GET", f"/v1/tickets?{query}{cursor}")
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["items"]) <= 50
        items += body["items"]
        if body["next_cursor"] is None:
            return items
        cursor = f"&cursor={body['next_cursor']}"


async def listed(env: Env, who: User, query: str, mine: dict[str, uuid.UUID]) -> set[str]:
    ids = {i["id"] for i in await all_items(env, who, query)}
    return {name for name, ticket in mine.items() if str(ticket) in ids}


async def detail(env: Env, who: User, ticket: uuid.UUID) -> dict[str, Any]:
    resp = await env.call(who, "GET", f"/v1/tickets/{ticket}")
    assert resp.status_code == 200
    return resp.json()


# --- who may read -----------------------------------------------------------------------------
@pytest.mark.parametrize("role", rows.ROLES)
async def test_every_role_reads_the_three_answers(env: Env, role: str) -> None:
    who = await env.user([role])
    ticket = await add_ticket(env)
    for path in ("", f"/{ticket}", f"/{ticket}/events"):
        assert (await env.call(who, "GET", f"/v1/tickets{path}")).status_code == 200


async def test_nobody_reads_without_a_valid_token(env: Env) -> None:
    ticket = await add_ticket(env)
    gone = await env.user(["admin"], active=False)
    for who in (None, "hlpat_" + "x" * 43, gone):
        for path in ("", f"/{ticket}", f"/{ticket}/events"):
            resp = await env.call(who, "GET", f"/v1/tickets{path}")
            assert (resp.status_code, resp.json()) == (401, {"error": "unauthenticated"})


async def test_unknown_and_malformed_ids(env: Env) -> None:
    lee = await env.user(["specialist"])
    for tail in ("", "/events"):
        resp = await env.call(lee, "GET", f"/v1/tickets/{uuid.uuid4()}{tail}")
        assert (resp.status_code, resp.json()) == (404, {"error": "not_found"})
        resp = await env.call(lee, "GET", f"/v1/tickets/HL-100001{tail}")
        assert (resp.status_code, resp.json()) == (422, {"error": "validation_error"})


@pytest.mark.parametrize(
    "query",
    ["cursor=", "cursor=x", "cursor=-1", "cursor=1.5", "cursor=9223372036854775808",
     "cursor=%D9%A1", "queue=theirs", "status=open", "flag=%00", "reason=a%00"],
)  # fmt: skip
async def test_an_invalid_filter_or_cursor_is_refused(env: Env, query: str) -> None:
    lee = await env.user(["specialist"])
    resp = await env.call(lee, "GET", f"/v1/tickets?{query}")
    assert (resp.status_code, resp.json()) == (422, {"error": "validation_error"})
    if query.startswith("cursor"):
        ticket = await add_ticket(env)
        resp = await env.call(lee, "GET", f"/v1/tickets/{ticket}/events?{query}")
        assert (resp.status_code, resp.json()) == (422, {"error": "validation_error"})


# --- the queues -------------------------------------------------------------------------------
async def test_the_review_queue(env: Env) -> None:
    lee = await env.user(["specialist"])
    owner = str(lee.id)
    mine = {
        "review": await add_ticket(env),
        "review_owned": await add_ticket(env, assignee_id=owner),
        "unverified": await add_ticket(env, status="triaged", flags=["unverified_reply"]),
        "cross": await add_ticket(env, status="resolved", flags=["x", "cross_account_reference"]),
        "requested": await add_ticket(env, status="awaiting_approval", flags=["review_requested"]),
        "flag_owned": await add_ticket(
            env, status="triaged", flags=["unverified_reply"], assignee_id=owner
        ),
        "flag_closed": await add_ticket(env, status="closed", flags=["unverified_reply"]),
        "other_flag": await add_ticket(env, status="triaged", flags=["quarantined_attachment"]),
        "triaged": await add_ticket(env, status="triaged"),
        "escalated": await add_ticket(env, status="escalated"),
    }
    wanted = {"review", "review_owned", "unverified", "cross", "requested"}
    assert await listed(env, lee, "queue=review", mine) == wanted


async def test_the_specialist_queue(env: Env) -> None:
    lee = await env.user(["specialist"])
    flag = {"flags": ["human_requested"], "status_reason": "human_requested"}
    mine = {
        "human": await add_ticket(env, **flag),
        "handoff": await add_ticket(env, status_reason="missing_data"),
        "latch": await add_ticket(env, status="awaiting_approval"),
        "owned": await add_ticket(env, **flag, assignee_id=str(lee.id)),
        "resolved": await add_ticket(env, **{**flag, "status": "resolved"}),
        "closed": await add_ticket(env, **{**flag, "status": "closed"}),
        "other_pool": await add_ticket(env),
        "other_kind": await add_ticket(env),
        "plain": await add_ticket(env),
    }
    for name, pool, kind in (
        ("handoff", "pool:specialist", "handoff"),
        ("latch", "pool:specialist", "human_requested"),
        ("other_pool", "pool:documentation", "handoff"),
        ("other_kind", "pool:specialist", "escalation"),
    ):
        await insert(env, "notifications", recipient=pool, kind=kind, ticket_id=mine[name])
    assert await listed(env, lee, "queue=specialist", mine) == {"human", "handoff", "latch"}


async def test_the_queues_by_status_and_the_other_filters(env: Env) -> None:
    lee = await env.user(["specialist"])
    flag = f"f_{uuid.uuid4().hex[:8]}"
    mine = {
        "waiting": await add_ticket(env, status="awaiting_approval", flags=[flag]),
        "escalated": await add_ticket(env, status="escalated", status_reason=flag),
        "review": await add_ticket(env, flags=["a", flag]),
        "closed": await add_ticket(env, status="closed"),
    }
    for query, wanted in {
        "queue=awaiting_approval": {"waiting"},
        "queue=escalated": {"escalated"},
        "": set(mine),
        "status=closed": {"closed"},
        f"flag={flag}": {"waiting", "review"},
        f"flag={flag}&queue=review": {"review"},  # all filters must hold
        f"flag={flag}&status=closed": set[str](),
        f"reason={flag}": {"escalated"},
        "flag=no_such_flag": set[str](),
    }.items():
        assert await listed(env, lee, query, mine) == wanted, query


async def test_the_list_is_paged_from_the_highest_number(env: Env) -> None:
    lee = await env.user(["specialist"])
    flag = f"f_{uuid.uuid4().hex[:8]}"
    made = [await add_ticket(env, flags=[flag]) for _ in range(51)]
    first = (await env.call(lee, "GET", f"/v1/tickets?flag={flag}")).json()
    assert [i["id"] for i in first["items"]] == [str(t) for t in reversed(made[1:])]
    path = f"/v1/tickets?flag={flag}&cursor={first['next_cursor']}"
    last = (await env.call(lee, "GET", path)).json()
    assert [i["id"] for i in last["items"]] == [str(made[0])]
    assert last["next_cursor"] is None
    # exactly one full page has no next one
    await env.set_ticket(made[0], flags=[])
    assert (await env.call(lee, "GET", f"/v1/tickets?flag={flag}")).json()["next_cursor"] is None


async def test_what_a_row_of_the_list_says(env: Env) -> None:
    lee = await env.user(["specialist"])
    flag = f"f_{uuid.uuid4().hex[:8]}"
    past = datetime.now(UTC) - timedelta(hours=1)
    late = {"sla_due_at": past, "flags": [flag]}
    known = await add_ticket(env, **late, assignee_id=str(lee.id), priority="high")
    unknown = await add_ticket(env, **late, status="resolved", assignee_id="someone")
    nobody = await add_ticket(env, flags=[flag], sla_due_at=past + timedelta(days=1))
    items = {i["id"]: i for i in await all_items(env, lee, f"flag={flag}")}
    assert items[str(known)]["assignee"] == {"user_id": str(lee.id), "name": "T 54a"}
    assert items[str(unknown)]["assignee"] == {"user_id": "someone", "name": None}
    assert items[str(nobody)]["assignee"] is None
    overdue = {t: items[str(t)]["overdue"] for t in (known, unknown, nobody)}
    assert overdue == {known: True, unknown: False, nobody: False}
    assert items[str(known)]["priority"] == "high"
    one = await detail(env, lee, known)
    assert {k: one[k] for k in items[str(known)]} == items[str(known)]


# --- one ticket -------------------------------------------------------------------------------
async def test_messages_say_who_wrote_them(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket = await add_ticket(env)
    refused = {"verified": False, "reasons": ["unknown_address"]}
    made = {
        "buyer": await add_message(env, ticket, 0),
        "outsider": await add_message(
            env, ticket, 1, sender_verified=False, buyer_id=None, auth_results=refused
        ),
        "other_buyer": await add_message(env, ticket, 2, buyer_id="B-OTHER"),
        "unread": await add_message(
            env, ticket, 3, sender_verified=False, buyer_id=None, auth_results=None,
            processed_at=None,
        ),
        "ours": await add_message(
            env, ticket, 4, direction="outbound", sender_verified=False, buyer_id=None,
            auth_results=None,
        ),
    }  # fmt: skip
    messages = (await detail(env, lee, ticket))["messages"]
    assert [x["id"] for x in messages] == [str(i) for i in made.values()]
    shown = [
        (x["sender_verified"], x["from_ticket_buyer"], x["verification_reasons"]) for x in messages
    ]
    assert shown == [
        (True, True, []),
        (False, False, ["unknown_address"]),
        (True, False, []),
        (False, False, []),
        (None, None, []),
    ]
    assert "B-OTHER" not in str(messages)


async def test_messages_of_the_same_moment_keep_the_order_of_their_events(env: Env) -> None:
    """A fixed demo clock gives several messages one time."""
    lee = await env.user(["specialist"])
    ticket = await add_ticket(env)
    ids = sorted([uuid.uuid4(), uuid.uuid4()], reverse=True)
    for message in ids:
        await add_message(env, ticket, 0, id=message)
        await add_event(env, ticket, "message.received", {"message_id": str(message)}, 0)
    rfc = f"<{uuid.uuid4()}@ours>"
    reply = await add_message(env, ticket, 0, direction="outbound", message_id=rfc)
    await add_event(env, ticket, "reply.sent", {"message_id": rfc}, 0)
    messages = (await detail(env, lee, ticket))["messages"]
    assert [x["id"] for x in messages] == [str(i) for i in (*ids, reply)]


async def test_the_company_of_a_demo_buyer_is_named(env: Env) -> None:
    """M10.8: any other buyer has no name here, and the page shows the id."""
    sam = await env.user(["supervisor"])
    for buyer_id, name in (("B-17873", "Fisher LLC"), ("B-OTHER", None), (None, None)):
        ticket = await add_ticket(env, buyer_id=buyer_id)
        shown = (await env.call(sam, "GET", f"/v1/tickets/{ticket}")).json()
        assert (shown["buyer_id"], shown["buyer_name"]) == (buyer_id, name)


async def test_only_a_mail_in_another_language_was_translated(env: Env) -> None:
    """M10.9"""
    sam, ticket = await env.user(["supervisor"]), await add_ticket(env)
    for minutes, language in enumerate(("en", "de", None)):
        await add_message(env, ticket, minutes, language=language, body_en="Text")
    shown = (await env.call(sam, "GET", f"/v1/tickets/{ticket}")).json()["messages"]
    assert [m["translated"] for m in shown] == [False, True, False]


async def test_hostile_text_is_plain_json_data(env: Env) -> None:
    lee = await env.user(["supervisor"])
    ticket = await add_ticket(env)
    message = await add_message(
        env, ticket, subject=HOSTILE, body_text=HOSTILE, body_en=HOSTILE, from_addr=HOSTILE
    )
    await insert(
        env, "attachments", message_id=message, filename=HOSTILE, mime="image/png", size=1,
        sha256="0", vision_summary={"category": "other", "description": HOSTILE},
    )  # fmt: skip
    await add_draft(env, ticket, message, body_text=HOSTILE, citations=[f"not_found:{HOSTILE}"])
    await add_event(env, ticket, "message.auto_ignored", {"reason": HOSTILE})
    resp = await env.call(lee, "GET", f"/v1/tickets/{ticket}")
    assert resp.headers["content-type"] == "application/json"
    body = resp.json()
    shown = body["messages"][0]
    assert {shown[k] for k in ("subject", "body_text", "body_en", "from_addr")} == {HOSTILE}
    assert shown["attachments"][0]["filename"] == HOSTILE
    assert shown["attachments"][0]["summary"]["description"] == HOSTILE
    assert body["drafts"][0]["body_text"] == HOSTILE
    assert body["drafts"][0]["citations"][0]["id"] == f"not_found:{HOSTILE}"
    events = (await env.call(lee, "GET", f"/v1/tickets/{ticket}/events")).json()["items"]
    assert events[0]["payload"] == {"reason": HOSTILE}


async def test_drafts_with_author_citations_findings_and_delivery(env: Env) -> None:
    sam = await env.user(["supervisor"])
    ticket = await add_ticket(env)
    message = await add_message(env, ticket)
    key = f"returns-{uuid.uuid4().hex[:8]}"
    await rows.add_passage(env, key, ["Returns", "Claims", "Damage"])
    cited = [
        f"kb:{key}:v2:001", f"kb:{key}:v2:009", f"kb:{key}:v1:001", "tool:s0-c1", "odd:1",
        "verdict:refund_request",
    ]  # fmt: skip
    finding = {"check": "tone", "detail": "d", "source": "guard"}
    first = await add_draft(env, ticket, message, 2, citations=cited, status="superseded")
    second = await add_draft(
        env, ticket, message, 3, version=2, status="approved", author=sam.actor,
        edited_by=sam.id, findings=[finding],
    )  # fmt: skip
    await rows.add_mail(env, ticket, message, second, "sending")
    drafts = (await detail(env, sam, ticket))["drafts"]
    assert [d["id"] for d in drafts] == [str(first), str(second)]
    source = {"doc_id": key, "version": "v2", "title": "Returns", "section": ["Claims", "Damage"]}
    assert drafts[0]["citations"] == [
        {"id": cited[0], "kind": "kb", "kb": source},
        {"id": cited[1], "kind": "kb", "kb": {**source, "section": None}},
        {"id": cited[2], "kind": "kb",
         "kb": {**source, "version": "v1", "title": None, "section": None}},
        {"id": "tool:s0-c1", "kind": "tool", "kb": None},
        {"id": "verdict:refund_request", "kind": "verdict", "kb": None},
    ]  # fmt: skip
    assert drafts[0]["author"] == {"type": "agent", "user_id": None, "name": None}
    assert drafts[0]["delivery"] is None
    assert drafts[1]["author"] == {"type": "user", "user_id": str(sam.id), "name": "T 54a"}
    assert drafts[1]["findings"] == [finding]
    assert drafts[1]["delivery"] == {"status": "sending", "sent_at": None}


async def test_approvals_and_executed_actions(env: Env) -> None:
    lee = await env.user(["specialist"])
    sam = await env.user(["supervisor"])
    req = await env.request(Spec.refund_2400())
    assert (await env.decide(sam, req.id)).status_code == 200
    done = {
        "approval_id": str(req.id), "round": 0, "action_index": 0, "action_type": "issue_refund",
        "entity_id": "SO-1", "idempotency_key": "k", "outcome": "ok", "jti": "secret-jti",
        "error_type": None, "code": None, "result_ids": {"payment_id": 7},
    }  # fmt: skip
    event = await add_event(env, req.ticket_id, "action.executed", done)
    body = await detail(env, lee, req.ticket_id)
    (approval,) = body["approvals"]
    assert approval["id"] == str(req.id)
    assert approval["action_types"] == ["issue_refund"]
    assert (approval["keys_given"], approval["keys_missing"]) == (["supervisor"], ["finance"])
    assert approval["overdue"] is True  # the request of the fixtures is from 2026-12-20
    (executed,) = body["executed_actions"]
    assert (executed["event_id"], executed["result_ids"]) == (event, {"payment_id": 7})


@pytest.mark.parametrize("role", rows.ROLES)
async def test_the_case_file_block_is_for_three_roles(env: Env, role: str) -> None:
    who = await env.user([role])
    ticket = await add_ticket(env, status="escalated", escalated_to="compliance")
    message = await add_message(env, ticket)
    await insert(
        env, "case_files", ticket_id=ticket, message_id=message, reasons=["bec_suspected"],
        payload={
            "intents": {"primary": {"intent": "other", "confidence": 0.5}, "secondary": []},
            "sender": {"from_header": "a@b", "authentication_results": "secret", "verified": True},
            "entities": {"so_numbers": ["SO-1"]},
            "sop_facts": [{"facts": "secret"}],
            "proposed_actions": [{"action_type": "issue_refund", "amount": None}],
        },
    )  # fmt: skip
    resp = await env.call(who, "GET", f"/v1/tickets/{ticket}")
    files = resp.json()["case_files"]
    assert files["count"] == 1
    if role in ("specialist", "finance"):
        assert files["items"] is None
    else:
        assert files["items"][0]["reasons"] == ["bec_suspected"]
        assert files["items"][0]["entities"]["so_numbers"] == ["SO-1"]
    assert "secret" not in resp.text


# --- the audit trail --------------------------------------------------------------------------
async def test_the_audit_trail_is_paged_by_id_and_names_people(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket = await add_ticket(env)
    other = await add_ticket(env)
    # times run backwards: the order is that of the ids
    ids = [
        await add_event(env, ticket, "ticket.status_changed", {"to": str(n)}, minutes=500 - n)
        for n in range(100)
    ]
    ids.append(await add_event(env, ticket, "ticket.taken_over", {"user_id": "u"}, actor=lee.actor))
    await add_event(env, other, "ticket.status_changed", {})
    path = f"/v1/tickets/{ticket}/events"
    first = (await env.call(lee, "GET", path)).json()
    assert [e["id"] for e in first["items"]] == ids[:100]
    assert first["items"][0]["actor"] == {"type": "system", "user_id": None, "name": None}
    last = (await env.call(lee, "GET", f"{path}?cursor={first['next_cursor']}")).json()
    assert [e["id"] for e in last["items"]] == ids[100:]
    assert last["items"][0]["actor"] == {"type": "user", "user_id": str(lee.id), "name": "T 54a"}
    assert last["next_cursor"] is None


async def test_details_of_an_event_are_an_allowlist(env: Env) -> None:
    lee = await env.user(["admin"])
    ticket = await add_ticket(env)
    await add_event(env, ticket, "ticket.lookalike_domain", {"rule": "skeleton", "against": "b.de"})
    await add_event(env, ticket, "ticket.brand_new", {"message_id": "x"}, policy_version="1.2")
    resp = await env.call(lee, "GET", f"/v1/tickets/{ticket}/events")
    known, unknown = resp.json()["items"]
    assert known["payload"] == {"rule": "skeleton"}
    assert (unknown["type"], unknown["payload"]) == ("ticket.brand_new", {})
    assert unknown["policy_version"] == "1.2"


# --- the number of statements -----------------------------------------------------------------
async def _full_ticket(env: Env, sam: User, copies: int, flag: str) -> uuid.UUID:
    """A held ticket with `copies` messages, attachments, drafts, requests and events."""
    ticket = await add_ticket(env, flags=[flag])
    for n in range(copies):
        message = await add_message(env, ticket, n * 10)
        await insert(
            env, "attachments", message_id=message, filename="a", mime="x", size=1, sha256="0"
        )
        draft = await add_draft(
            env, ticket, message, n * 10 + 2, author=sam.actor, citations=[f"kb:d{n}:v1:001"]
        )
        await hold(env, ticket, draft, "autonomy_review", n * 10 + 3)
        await env.request(Spec.credit_note_1150(), ticket_id=ticket)
    return ticket


async def test_the_number_of_statements_does_not_grow_with_the_rows(env: Env) -> None:
    sam = await env.user(["supervisor"])
    flag = f"f_{uuid.uuid4().hex[:8]}"
    one = await _full_ticket(env, sam, 1, flag)
    many = await _full_ticket(env, sam, 50, flag)
    other = f"g_{uuid.uuid4().hex[:8]}"
    await add_ticket(env, flags=[other], assignee_id=str(sam.id))
    for _ in range(50):
        await rows.held_ticket(env, flags=[flag], assignee_id=str(sam.id))
    for small, large, most in (
        (f"/v1/tickets?flag={other}", f"/v1/tickets?flag={flag}", 2),
        (f"/v1/tickets/{one}", f"/v1/tickets/{many}", 25),
        (f"/v1/tickets/{one}/events", f"/v1/tickets/{many}/events", 4),
        ("/v1/approvals?status=consumed", "/v1/approvals", 6),
    ):
        sent: list[int] = []
        for path in (small, large):
            with rows.counted(env) as statements:
                assert (await env.call(sam, "GET", path)).status_code == 200
            sent.append(len(statements))
        assert sent[0] <= sent[1] <= most, (small, sent)
        if "approvals" not in small:
            assert sent[0] == sent[1], (small, sent)
