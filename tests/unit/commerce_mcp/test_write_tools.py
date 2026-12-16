# ruff: noqa: PT018
"""commerce-mcp write tools (M2.3, contracts/mcp-tools.md "Write tools"): surface, ownership,
tiers and tokens, policy-driven outcomes of each tool.

Everything goes through the SDK's in-memory `Client` against `build_server(Deps(...))` with the
FakeErpAdapter, an `InMemoryMcpStore`, a TestSigner keyset and the shipped policies. Harness and
seed data: tests/fakes/mcp_write_env.py (order SO-2026-01842: DELIVERED, paid EUR 18,400, order
version 7, FX 1 EUR = 1.08 USD)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from fakes.mcp_write_env import (
    BUYER,
    CONTACT,
    FOREIGN_CONTACT,
    FOREIGN_SO,
    MUG_SKU,
    SO,
    SO_PENDING,
    SO_PROD,
    TABLE_SKU,
    WriteEnv,
    eur,
    money_json,
)

R1 = {"send_document", "create_claim"}
R2 = {"request_order_change", "cancel_order", "create_rma", "update_contact"}
R3 = {"issue_credit_note", "issue_refund"}
WRITE_TOOLS = R1 | R2 | R3


def hash_args(tool: str, call: dict[str, Any]) -> dict[str, Any]:
    """The payload-hash arguments of a call: every declared argument (absent optional ones as
    None) except expected_version, idempotency_key and approval_token."""
    declared: dict[str, list[str]] = {
        "request_order_change": ["so_no", "changes", "ship_to"],
        "cancel_order": ["so_no", "reason_code"],
        "create_rma": ["so_no", "lines", "reason_code"],
        "update_contact": ["contact_id", "fields"],
    }
    out = {name: call.get(name) for name in declared[tool]}
    if tool == "update_contact":  # ContactFieldsIn always carries all three fields
        out["fields"] = {"name": None, "phone": None, "role": None, **(out["fields"] or {})}
    return out


@pytest.fixture
def env(tmp_path: Path) -> WriteEnv:
    return WriteEnv(tmp_path)


def minimal_args(tool: str, *, key: str = "K-min", version: str = "7") -> dict[str, Any]:
    """Valid arguments of each write tool on the seeded data (own entities)."""
    base: dict[str, dict[str, Any]] = {
        "send_document": {"so_no": SO, "doc_type": "CI", "to_contact_id": CONTACT},
        "create_claim": {
            "so_no": SO,
            "type": "damage",
            "lines": [{"sku": MUG_SKU, "qty_affected": 2}],
            "description": "crushed",
            "evidence_uris": ["s3://harborline-evidence/x/1.jpg"],
        },
        "request_order_change": {
            "so_no": SO_PROD,
            "expected_version": version,
            "changes": [{"sku": TABLE_SKU, "new_qty": 25}],
        },
        "cancel_order": {"so_no": SO_PROD, "expected_version": version, "reason_code": "changed"},
        "create_rma": {
            "so_no": SO,
            "expected_version": version,
            "lines": [{"sku": MUG_SKU, "qty": 2}],
            "reason_code": "damaged",
        },
        "update_contact": {"contact_id": CONTACT, "fields": {"phone": "+45 5555 0102"}},
        "issue_credit_note": {
            "so_no": SO,
            "expected_version": version,
            "amount": money_json(eur("1150.00")),
            "reason_code": "goods_damaged",
        },
        "issue_refund": {
            "so_no": SO,
            "expected_version": version,
            "amount": money_json(eur("1150.00")),
            "method": "original_method",
            "reason_code": "overpayment",
        },
    }
    return {**base[tool], "idempotency_key": key}


FOREIGN_OVERRIDES: dict[str, dict[str, Any]] = {
    "send_document": {"so_no": FOREIGN_SO, "to_contact_id": FOREIGN_CONTACT},
    "create_claim": {"so_no": FOREIGN_SO},
    "request_order_change": {"so_no": FOREIGN_SO},
    "cancel_order": {"so_no": FOREIGN_SO},
    "create_rma": {"so_no": FOREIGN_SO},
    "update_contact": {"contact_id": FOREIGN_CONTACT},
    "issue_credit_note": {"so_no": FOREIGN_SO},
    "issue_refund": {"so_no": FOREIGN_SO},
}


# --- surface ----
async def test_write_tools_registered_with_annotations(env: WriteEnv) -> None:
    tools = await env.list_tools()
    assert set(tools) >= WRITE_TOOLS
    for name in WRITE_TOOLS:
        ann = tools[name].annotations
        assert ann is not None, name
        assert ann.read_only_hint is False, name
        assert ann.idempotent_hint is True, name
    for name in R2 | R3:
        assert tools[name].annotations.destructive_hint is True, name  # type: ignore[union-attr]
    for name in R1:
        assert not tools[name].annotations.destructive_hint, name  # type: ignore[union-attr]


async def test_forbidden_capabilities_stay_absent(env: WriteEnv) -> None:
    tools = await env.list_tools()
    assert not {
        "change_company_bank_details",
        "change_contact_email",
        "create_buyer",
        "raw_sql",
        "apply_discount",
    } & set(tools)


@pytest.mark.parametrize("tool", sorted(WRITE_TOOLS))
async def test_every_write_requires_an_idempotency_key(env: WriteEnv, tool: str) -> None:
    args = minimal_args(tool)
    del args["idempotency_key"]
    error = await env.err(tool, args)
    assert error["type"] == "ValidationError"
    assert "idempotency_key" in error["details"]["fields"]


@pytest.mark.parametrize("tool", sorted(WRITE_TOOLS))
@pytest.mark.parametrize("key", ["", "k" * 201])
async def test_idempotency_key_length_is_1_to_200(env: WriteEnv, tool: str, key: str) -> None:
    error = await env.err(tool, minimal_args(tool, key=key))
    assert error["type"] == "ValidationError"


@pytest.mark.parametrize("tool", sorted(WRITE_TOOLS))
async def test_every_write_requires_acting_buyer(env: WriteEnv, tool: str) -> None:
    error = await env.err(tool, minimal_args(tool), buyer=None)
    assert error["type"] == "Unauthorized"
    assert env.audit() == []


@pytest.mark.parametrize("tool", sorted(WRITE_TOOLS))
async def test_every_write_requires_ticket_id(env: WriteEnv, tool: str) -> None:
    error = await env.err(tool, minimal_args(tool), ticket=None)
    assert error["type"] == "Unauthorized"
    assert env.audit() == []


@pytest.mark.parametrize("tool", sorted(WRITE_TOOLS))
async def test_foreign_entity_is_not_found_and_leaves_no_trace(env: WriteEnv, tool: str) -> None:
    args = {**minimal_args(tool, key="K-foreign"), **FOREIGN_OVERRIDES[tool]}
    foreign_version = await env.version(FOREIGN_SO, buyer="B-20001")
    if "expected_version" in args:
        args["expected_version"] = foreign_version  # even the right version must not leak
    error = await env.err(tool, args)
    assert error["type"] == "NotFound"
    assert env.audit() == []  # refused before the ownership check passed: nothing to audit
    assert await env.idem("K-foreign") is None
    assert not any(c.startswith(("create_", "cancel", "change_")) for c in env.erp.calls)


# --- R1: no token ----
async def test_send_document_registers_the_send_without_a_token(env: WriteEnv) -> None:
    out = await env.ok("send_document", minimal_args("send_document", key="K-doc"))
    assert out  # projection is the contract's: a document view
    docs = await env.erp.list_documents(BUYER, SO)
    sent = next(d for d in docs if d.doc_type == "CI")
    assert sent.sent_to == "anna.larsen@nordhavn.example" and sent.sent_at is not None


async def test_send_document_only_to_verified_contacts_of_the_buyer(env: WriteEnv) -> None:
    args = {**minimal_args("send_document", key="K-doc2"), "to_contact_id": "C-10421-2"}
    error = await env.err("send_document", args)  # unverified contact of the same buyer
    assert error["type"] in {"ValidationError", "NotFound", "PolicyRejected"}
    assert (await env.erp.list_documents(BUYER, SO))[0].sent_at is None


async def test_create_claim_records_the_claim_and_its_evidence(env: WriteEnv) -> None:
    claim_id = await env.open_claim("K-claim", qty=12, evidence=["s3://e/1.jpg", "s3://e/2.jpg"])
    claims = (await env.ok("get_claims", {"so_no": SO}))["claims"]
    assert [c["claim_id"] for c in claims] == [claim_id]
    assert await _maybe(env.store.claim_evidence_count(claim_id)) == 2
    assert env.erp.calls.count("create_claim") == 1


async def test_create_claim_without_evidence_counts_zero(env: WriteEnv) -> None:
    claim_id = await env.open_claim("K-claim0", evidence=[])
    assert await _maybe(env.store.claim_evidence_count(claim_id)) == 0


# --- R2/R3: the token rule ----
@pytest.mark.parametrize("tool", ["issue_credit_note", "issue_refund"])
async def test_money_write_above_auto_band_needs_a_token(env: WriteEnv, tool: str) -> None:
    claim_id = await env.claim_for(SO, eur("1150.00"))
    args = {**minimal_args(tool, key="K-notoken"), "claim_id": claim_id}
    error = await env.err(tool, args)
    assert error["type"] == "Unauthorized"
    assert await env.refunds() == []
    assert await env.idem("K-notoken") is None  # nothing pending: refused before begin_write


async def test_auto_approve_band_executes_without_a_token(tmp_path: Path) -> None:
    env = WriteEnv(tmp_path, auto_execute={"issue_credit_note"})  # G9: allowlisted
    claim_id = await env.open_claim("K-claim", qty=12)  # 12 mugs x EUR 8.00 = EUR 96.00
    args = await env.credit_args("K-auto", eur("96.00"), claim_id=claim_id)
    out = await env.ok("issue_credit_note", args)
    assert out["amount"] == money_json(eur("96.00"))
    assert set(out) == {"credit_note_id", "number", "amount", "invoice_number", "order_version"}
    (note,) = await env.credit_notes()
    assert note["amount"] == money_json(eur("96.00"))
    order = await env.ok("get_order", {"ref": SO})
    assert order["refunded"] == money_json(eur("96.00"))


async def test_token_scope_mismatch_on_amount_is_unauthorized(env: WriteEnv) -> None:
    claim_id = await env.claim_for(SO, eur("1150.00"))
    token = env.token(
        "issue_credit_note",
        "K-scope",
        amount=eur("900.00"),
        claim_id=claim_id,
        # only amount differs
        args=env.money_hash_args("issue_credit_note", SO, eur("1150.00"), claim_id=claim_id),
    )
    args = await env.credit_args("K-scope", eur("1150.00"), token=token, claim_id=claim_id)
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "Unauthorized"
    assert await env.credit_notes() == []


@pytest.mark.parametrize(
    "change",
    [
        {"so_no": "SO-2026-01901"},
        {"tool": "issue_refund"},
        {"ticket": "HL-#999999"},
        {"key": "K-other-key"},
    ],
    ids=["entity", "action_type", "ticket", "idempotency_key"],
)
async def test_token_bound_to_every_scope_field(env: WriteEnv, change: dict[str, Any]) -> None:
    scope_kw: dict[str, Any] = {"so_no": SO, "tool": "issue_credit_note", "key": "K-bound"}
    scope_kw.update(change)
    claim_id = await env.claim_for(SO, eur("1150.00"))
    token = env.token(
        scope_kw["tool"],
        scope_kw["key"],
        so_no=scope_kw["so_no"],
        amount=eur("1150.00"),
        ticket=scope_kw.get("ticket", "HL-#100231"),
        # only the field under test differs from the call: version and payload hash match it
        version=env.order_version(SO),
        args=env.money_hash_args(scope_kw["tool"], SO, eur("1150.00"), claim_id=claim_id),
        claim_id=claim_id,
    )
    args = await env.credit_args("K-bound", eur("1150.00"), token=token, claim_id=claim_id)
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "Unauthorized"
    assert await env.credit_notes() == []


async def test_valid_supervisor_token_executes_the_credit_note(env: WriteEnv) -> None:
    claim_id = await env.claim_for(SO, eur("1150.00"))
    token = env.token("issue_credit_note", "K-sup", amount=eur("1150.00"), claim_id=claim_id)
    out = await env.ok(
        "issue_credit_note",
        await env.credit_args("K-sup", eur("1150.00"), token=token, claim_id=claim_id),
    )
    assert out["amount"] == money_json(eur("1150.00"))
    assert [n["amount"] for n in await env.credit_notes()] == [money_json(eur("1150.00"))]


async def test_token_roles_must_cover_the_verdict(env: WriteEnv) -> None:
    # EUR 2,400 = USD 2,592 > 2,000: finance AND supervisor. A supervisor-only token is not enough.
    claim_id = await env.claim_for(SO, eur("2400.00"))
    token = env.token(
        "issue_refund", "K-2k", amount=eur("2400.00"), roles=["supervisor"], claim_id=claim_id
    )
    args = await env.refund_args("K-2k", eur("2400.00"), token=token, claim_id=claim_id)
    error = await env.err("issue_refund", args)
    assert error["type"] == "Unauthorized"
    assert await env.refunds() == []
    assert await env.idem("K-2k") is None  # refused before begin_write: the jti is not burned


async def test_two_key_token_executes_once(env: WriteEnv) -> None:
    claim_id = await env.claim_for(SO, eur("2400.00"))
    token = env.token(
        "issue_refund",
        "K-2k",
        amount=eur("2400.00"),
        roles=["finance", "supervisor"],
        approver_ids=("fei", "sam"),
        claim_id=claim_id,
    )
    args = await env.refund_args("K-2k", eur("2400.00"), token=token, claim_id=claim_id)
    first = await env.ok("issue_refund", args)
    again = await env.ok("issue_refund", args)  # same key: the original result
    assert again == first
    assert first["amount"] == money_json(eur("2400.00"))
    assert len(await env.refunds()) == 1


async def test_credit_note_currency_must_match_the_order(env: WriteEnv) -> None:
    token = env.token("issue_credit_note", "K-usd", amount=None)
    args = await env.credit_args("K-usd", eur("1150.00"), token=token)
    args["amount"] = {"amount_minor": 115000, "currency": "USD"}
    error = await env.err("issue_credit_note", args)
    assert error["type"] in {"Unauthorized", "ValidationError", "PolicyRejected"}
    assert await env.credit_notes() == []


# --- cancel_order ----
async def test_cancel_in_production_returns_the_policy_fee_and_needs_approval(
    env: WriteEnv,
) -> None:
    version = await env.version(SO_PROD)
    args = {**minimal_args("cancel_order", key="K-cxl", version=version)}
    error = await env.err("cancel_order", args)
    assert error["type"] == "Unauthorized"  # CXL-FEE-IN-PRODUCTION: a supervisor approves
    token = env.token(
        "cancel_order", "K-cxl", so_no=SO_PROD, amount=None, args=hash_args("cancel_order", args)
    )
    out = await env.ok("cancel_order", {**args, "approval_token": token})
    assert set(out) >= {"so_no", "status", "version", "fee"}
    assert out["so_no"] == SO_PROD and out["status"] == "CANCELLED"
    # 15% of the order's EUR 1,000.00 lines
    assert out["fee"] == money_json(eur("150.00"))


async def test_cancel_pending_deposit_is_free_and_auto(tmp_path: Path) -> None:
    env = WriteEnv(tmp_path, auto_execute={"cancel_order"})  # G9: allowlisted
    version = await env.version(SO_PENDING)
    args = {**minimal_args("cancel_order", key="K-free", version=version), "so_no": SO_PENDING}
    out = await env.ok("cancel_order", args)
    assert out["status"] == "CANCELLED"
    assert out["fee"] == money_json(eur(0))


async def test_cancel_shipped_or_delivered_is_policy_rejected(env: WriteEnv) -> None:
    args = {**minimal_args("cancel_order", key="K-late"), "so_no": SO}  # DELIVERED
    error = await env.err("cancel_order", args)
    assert error["type"] == "PolicyRejected"
    assert "CXL-AFTER-SHIPPING" in error["details"]["rule_ids"]
    assert error["details"]["decision"] == "reject"
    assert "cancel_order" not in env.erp.calls


# --- request_order_change ----
async def test_order_change_to_a_sanctioned_destination_escalates(env: WriteEnv) -> None:
    version = await env.version(SO_PROD)
    args = {
        "so_no": SO_PROD,
        "expected_version": version,
        # Assumption (contracts leave the shape open): ship_to is an object with a `country`.
        "ship_to": {"line1": "1 Harbour Rd", "city": "Port", "country": "Restrictedland"},
        "idempotency_key": "K-ship",
    }
    error = await env.err("request_order_change", args)
    assert error["type"] == "PolicyRejected"
    assert error["details"]["decision"] == "escalate"
    assert "CHG-SANCTIONS-SCREEN" in error["details"]["rule_ids"]
    assert "change_order_lines" not in env.erp.calls


async def test_order_change_after_ready_to_ship_is_rejected(env: WriteEnv) -> None:
    args = {**minimal_args("request_order_change", key="K-late"), "so_no": SO}  # DELIVERED
    error = await env.err("request_order_change", args)
    assert error["type"] == "PolicyRejected"
    assert "CHG-TOO-LATE" in error["details"]["rule_ids"]


async def test_order_change_in_production_needs_a_token(env: WriteEnv) -> None:
    version = await env.version(SO_PROD)
    error = await env.err(
        "request_order_change", minimal_args("request_order_change", key="K-qty", version=version)
    )
    assert error["type"] == "Unauthorized"  # CHG-BEFORE-READY: a supervisor approves
    assert "change_order_lines" not in env.erp.calls


async def test_order_change_qty_with_a_supervisor_token_executes_once(env: WriteEnv) -> None:
    version = await env.version(SO_PROD)
    args = minimal_args("request_order_change", key="K-qty-ok", version=version)
    token = env.token(
        "request_order_change",
        "K-qty-ok",
        so_no=SO_PROD,
        amount=None,
        args=hash_args("request_order_change", args),
    )
    before = len(env.audit())
    out = await env.ok("request_order_change", {**args, "approval_token": token})
    assert out
    assert await env.version(SO_PROD) != version
    lines = (await env.ok("get_order", {"ref": SO_PROD}))["lines"]
    assert next(ln for ln in lines if ln["sku"] == TABLE_SKU)["qty"] == 25
    again = await env.ok("request_order_change", {**args, "approval_token": token})
    assert again == out  # same key: the original result, no second change
    assert env.erp.calls.count("change_order_lines") == 1
    entries = env.audit()
    assert entries[before].tool == "request_order_change" and entries[before].outcome == "ok"
    assert "CHG-BEFORE-READY" in entries[before].rule_ids


# --- R2 tools without a policy: always a token ----
async def test_update_contact_always_needs_a_token(env: WriteEnv) -> None:
    error = await env.err("update_contact", minimal_args("update_contact", key="K-uc"))
    assert error["type"] == "Unauthorized"
    token = env.token(
        "update_contact",
        "K-uc",
        entity_type="res.partner",
        entity_id=CONTACT,
        amount=None,
        args=hash_args("update_contact", minimal_args("update_contact", key="K-uc")),
    )
    out = await env.ok(
        "update_contact", {**minimal_args("update_contact", key="K-uc"), "approval_token": token}
    )
    assert out
    assert (await env.erp.find_contact_by_email("anna.larsen@nordhavn.example")).phone == (
        "+45 5555 0102"
    )


async def test_update_contact_cannot_change_the_email(env: WriteEnv) -> None:
    args = {**minimal_args("update_contact", key="K-mail"), "fields": {"email": "x@evil.example"}}
    error = await env.err("update_contact", args)
    assert error["type"] in {"ValidationError", "Unauthorized"}
    contact = await env.erp.find_contact_by_email("anna.larsen@nordhavn.example")
    assert contact is not None and contact.email == "anna.larsen@nordhavn.example"


async def test_create_rma_always_needs_a_token(env: WriteEnv) -> None:
    error = await env.err("create_rma", minimal_args("create_rma", key="K-rma"))
    assert error["type"] == "Unauthorized"
    assert "create_rma" not in env.erp.calls
    token = env.token(
        "create_rma",
        "K-rma",
        amount=None,
        args=hash_args("create_rma", minimal_args("create_rma", key="K-rma")),
    )
    out = await env.ok(
        "create_rma", {**minimal_args("create_rma", key="K-rma"), "approval_token": token}
    )
    assert out
    assert env.erp.calls.count("create_rma") == 1


async def _maybe(value: Any) -> Any:
    from fakes.mcp_write_env import maybe_await

    return await maybe_await(value)
