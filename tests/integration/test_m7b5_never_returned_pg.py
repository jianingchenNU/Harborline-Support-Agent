# ruff: noqa: F811, F401
"""M7.B5: rest-api.md "Never returned", over every answer about tickets and approvals.

One ticket has a row in every table of schema `app`, and every text or JSON column holds a marker
with its own name. The answers may show exactly the markers of `SHOWN`; a new column is marked by
itself, so it cannot reach a screen unseen. An operation added later must be walked here too."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text

from agent.normalize.attachments import attachment_key
from api.console.events import SHOWN_KEYS
from api.console.operations import OPERATIONS
from fakes import m7b5_env as rows
from fakes.console_contract import NEVER, operation_of
from fakes.m7b5_env import add_passage, insert, own_documents
from fakes.m54a_pg import digest, new_token
from fakes.m54b_env import Env, credit_note, eur
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration

SHOWN = {
    "approval_decisions.comment", "approval_decisions.policy_version",
    "draft_suggestions.body_text", "draft_suggestions.findings", "draft_suggestions.language",
    "attachments.filename", "attachments.mime", "attachments.quarantine_reason",
    "attachments.vision_summary", "approval_requests.assigned_to", "approval_requests.rationale",
    "case_files.from_header", "case_files.reasons", "kb_chunks.section_path",
    "kb_documents.title", "messages.body_en", "messages.body_text", "messages.channel",
    "messages.from_addr", "messages.language", "messages.notes", "messages.reasons",
    "messages.subject", "messages.to_addrs", "reply_drafts.body_text", "reply_drafts.language",
    "reply_drafts.subject", "ticket_events.policy_version", "ticket_events.reason",
    "ticket_events.trace_id", "tickets.flags", "tickets.language", "tickets.primary_intent",
    "tickets.status_reason", "users.name",
}  # fmt: skip


def mark(name: str) -> str:
    return f"MARK<{name}>"


async def marked(env: Env, table: str, **values: Any) -> Any:
    """One row; a text or JSON column that is not given holds its marker."""
    fill: dict[str, Any] = {}
    for column, kind in (await rows.columns(env, table)).items():
        marker = mark(f"{table}.{column}")
        if column not in values and kind in ("text", "bpchar", "jsonb", "_text"):
            fill[column] = {"text": marker, "bpchar": marker, "_text": [marker]}.get(
                kind, {marker: marker}
            )
    return await insert(env, table, **fill, **values)


def walk(node: Any) -> Iterator[tuple[str, str]]:
    """("key" | "text", value) of every key and every string."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield "key", key
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)
    elif isinstance(node, str):
        yield "text", node


