"""M7.B2: the console contract (contracts/openapi-console.json) and what the API serves of it."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from scripts import console_contract

from agent.drafting.context import DraftContextInput, KbBlock, ToolBlock, known_ids
from agent.drafting.derived import DerivedFact, NotFoundFact
from agent.nodes.escalate import case_file_payload
from api.approvals import routes, service
from api.console import models as m
from api.console.contract import contract_document
from api.console.operations import OPERATIONS
from common.approvals.models import APPROVER_ROLES, USER_ROLES
from common.tickets.models import Message, Ticket
from common.tickets.priority import PRIORITIES
from common.tickets.status import TicketStatus
from fakes.console_contract import check_body, check_response
from fakes.intake_env import build_app, make_settings
from policy.actions import TIERS
from policy.engine import DECISIONS

REPO = Path(__file__).resolve().parents[3]

# In the contract, but no running API answers them. The task that builds one shortens the list.
UNSERVED_OPERATIONS = {
    "auth_login",  # M7.B4
    "auth_logout",
    "auth_me",
    "tickets_list",  # M7.B5
    "tickets_detail",
    "tickets_events",
    "drafts_release",  # M7.B6
    "drafts_discard",
}
UNSERVED_ERROR_CODES = {
    "origin_not_allowed",  # M7.B4
    "stale_draft",  # M7.B6
    "not_held",
    "not_releasable",
    "not_discardable",
    "newer_message",
    "already_decided",
}
# names of stored values that no response may have (rest-api.md "Never returned")
NEVER = {
    "access_token",
    "token",
    "token_sha256",
    "pat_id",
    "session_id",
    "digest",
    "password",
    "raw_uri",
    "raw_sha256",
    "uri",
    "sha256",
    "headers",
    "auth_results",
    "authentication_results",
    "extracted_text",
    "policy_facts",
    "sop_facts",
    "evidence_snapshot",
    "thread_id",
    "checkpoint_ns",
    "jti",
    "against",
}


def operations(document: dict[str, Any]) -> dict[str, tuple[str, str, dict[str, Any]]]:
    return {
        operation["operationId"]: (method.upper(), path, operation)
        for path, methods in document["paths"].items()
        for method, operation in methods.items()
    }


def served() -> dict[str, tuple[str, str, dict[str, Any]]]:
    """The console operations of the app as it runs."""
    found = operations(build_app(make_settings()).openapi())
    prefixes = ("/v1/auth", "/v1/tickets", "/v1/approvals")
    return {k: v for k, v in found.items() if v[1].startswith(prefixes)}


# --- drift ------------------------------------------------------------------------------------
def test_the_committed_document_is_what_the_models_give() -> None:
    assert console_contract.main(["--check"]) == 0, "run make console-contract and commit the file"


def test_check_reports_a_difference(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    changed = tmp_path / "openapi-console.json"
    changed.write_text("{}\n")
    monkeypatch.setattr(console_contract, "CONTRACT", changed)
    assert console_contract.main(["--check"]) == 1
    assert console_contract.main([]) == 0
    assert console_contract.main(["--check"]) == 0


def test_the_document_has_every_operation_once_with_its_roles_and_codes() -> None:
    found = operations(contract_document())
    assert set(found) == set(OPERATIONS)
    for name, (_, _, documented) in found.items():
        op = OPERATIONS[name]
        assert documented["x-roles"] == list(op.roles or ())
        codes = {
            int(status): tuple(r["x-error-codes"])
            for status, r in documented["responses"].items()
            if "x-error-codes" in r
        }
        assert codes == op.errors
        assert set(documented["responses"]) == {str(s) for s in (op.status, *op.errors)}


# --- served and unserved ----------------------------------------------------------------------
def test_the_running_api_serves_exactly_the_other_operations() -> None:
    assert set(served()) == set(OPERATIONS) - UNSERVED_OPERATIONS


def test_a_served_operation_is_the_one_of_the_contract() -> None:
    contract = operations(contract_document())
    for name, (method, path, live) in served().items():
        wanted_method, wanted_path, wanted = contract[name]
        assert (method, path) == (wanted_method, wanted_path)
        for key in ("requestBody", "responses", "summary", "x-roles"):
            assert live.get(key) == wanted.get(key), (name, key)
        own = [p for p in wanted.get("parameters", []) if p["in"] != "header"]
        assert live.get("parameters", []) == own


def test_no_code_gives_an_unserved_error_code_yet() -> None:
    sources = [
        p.read_text(encoding="utf-8")
        for p in (REPO / "apps" / "api" / "src" / "api").rglob("*.py")
        if p.parent.name != "console"
    ]
    given = {c for c in get_args(m.ErrorCode) if any(f'"{c}"' in s for s in sources)}
    assert given == set(get_args(m.ErrorCode)) - UNSERVED_ERROR_CODES


# --- what may not be there --------------------------------------------------------------------
def _names(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        yield from node.get("properties", {})
        for value in node.values():
            yield from _names(value)
    elif isinstance(node, list):
        for value in node:
            yield from _names(value)


def test_no_response_model_names_a_value_that_is_never_returned() -> None:
    schemas = dict(contract_document()["components"]["schemas"])
    assert set(schemas.pop("LoginBody")["properties"]) == {"access_token"}  # a request only
    assert set(_names(schemas)) & NEVER == set()


# --- closed sets and limits come from the code --------------------------------------------------
def test_the_closed_sets_are_those_of_the_code() -> None:
    assert get_args(m.Role) == USER_ROLES
    assert get_args(m.KeyRole) == APPROVER_ROLES
    assert set(get_args(m.ActionType)) == set(TIERS)
    assert set(get_args(m.Tier)) == set(TIERS.values())
    assert set(get_args(m.PolicyDecision)) == DECISIONS
    assert get_args(m.Priority) == PRIORITIES
    assert get_args(m.TicketStatusName) == tuple(s.value for s in TicketStatus)
    assert set(OPERATIONS["approvals_list"].roles or ()) == routes.READ_ROLES
    assert set(OPERATIONS["approvals_detail"].roles or ()) == routes.READ_ROLES
    assert set(OPERATIONS["approvals_decide"].roles or ()) == service.KEY_ROLES
    assert set(OPERATIONS["tickets_takeover"].roles or ()) == service.TAKEOVER_ROLES


def test_a_comment_has_at_most_1000_characters_in_both_bodies() -> None:
    schemas = contract_document()["components"]["schemas"]
    for name in ("DecisionBody", "ReplyDecisionBody"):
        assert schemas[name]["properties"]["comment"]["maxLength"] == 1000


@pytest.mark.parametrize("bad", ["x" * 1001, "a\x00b", "\udc80"])
def test_a_release_comment_the_database_cannot_hold_is_refused(bad: str) -> None:
    assert m.ReplyDecisionBody.model_validate({}).comment == ""
    with pytest.raises(ValidationError):
        m.ReplyDecisionBody(comment=bad)


def test_the_access_token_is_not_in_the_text_of_the_login_body() -> None:
    body = m.LoginBody.model_validate({"access_token": "hlpat_secret"})
    assert "hlpat_secret" not in repr(body) + str(body) + body.model_dump_json()


def test_the_citation_kinds_are_those_a_draft_may_cite() -> None:
    ids = known_ids(
        DraftContextInput(
            language="en",
            subtasks=["order_status"],
            current="",
            verdicts=[("order_status", {})],
            tools=[ToolBlock(tag="s0-c0", content=None)],
            kb=[KbBlock(chunk_id="refund-policy:v1:002", block="")],
            executed=[{"action_type": "issue_refund"}],
            derived=[DerivedFact(tag="derived:open_balance:INV-1", content={})],
            not_found=[NotFoundFact(tag="not_found:SO-1", content={})],
        )
    )
    assert {i.partition(":")[0] for i in ids} == set(get_args(m.CitationKind))


# --- the case file: the shape `escalate` stores -------------------------------------------------
def test_a_stored_case_file_gives_the_contract_shape() -> None:
    message_id = uuid4()
    stored = case_file_payload(
        {
            "ticket_id": str(uuid4()),
            "message_id": str(message_id),
            "classification": {
                "primary": {"intent": "refund_request", "confidence": 0.9, "evidence": "x"},
                "secondary": [],
                "entities": {"so_numbers": ["SO-1"]},
            },
            "proposed_actions": [{"action_type": "issue_refund", "tier": "R3", "so_no": "SO-1"}],
            "sop_results": [
                {"verdict": {"policy_id": "p", "policy_version": "1", "decision": "escalate"}}
            ],
        },
        ticket=Ticket(ticket_no=1, flags=["bec_suspected"]),
        message=Message(received_at=datetime(2026, 12, 8, tzinfo=UTC)),
        headers={"from_header": "a@b", "reply_to": None, "authentication_results": "mx; spf=pass"},
        reasons=["bec_suspected"],
    )

    def only(model: type[m.BaseModel], value: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in value.items() if k in model.model_fields}

    top = only(m.CaseFile, stored)
    shown = m.CaseFile.model_validate(
        {
            **top,
            "id": uuid4(),
            "message_id": message_id,
            "created_at": datetime(2026, 12, 8, tzinfo=UTC),
            "sender": only(m.CaseSender, stored["sender"]),
            "proposed_actions": [only(m.CaseAction, a) for a in stored["proposed_actions"]],
        }
    )
    assert set(stored) - set(m.CaseFile.model_fields) == {"ticket_no", "received_at", "sop_facts"}
    assert shown.verdicts[0].decision == "escalate"
    assert shown.entities.so_numbers == ["SO-1"]


# --- the checker the API tests use ---------------------------------------------------------------
RESULT = {"approval_id": str(uuid4()), "status": "rejected", "resume_enqueued": True}


def answer(status: int, body: Any) -> Any:
    return httpx.Response(status, json=body)


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (200, {**RESULT, "token": "x"}),  # an unknown key
        (200, {k: v for k, v in RESULT.items() if k != "resume_enqueued"}),  # a missing key
        (200, {**RESULT, "resume_enqueued": "true"}),  # another type
        (200, {**RESULT, "status": "consumed"}),  # another status
        (418, {"error": "not_found"}),  # an undocumented status
        (409, {"error": "stale_draft"}),  # a code of another operation
        (409, {"error": "not_pending"}),  # its detail is missing
        (404, {"error": "not_found", "status": "x"}),  # a detail of another code
        (404, {"detail": "Not Found"}),  # not the error model
    ],
)
def test_the_checker_refuses(status: int, body: Any) -> None:
    with pytest.raises(AssertionError):
        check_response("POST", f"/v1/approvals/{uuid4()}/decision", answer(status, body))


def test_the_checker_accepts_real_answers_and_ignores_other_paths() -> None:
    path = f"/v1/approvals/{uuid4()}/decision"
    check_response("POST", path, answer(200, RESULT))
    check_response("POST", path, answer(409, {"error": "stale_revision", "revision": 2}))
    check_response("GET", "/healthz", answer(200, {"status": "ok"}))


def test_the_checker_wants_an_unserved_field_to_be_missing() -> None:
    item = {"user_id": str(uuid4()), "name": "Sam", "roles": ["supervisor"]}
    without = {k: v for k, v in item.items() if k != "name"}
    check_body(m.SessionUser, json.dumps(without).encode(), frozenset({"name"}))
    with pytest.raises(AssertionError, match="sent now"):
        check_body(m.SessionUser, json.dumps(item).encode(), frozenset({"name"}))
    with pytest.raises(AssertionError, match="does not fit"):
        check_body(m.SessionUser, json.dumps(without).encode())
