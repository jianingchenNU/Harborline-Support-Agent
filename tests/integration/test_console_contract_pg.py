# ruff: noqa: F811, F401
"""M7.B2: the contract against the database: every stored field has a column that `app_api` may
read and the same nullability, every closed set is the CHECK constraint, and an operation that is
only in the contract is a plain 404."""

from __future__ import annotations

import re
import uuid
from typing import Any, get_args

import httpx
import pytest
from pydantic import BaseModel
from sqlalchemy import text

from api.console import models as m
from fakes.m54b_env import Env
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration

# (model, table, {field: column}); a field that code computes is not here
SOURCES: list[tuple[type[BaseModel], str, dict[str, str]]] = [
    (m.SessionUser, "users", {"user_id": "id", "name": "name", "roles": "roles"}),
    (
        m.TicketSummary,
        "tickets",
        {
            f: f
            for f in (
                "id", "ticket_no", "status", "status_reason", "flags", "priority",
                "primary_intent", "sla_due_at", "created_at", "updated_at",
            )
        },
    ),
    (m.TicketDetail, "tickets", {f: f for f in ("language", "buyer_id", "escalated_to")}),
    (
        m.TicketMessage,
        "messages",
        {
            f: f
            for f in (
                "id", "direction", "channel", "from_addr", "to_addrs", "subject", "body_text",
                "body_en", "language", "received_at", "processed_at", "classification",
            )
        },
    ),
    (
        m.MessageAttachment,
        "attachments",
        {
            "id": "id", "filename": "filename", "mime": "mime", "size": "size",
            "quarantined": "quarantined", "quarantine_reason": "quarantine_reason",
            "summary": "vision_summary",
        },
    ),
    (
        m.TicketDraft,
        "reply_drafts",
        {
            f: f
            for f in (
                "id", "message_id", "version", "kind", "status", "language", "subject",
                "body_text", "author", "created_at", "findings", "citations",
            )
        },
    ),
    (m.DraftDelivery, "outbound_messages", {"status": "status", "sent_at": "sent_at"}),
    (
        m.ApprovalDetail,
        "approval_requests",
        {
            f: f
            for f in (
                "id", "ticket_id", "message_id", "round", "tier", "status", "revision",
                "approvers_required", "assigned_to", "requested_at", "due_at", "decided_at",
                "verdicts",
            )
        }
        | {"proposed_actions": "actions"},
    ),
    (
        m.ApprovalDecisionRow,
        "approval_decisions",
        {
            f: f
            for f in (
                "id", "revision", "user_id", "decision", "role_key", "edited_action",
                "policy_version", "comment", "at", "replaces_decision_id",
            )
        },
    ),
    (
        m.TicketEventItem,
        "ticket_events",
        {f: f for f in ("id", "type", "actor", "at", "payload", "policy_version", "trace_id")},
    ),
    (m.CaseFile, "case_files", {f: f for f in ("id", "message_id", "created_at", "reasons")}),
]  # fmt: skip


async def test_every_stored_field_has_a_readable_column_of_the_same_nullability(env: Env) -> None:
    async with env.owner.connect() as c:
        rows = await c.execute(
            text(
                "SELECT table_name, column_name, is_nullable = 'YES',"
                " has_column_privilege('app_api', format('app.%I', table_name), column_name,"
                " 'SELECT') FROM information_schema.columns WHERE table_schema = 'app'"
            )
        )
        columns = {(r[0], r[1]): (r[2], r[3]) for r in rows}
    for model, table, fields in SOURCES:
        for field, column in fields.items():
            nullable, readable = columns[(table, column)]
            accepts_null = type(None) in get_args(model.model_fields[field].annotation)
            assert readable, (table, column)
            assert accepts_null == nullable, (model.__name__, field)


# what the title and the section of a `kb` citation need; M7.B3 grants exactly these columns
KB_SOURCE = {("kb_documents", c) for c in ("doc_id", "version", "title")} | {
    ("kb_chunks", c) for c in ("chunk_id", "section_path")
}


async def test_the_api_reads_of_the_knowledge_base_only_the_source_of_a_citation(env: Env) -> None:
    """Migration 0013: these columns of `kb_documents` and `kb_chunks` and no other."""
    async with env.owner.connect() as c:
        rows = await c.execute(
            text(
                "SELECT table_name, column_name,"
                " has_column_privilege('app_api', format('app.%I', table_name), column_name,"
                " 'SELECT') FROM information_schema.columns"
                " WHERE table_schema = 'app' AND table_name IN ('kb_documents', 'kb_chunks')"
            )
        )
        columns = {(r[0], r[1]): r[2] for r in rows}
    assert set(columns) >= KB_SOURCE
    assert {column for column, readable in columns.items() if readable} == KB_SOURCE


# constraint -> (closed set of the contract, values the database does not accept yet: M7.B3)
CHECKS: dict[str, tuple[Any, set[str]]] = {
    "ck_tickets_status": (m.TicketStatusName, set()),
    "ck_approval_requests_tier": (m.Tier, set()),
    "ck_approval_request_closures_reason": (m.ClosureReason, set()),
    "ck_approval_decisions_decision": (m.DecisionKind, set()),
    "ck_approval_decisions_role_key": (m.KeyRole, set()),
    "ck_reply_drafts_kind": (m.DraftKind, set()),
    "ck_reply_drafts_status": (m.DraftStatus, set()),
    "ck_outbound_messages_status": (m.DeliveryStatus, set()),
    "ck_users_roles": (m.Role, set()),
}


async def test_the_closed_sets_are_the_check_constraints(env: Env) -> None:
    async with env.owner.connect() as c:
        rows = await c.execute(
            text(
                "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint"
                " WHERE connamespace = 'app'::regnamespace AND contype = 'c'"
            )
        )
        values = {r[0]: set(re.findall(r"'([a-zA-Z0-9_]+)'::", r[1])) for r in rows}
    for name, (closed_set, not_yet) in CHECKS.items():
        assert values[name] == set(get_args(closed_set)) - not_yet, name
    status = values["ck_approval_requests_status"] | values["ck_approval_request_closures_status"]
    assert status == set(get_args(m.RequestStatus))


async def test_an_operation_that_is_only_in_the_contract_is_not_answered(env: Env) -> None:
    """With a valid token, so that the 404 is the router's and not a refusal."""
    sam = await env.user(["supervisor"])
    ticket, draft = await env.ticket(), uuid.uuid4()
    transport = httpx.ASGITransport(app=env.app)
    headers = {"Authorization": f"Bearer {sam.token}"}
    async with httpx.AsyncClient(
        transport=transport, base_url="http://t", headers=headers
    ) as client:
        for method, path in (
            ("POST", "/v1/auth/login"),
            ("POST", "/v1/auth/logout"),
            ("GET", "/v1/auth/me"),
            ("GET", "/v1/tickets"),
            ("GET", f"/v1/tickets/{ticket}"),
            ("GET", f"/v1/tickets/{ticket}/events"),
            ("POST", f"/v1/tickets/{ticket}/drafts/{draft}/release"),
            ("POST", f"/v1/tickets/{ticket}/drafts/{draft}/discard"),
        ):
            resp = await client.request(method, path, json={} if method == "POST" else None)
            assert (resp.status_code, resp.json()) == (404, {"detail": "Not Found"}), path
