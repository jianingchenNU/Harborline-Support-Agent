"""Approval tokens are bound to the state and the arguments the approver saw (M2.3 review fixes
1 and 1b). A token carries `ver` (the order's version, or `contact_version` for a contact) and
`ph` (`payload_hash(tool, buyer, args)`); a mismatch is "approval token scope mismatch", raised
in the token step, so the jti is NOT burned and nothing is written; a fresh token then works.

Order of checks the cases rely on: version (Conflict) runs before the token step, so a call that
reaches the token step has expected_version == current, and the token's `ver` is compared to it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from fakes.mcp_write_env import (
    CONTACT,
    MUG_SKU,
    SO,
    SO_PROD,
    TABLE_SKU,
    WriteEnv,
    eur,
    maybe_await,
)

WRITE_CALL = {
    "cancel_order": "cancel_order",
    "request_order_change": "change_order_lines",
    "create_rma": "create_rma",
}


@pytest.fixture
def env(tmp_path: Path) -> WriteEnv:
    return WriteEnv(tmp_path)


def plan(tool: str, **over: Any) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """(so_no, call arguments without version/key/token, payload-hash arguments)."""
    so_no, call = {
        "cancel_order": (SO_PROD, {"reason_code": "changed"}),
        "request_order_change": (SO_PROD, {"changes": [{"sku": TABLE_SKU, "new_qty": 25}]}),
        "create_rma": (SO, {"lines": [{"sku": MUG_SKU, "qty": 2}], "reason_code": "damaged"}),
    }[tool]
    call = {"so_no": so_no, **call, **over}
    declared = {
        "cancel_order": ["so_no", "reason_code"],
        "request_order_change": ["so_no", "changes", "ship_to"],
        "create_rma": ["so_no", "lines", "reason_code"],
    }[tool]
    return so_no, call, {name: call.get(name) for name in declared}


def bump(env: WriteEnv, so_no: str) -> str:
    """Another change of the order: same state, next version (what a concurrent write does)."""
    orders: dict[str, Any] = getattr(env.erp, "_orders")  # noqa: B009
    env.erp.set_order_state(so_no, orders[so_no].state)
    return env.order_version(so_no)


async def used(env: WriteEnv, jti: str) -> bool:
    return bool(await maybe_await(env.store.is_jti_used(jti)))


def assert_scope_mismatch(error: dict[str, Any]) -> None:
    assert error["type"] == "Unauthorized"
    assert "scope mismatch" in error["message"]


@pytest.mark.parametrize("tool", list(WRITE_CALL))
async def test_token_for_an_older_version_is_a_scope_mismatch_and_not_burned(
    env: WriteEnv, tool: str
) -> None:
    so_no, call, hashed = plan(tool)
    key, jti = f"K-{tool}-ver", f"jti-{tool}-ver-0000"
    old = env.token(tool, key, so_no=so_no, amount=None, args=hashed, jti=jti)
    old_version = env.order_version(so_no)
    new_version = bump(env, so_no)
    assert new_version != old_version
    args = {**call, "expected_version": new_version, "idempotency_key": key}

    error = await env.err(tool, {**args, "approval_token": old})

    assert_scope_mismatch(error)
    assert not await used(env, jti)
    assert await env.idem(key) is None
    assert WRITE_CALL[tool] not in env.erp.calls
    # a fresh token for the new version works with the very same key
    fresh = env.token(tool, key, so_no=so_no, amount=None, args=hashed, jti=f"{jti}-new")
    await env.ok(tool, {**args, "approval_token": fresh})
    assert env.erp.calls.count(WRITE_CALL[tool]) == 1
    assert await used(env, f"{jti}-new")
    assert not await used(env, jti)


MONEY_ERP_CALL = {"issue_credit_note": "create_credit_note", "issue_refund": "create_refund"}


@pytest.mark.parametrize("tool", list(MONEY_ERP_CALL))
async def test_money_token_for_an_older_version_is_a_scope_mismatch_and_not_burned(
    env: WriteEnv, tool: str
) -> None:
    """F1: the same stale-`ver` rule for the money tools (claim-backed amount)."""
    amount = eur("96.00")
    key, jti = f"K-{tool}-ver", f"jti-{tool}-ver-0000"
    claim_id = await env.claim_for(SO, amount)
    old = env.token(tool, key, amount=amount, claim_id=claim_id, jti=jti)
    old_version = env.order_version(SO)
    new_version = bump(env, SO)
    assert new_version != old_version

    async def call(token: str) -> dict[str, Any]:
        args = await env.credit_args(
            key, amount, version=new_version, token=token, claim_id=claim_id
        )
        if tool == "issue_refund":
            args["method"] = "original_method"
        return args

    error = await env.err(tool, await call(old))

    assert_scope_mismatch(error)
    assert not await used(env, jti)
    assert await env.idem(key) is None
    assert MONEY_ERP_CALL[tool] not in env.erp.calls
    fresh = env.token(tool, key, amount=amount, claim_id=claim_id, jti=f"{jti}-new")
    await env.ok(tool, await call(fresh))
    assert env.erp.calls.count(MONEY_ERP_CALL[tool]) == 1
    assert await used(env, f"{jti}-new")
    assert not await used(env, jti)


@pytest.mark.parametrize("tool", list(WRITE_CALL))
async def test_a_token_for_the_current_version_is_accepted(env: WriteEnv, tool: str) -> None:
    so_no, call, hashed = plan(tool)
    bump(env, so_no)  # the approver saw the post-change version
    key = f"K-{tool}-cur"
    token = env.token(tool, key, so_no=so_no, amount=None, args=hashed)
    args = {**call, "expected_version": env.order_version(so_no), "idempotency_key": key}
    await env.ok(tool, {**args, "approval_token": token})
    assert WRITE_CALL[tool] in env.erp.calls


# --- the approved arguments (ph) ----
async def test_order_change_token_does_not_cover_other_quantities(env: WriteEnv) -> None:
    so_no, approved, hashed = plan("request_order_change")  # P-100 20 -> 25
    key, jti = "K-qty-ph", "jti-qty-ph-0000"
    token = env.token("request_order_change", key, so_no=so_no, amount=None, args=hashed, jti=jti)
    call = {
        **approved,
        "changes": [{"sku": TABLE_SKU, "new_qty": 30}],
        "expected_version": env.order_version(so_no),
        "idempotency_key": key,
        "approval_token": token,
    }
    assert_scope_mismatch(await env.err("request_order_change", call))
    assert not await used(env, jti)
    assert "change_order_lines" not in env.erp.calls
    lines = (await env.ok("get_order", {"ref": so_no}))["lines"]
    assert next(ln for ln in lines if ln["sku"] == TABLE_SKU)["qty"] == 20


@pytest.mark.parametrize(
    ("tool", "approved_over", "used_over"),
    [
        ("cancel_order", {"reason_code": "changed"}, {"reason_code": "duplicate"}),
        (
            "create_rma",
            {"lines": [{"sku": MUG_SKU, "qty": 2}]},
            {"lines": [{"sku": MUG_SKU, "qty": 20}]},
        ),
        ("create_rma", {"reason_code": "damaged"}, {"reason_code": "unwanted"}),
    ],
    ids=["cancel-reason", "rma-qty", "rma-reason"],
)
async def test_token_is_bound_to_the_arguments_of_other_tools_too(
    env: WriteEnv, tool: str, approved_over: dict[str, Any], used_over: dict[str, Any]
) -> None:
    so_no, _, hashed = plan(tool, **approved_over)
    key, jti = f"K-{tool}-ph", f"jti-{tool}-ph-0000"
    token = env.token(tool, key, so_no=so_no, amount=None, args=hashed, jti=jti)
    _, used_call, _ = plan(tool, **used_over)
    call = {
        **used_call,
        "expected_version": env.order_version(so_no),
        "idempotency_key": key,
        "approval_token": token,
    }
    assert_scope_mismatch(await env.err(tool, call))
    assert not await used(env, jti)
    assert WRITE_CALL[tool] not in env.erp.calls


async def test_credit_note_token_does_not_cover_another_reason_or_claim(env: WriteEnv) -> None:
    key, jti = "K-cn-ph", "jti-cn-ph-0000"
    claim_id = await env.claim_for(SO, eur("1150.00"))
    other_claim = await env.claim_for(SO, eur("1150.00"))
    token = env.token("issue_credit_note", key, amount=eur("1150.00"), jti=jti, claim_id=claim_id)
    other_reason = await env.credit_args(
        key, eur("1150.00"), token=token, claim_id=claim_id, reason_code="other_reason"
    )
    assert_scope_mismatch(await env.err("issue_credit_note", other_reason))
    assert not await used(env, jti)  # a scope mismatch does not spend the token
    another_claim = await env.credit_args(key, eur("1150.00"), token=token, claim_id=other_claim)
    assert_scope_mismatch(await env.err("issue_credit_note", another_claim))
    assert not await used(env, jti)
    assert await env.credit_notes() == []


def phone_args(phone: str, key: str) -> dict[str, Any]:
    return {"contact_id": CONTACT, "fields": {"phone": phone}, "idempotency_key": key}


def phone_hash(phone: str) -> dict[str, Any]:
    return {
        "contact_id": CONTACT,
        "fields": {"name": None, "phone": phone, "role": None},
    }


def contact_token(env: WriteEnv, key: str, phone: str, jti: str | None = None) -> str:
    return env.token(
        "update_contact",
        key,
        entity_type="res.partner",
        entity_id=CONTACT,
        amount=None,
        args=phone_hash(phone),
        jti=jti,
    )


async def phone_of_contact(env: WriteEnv) -> str | None:
    contact = await env.erp.find_contact_by_email("anna.larsen@nordhavn.example")
    return None if contact is None else contact.phone


async def test_contact_token_is_bound_to_the_approved_fields(env: WriteEnv) -> None:
    before = await phone_of_contact(env)
    key, jti = "K-uc-ph", "jti-uc-ph-0000"
    token = contact_token(env, key, "+45 5555 0102", jti)
    call = {**phone_args("+45 5555 0999", key), "approval_token": token}
    assert_scope_mismatch(await env.err("update_contact", call))
    assert not await used(env, jti)
    assert await phone_of_contact(env) == before
    assert "update_contact" not in env.erp.calls
    ok = {**phone_args("+45 5555 0102", key), "approval_token": token}
    await env.ok("update_contact", ok)
    assert await phone_of_contact(env) == "+45 5555 0102"


async def test_contact_token_goes_stale_when_the_contact_changes(env: WriteEnv) -> None:
    key, jti = "K-uc-old", "jti-uc-old-0000"
    old = contact_token(env, key, "+45 5555 0102", jti)  # approved against today's contact
    other = contact_token(env, "K-uc-other", "+45 5555 0199")
    await env.ok(
        "update_contact", {**phone_args("+45 5555 0199", "K-uc-other"), "approval_token": other}
    )
    assert env.erp.calls.count("update_contact") == 1

    call = {**phone_args("+45 5555 0102", key), "approval_token": old}
    assert_scope_mismatch(await env.err("update_contact", call))
    assert not await used(env, jti)
    assert env.erp.calls.count("update_contact") == 1
    assert await phone_of_contact(env) == "+45 5555 0199"
    # re-approved against the new state: accepted
    fresh = contact_token(env, key, "+45 5555 0102")
    await env.ok("update_contact", {**phone_args("+45 5555 0102", key), "approval_token": fresh})
    assert await phone_of_contact(env) == "+45 5555 0102"


# --- contact_version (pure) ----
def _contact(**over: Any) -> Any:
    from erp_gateway.models import Contact

    base: dict[str, Any] = {
        "contact_id": "C-1",
        "buyer_id": "B-1",
        "name": "Anna Larsen",
        "email": "anna@example.com",
        "phone": "+45 1",
        "role": "buyer",
        "verified": True,
    }
    base.update(over)
    return Contact(**base)


def _version(contact: Any) -> str:
    import importlib

    return str(importlib.import_module("commerce_mcp.writes").contact_version(contact))


def test_contact_version_shape_and_determinism() -> None:
    v = _version(_contact())
    assert v.startswith("c:")
    assert len(v) == 2 + 16
    assert all(c in "0123456789abcdef" for c in v[2:])
    assert _version(_contact()) == v


@pytest.mark.parametrize(
    "change",
    [
        {"name": "Anna L."},
        {"email": "other@example.com"},
        {"phone": "+45 2"},
        {"phone": None},
        {"role": "owner"},
        {"role": None},
        {"verified": False},
    ],
    ids=repr,
)
def test_contact_version_changes_with_every_covered_field(change: dict[str, Any]) -> None:
    assert _version(_contact(**change)) != _version(_contact())


@given(
    name=st.text(min_size=1, max_size=20),
    phone=st.one_of(st.none(), st.text(min_size=3, max_size=20)),
    role=st.one_of(st.none(), st.text(min_size=1, max_size=20)),
    verified=st.booleans(),
)
def test_contact_version_is_a_function_of_the_covered_fields(
    name: str, phone: str | None, role: str | None, verified: bool
) -> None:
    a = _contact(name=name, phone=phone, role=role, verified=verified)
    b = _contact(name=name, phone=phone, role=role, verified=verified, contact_id="C-2")
    assert _version(a) == _version(b)  # identity fields outside {name,email,phone,role,verified}
    assert _version(a) != _version(_contact(name=name + "x", phone=phone, role=role))