async def test_no_answer_has_a_value_that_is_never_returned(env: Env) -> None:
    now = datetime.now(UTC)
    people = [await env.user([r]) for r in rows.ROLES]
    sums = {k: digest(new_token()) for k in ("pat", "session")}
    kim, gone = uuid.uuid4(), uuid.uuid4()  # a person with a name of their own, and their key
    email = f"kim-{kim.hex[:12]}@never.example"
    await marked(env, "users", id=kim, email=email, roles=["supervisor"], active=True)
    await marked(
        env, "personal_access_tokens", id=gone, user_id=kim, token_sha256=sums["pat"],
        expires_at=now + timedelta(days=1),
    )  # fmt: skip
    await marked(env, "pat_audit", pat_id=gone, user_id=kim, action="issued")
    session = await marked(
        env, "user_sessions", user_id=kim, pat_id=gone, session_sha256=sums["session"],
        expires_at=now + timedelta(hours=8), end_reason=None,
    )  # fmt: skip
    ticket = await marked(
        env, "tickets", status="human_review", flags=[mark("tickets.flags")], priority="high",
        assignee_id=str(kim), escalated_to="compliance", buyer_id="B-1",
    )  # fmt: skip
    score = {"intent": "damage_claim", "confidence": 0.9, "evidence": "e"}
    message = await marked(
        env, "messages", ticket_id=ticket, direction="inbound", received_at=now,
        processed_at=now, sender_verified=True, buyer_id=mark("messages.buyer_id"),
        message_id=f"<{uuid.uuid4()}>{mark('messages.message_id')}",
        to_addrs=[mark("messages.to_addrs")],
        raw_sha256=mark("messages.raw_sha256"),
        auth_results={
            "address": mark("messages.auth_address"),
            "reasons": [mark("messages.reasons")],
            "authserv_id": mark("messages.authserv_id"),
            "matched_contact_id": mark("messages.matched_contact_id"),
        },
        classification={
            "primary": score, "secondary": [], "entities": {}, "urgency": "high",
            "sentiment": "neutral", "language": "en", "injection_suspected": False,
            "notes": mark("messages.notes"),
        },
    )  # fmt: skip
    photo = {"category": "damage", "description": mark("attachments.vision_summary")}
    attachment = await marked(
        env, "attachments", message_id=message, mime="image/" + mark("attachments.mime"), size=1,
        quarantined=False, vision_summary=photo,
    )  # fmt: skip
    key = attachment_key(ticket, mark("attachments.sha256"))
    await env.store.put(key, b"GIF89a", content_type="")
    path = [mark("kb_documents.title"), mark("kb_chunks.section_path")]
    chunk = await add_passage(env, f"d-{uuid.uuid4().hex[:8]}", path)
    draft = await marked(
        env, "reply_drafts", ticket_id=ticket, message_id=message, version=1, kind="reply",
        status="held", author="agent", edited_by=kim, citations=[f"kb:{chunk}"], findings=[],
    )  # fmt: skip
    await rows.hold(env, ticket, draft, "autonomy_review")
    await marked(
        env, "reply_decisions", draft_id=draft, ticket_id=ticket, user_id=kim, pat_id=gone,
        decision="release", at=rows.at(0),
    )  # fmt: skip
    await marked(
        env, "draft_suggestions", ticket_id=ticket, message_id=message, requested_by=kim,
        status="ready", reason=None, findings=[], finished_at=now,
    )  # fmt: skip
    await marked(
        env, "outbound_messages", ticket_id=ticket, message_id=message, draft_id=draft,
        kind="reply", status="sent",
    )  # fmt: skip

    action = credit_note(eur("10.00"))
    action["payload"]["evidence_uris"] = [mark("approval_requests.evidence_uris")]
    action["rationale"] = mark("approval_requests.rationale")
    approval, closed = uuid.uuid4(), uuid.uuid4()  # one that waits, one that is over
    for round_, request in enumerate((approval, closed)):
        await marked(
            env, "approval_requests", id=request, ticket_id=ticket, message_id=message,
            round=round_, actions=[action], approved_actions=None, verdicts=[None],
            approvers_required=["finance"], tier="R3", sla_business_hours=8, requested_at=now,
            remind_at=now, due_at=now, requested_by_user_id=None, status="awaiting_approval",
        )  # fmt: skip
    await env.owner_sql(
        "UPDATE app.approval_requests SET status = 'approved', approved_actions = actions,"
        " decided_at = now() WHERE id = :i",
        i=closed,
    )
    await insert(
        env, "approval_request_closures", approval_id=closed, status="voided",
        reason="erp_unavailable",
    )  # fmt: skip
    await marked(
        env, "approval_decisions", approval_id=approval, revision=1, user_id=kim, pat_id=gone,
        decision="takeover", role_key=None, edited_action=None,
    )  # fmt: skip
    await marked(env, "approval_sla_actions", approval_id=approval, kind="remind")
    jti = uuid.uuid4()
    await marked(
        env, "approval_tokens", approval_id=approval, action_index=0, jti=jti,
        expires_at=now + timedelta(minutes=10),
    )  # fmt: skip
    await marked(env, "notifications", ticket_id=ticket, kind="handoff", approval_id=None)
    await marked(env, "ticket_takeovers", ticket_id=ticket, user_id=kim)
    await marked(env, "ticket_watchers", ticket_id=ticket)
    await marked(
        env, "case_files", ticket_id=ticket, message_id=message,
        payload={
            "sender": {
                "from_header": mark("case_files.from_header"),
                "authentication_results": mark("case_files.authentication_results"),
                "contact_id": mark("case_files.contact_id"),
            },
            "sop_facts": [{"facts": mark("case_files.sop_facts")}],
            mark("case_files.key"): mark("case_files.value"),
        },
    )  # fmt: skip
    await marked(
        env, "ticket_run_leases", ticket_id=ticket, message_id=message, fence=1, expires_at=now,
        acquired_at=now,
    )  # fmt: skip
    await marked(env, "graph_node_effects", message_id=message, seq=0)
    # every known event and an unknown one, each with every forbidden key
    never = {k: mark(f"ticket_events.{k}") for k in sorted({*NEVER, "jtis", "new_key"})}
    for type_ in (*SHOWN_KEYS, "ticket.brand_new"):
        if type_ == "action.executed":
            continue
        payload = {**never, "reason": mark("ticket_events.reason")}
        await marked(
            env, "ticket_events", ticket_id=ticket, type=type_, actor="system", payload=payload
        )
    done = {"round": 0, "action_index": 0, "action_type": "issue_refund", "outcome": "ok"}
    await marked(
        env, "ticket_events", ticket_id=ticket, type="action.executed", actor=f"user:{kim}",
        payload={**never, **done},
    )  # fmt: skip

    # --- every table has a row -----------------------------------------------------------------
    async with env.owner.connect() as c:
        tables = await c.execute(
            text(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema = 'app' AND table_type = 'BASE TABLE'"
            )
        )
        for (table,) in tables.all():
            if table != "alembic_version":
                count = await c.execute(text(f"SELECT count(*) FROM app.{table}"))  # noqa: S608
                assert count.scalar_one() > 0, table

    # --- every answer ----------------------------------------------------------------------------
    number = (await env.ticket_row(ticket))["ticket_no"]
    free = [await rows.held_ticket(env) for _ in range(2)]  # one to release, one to discard
    # M7b.3: a ticket that the first of `people` has taken
    own = await rows.held_ticket(env, status="in_progress", assignee_id=str(people[0].id))
    own_reply = {"reply_id": str(uuid.uuid4()), "message_id": str(own[1]), "reply_text": "Hello."}
    own_draft = await marked(  # M8.0b: a draft that person asked for
        env, "draft_suggestions", ticket_id=own[0], message_id=own[1], requested_by=people[0].id,
        status="ready", reason=None, finished_at=now,
        findings=[{"check": "tone", "detail": mark("draft_suggestions.findings"),
                   "source": "guard"}],
    )  # fmt: skip
    done_with = await rows.add_ticket(env, status="in_progress", assignee_id=str(people[0].id))
    calls: list[tuple[str, str, dict[str, Any] | None]] = [
        ("GET", f"/v1/tickets?cursor={number + 1}", None),
        ("GET", f"/v1/tickets/{ticket}", None),
        ("GET", f"/v1/tickets/{ticket}/events", None),
        ("GET", f"/v1/tickets/{ticket}/attachments/{attachment}/image", None),
        ("GET", "/v1/approvals", None),
        ("GET", "/v1/approvals?status=voided", None),
        ("GET", f"/v1/approvals/{approval}", None),
        ("GET", f"/v1/approvals/{closed}", None),
        ("POST", f"/v1/approvals/{approval}/decision", {"decision": "approve", "revision": 1}),
        ("POST", f"/v1/tickets/{ticket}/takeover", {}),
        # M7.B6: on the marked ticket (refused: it has an owner) and on tickets that accept
        ("POST", f"/v1/tickets/{ticket}/drafts/{draft}/release", {}),
        ("POST", f"/v1/tickets/{ticket}/reply-check", {"draft_id": str(draft), "reply_text": "x"}),
        ("POST", f"/v1/tickets/{ticket}/drafts/{draft}/discard", {}),
        ("GET", f"/v1/tickets/{ticket}/reply-target", None),
        ("POST", f"/v1/tickets/{done_with}/close", {"reason": "answered"}),
        ("POST", f"/v1/tickets/{own[0]}/draft-requests", {"instruction": "Be kind."}),
        ("GET", f"/v1/tickets/{own[0]}/draft-requests/{own_draft}", None),
        ("POST", f"/v1/tickets/{own[0]}/messages/{own[1]}/sender-check", None),  # M8.9
        ("POST", f"/v1/tickets/{own[0]}/replies", own_reply),
        ("POST", f"/v1/tickets/{free[0][0]}/drafts/{free[0][2]}/release", {}),
        ("POST", f"/v1/tickets/{free[1][0]}/drafts/{free[1][2]}/discard", {}),
    ]
    paths = env.app.openapi()["paths"].items()
    served = {
        op["operationId"]
        for path, methods in paths
        if path.startswith(("/v1/tickets", "/v1/approvals"))
        for op in methods.values()
    }
    assert {operation_of(method, path) for method, path, _ in calls} == served <= set(OPERATIONS)

    hidden = [email, *sums.values(), str(gone), str(session), str(jti), *(u.token for u in people)]
    hidden += [str(u.pat_id) for u in people]
    seen: set[str] = set()
    good: set[str] = set()
    for who in people:
        for method, path, body in calls:
            resp = await env.call(who, method, path, body)
            if resp.status_code == 200:
                good.add(operation_of(method, path) or "")
            assert not [h for h in hidden if h in resp.text], path
            if path.endswith("/image"):  # a file: nothing but its own bytes
                assert resp.content == b"GIF89a"
                assert "MARK<" not in str(resp.headers)
                continue
            for kind, value in walk(resp.json()):
                assert kind != "key" or (value not in NEVER and "MARK<" not in value), path
                seen |= set(re.findall(r"MARK<([^>]+)>", value))
    assert good == served - {"approvals_decide"}  # the ticket has an owner: refused
    assert seen - SHOWN == set()
    assert SHOWN - seen == set()
