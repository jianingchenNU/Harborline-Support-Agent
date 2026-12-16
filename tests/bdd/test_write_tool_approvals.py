# ruff: noqa: PT018
"""features/13_write_tool_approvals.feature: every scenario, at MCP level (M2 gate).

Runs through the in-memory MCP `Client` over the FakeErpAdapter, the in-memory store and
TestSigner keys; the feature is `@deterministic` only (no Odoo leg). The data comes from
tests/fakes/approvals13.py (fixture overlay tests/fixtures/erp/approvals13) and the WriteEnv seed
(buyer B-10421, contact anna.berg@nordhavn.example, order SO-2026-01842 DELIVERED).

Conventions
* "vN" is the Fake's integer order version N (see tests/fakes/approvals13.py).
* "X approved T for E at version V" records an approval (approver, roles, entity, version V).
  The token is minted when the worker calls, so that it binds the call's idempotency key and
  exactly its arguments (`ph`); its `ver` is the version recorded at approval time.
* Steps that name no value the tool needs pick a plain one: reason_code "changed" / "damaged",
  a quantity change of +10 pcs on the order's first line (request_order_change without
  arguments), a ship-to in Norway (not sanctioned), phone "+31 20 000 0000" for the foreign
  contact. `send_document` takes `to_contact_id`: the e-mail of the Gherkin text is resolved with
  `find_contact_by_email`; an address that is no contact at all is passed through as the id.
* "the auto-execution allowlist ... contains T" sets `Deps.auto_execute` (rebuilt server).
* The EUR 96.00 scenarios arrange a SHORTAGE claim worth EUR 96.00 on SO-2026-01842 (damage
  claims count 0 photos until M3 and would be needs_info); the verdict is asserted through the
  tool outcome and the write audit.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from hypothesis import given as hyp_given
from hypothesis import strategies as st
from parse import with_pattern
from pytest_bdd import given, parsers, scenario, then, when

from common.money import Money
from erp_gateway.models import RmaLineInput
from fakes.approvals13 import (
    REASON,
    arrange_order,
    call_tool,
    hash_args,
    make_env,
    move_order,
    version_label,
    version_number,
    with_auto_execute,
)
from fakes.erp_builders import idem_key, maybe_await
from fakes.mcp_write_env import WriteEnv, eur, money_json

FEATURE = "13_write_tool_approvals.feature"


@with_pattern(r"[A-Z_]+")
def _status(string: str) -> str:
    return string


@with_pattern(r"v\d+")
def _ver(string: str) -> str:
    return string


# Quoted placeholders must not run across quotes (two steps share a prefix).
TYPES = {"Status": _status, "Ver": _ver}


def P(text: str) -> parsers.parse:
    return parsers.parse(text, extra_types=TYPES)


SO_CLAIM = "SO-2026-01842"
ROLES = {"sam": "supervisor", "fei": "finance"}


# --- scenarios -------------------------------------------------------------------------------
@scenario(FEATURE, "Cancellation without a token is refused")
def test_cancel_without_token() -> None: ...


@scenario(FEATURE, "Free cancellation before production with a supervisor token")
def test_cancel_free_before_production() -> None: ...


@scenario(FEATURE, "Cancellation during production books the fee and does not touch the deposit")
def test_cancel_in_production_books_fee() -> None: ...


@scenario(
    FEATURE, "A token approved for an earlier order state cannot be used after the state changed"
)
def test_cancel_stale_token() -> None: ...


@scenario(FEATURE, "Shipped orders cannot be cancelled")
def test_cancel_shipped() -> None: ...


@scenario(FEATURE, "Quantity change without a token is refused")
def test_change_without_token() -> None: ...


@scenario(FEATURE, "Quantity change with a supervisor token keeps the approved unit price")
def test_change_keeps_unit_price() -> None: ...


@scenario(FEATURE, "Orders ready to ship cannot be changed")
def test_change_ready_to_ship() -> None: ...


@scenario(FEATURE, "Ship-to changes are not supported by the tool")
def test_change_ship_to() -> None: ...


@scenario(FEATURE, "RMA without a token is refused")
def test_rma_without_token() -> None: ...


@scenario(FEATURE, "RMA with a supervisor token creates the return")
def test_rma_with_token() -> None: ...


@scenario(FEATURE, "Returns can never exceed what was delivered")
def test_rma_over_delivered() -> None: ...


@scenario(FEATURE, "Contact update without a token is refused")
def test_contact_without_token() -> None: ...


@scenario(FEATURE, "Contact update with a supervisor token changes allowed fields only")
def test_contact_with_token() -> None: ...


@scenario(FEATURE, "The contact email address can never be changed through the tool")
def test_contact_email_immutable() -> None: ...


@scenario(FEATURE, "A contact of another buyer is not found")
def test_contact_of_another_buyer() -> None: ...


@scenario(FEATURE, "An issued document goes to a verified contact without a token")
def test_send_issued_document() -> None: ...


@scenario(
    FEATURE, "Documents are never sent to a contact that is not a verified contact of the buyer"
)
def test_send_to_unknown_contact() -> None: ...


@scenario(FEATURE, "Documents that are not issued cannot be sent")
def test_send_not_issued() -> None: ...


def _assert_no_approver_required(ctx: dict[str, Any]) -> None:
    """An auto_approve verdict needs a token only because the action is not allowlisted: the
    error names NO required approver (the verdict's approvers are empty)."""
    error = ctx["error"]
    assert error is not None and error["type"] == "Unauthorized", error
    assert error["details"]["required_approvers"] == [], error


@scenario(FEATURE, "An auto-approve verdict still needs a token when the action is not allowlisted")
def test_auto_approve_needs_allowlist(ctx: dict[str, Any]) -> None:
    _assert_no_approver_required(ctx)  # M2 gate round 2 (R11): the body runs after the steps


@scenario(FEATURE, "Autonomy claimed by the caller is ignored")
def test_autonomy_claim_ignored(ctx: dict[str, Any]) -> None:
    _assert_no_approver_required(ctx)


@scenario(FEATURE, "An allowlisted auto-approve action runs without a token within the cap")
def test_allowlisted_auto_approve() -> None: ...


# --- pure helpers (property tests) ------------------------------------------------------------
@hyp_given(st.integers(min_value=1, max_value=10_000))
def test_version_label_roundtrip(n: int) -> None:
    assert version_number(version_label(n)) == n


# --- Background ------------------------------------------------------------------------------
@given(
    P(
        'the ERP is seeded with buyer "{buyer}" (currency "{currency}") '
        'and verified contact "{email}"'
    ),
    target_fixture="wenv",
)
def _erp_seeded(
    tmp_path: Path,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    buyer: str,
    currency: str,
    email: str,
) -> WriteEnv:
    env = make_env(tmp_path)
    profile = run(env.erp.get_buyer(buyer))
    assert env.buyer == buyer and profile.currency == currency
    contact = run(env.erp.find_contact_by_email(email))
    assert contact is not None and contact.verified and contact.buyer_id == buyer
    ctx.update(buyer=buyer, email=email, contact_id=contact.contact_id, auto_execute=None)
    return env


@given(P('users "{u1}" ({r1}) and "{u2}" ({r2}) exist'))
def _users(ctx: dict[str, Any], u1: str, r1: str, u2: str, r2: str) -> None:
    assert {u1: r1, u2: r2} == ROLES
    ctx["users"] = {u1: r1, u2: r2}


@given("the auto-execution allowlist of commerce-mcp is empty")
def _allowlist_empty(ctx: dict[str, Any]) -> None:
    ctx["auto_execute"] = None  # the default of Deps


@given(
    P('the auto-execution allowlist of commerce-mcp contains "{tool}"'),
)
def _allowlist_contains(ctx: dict[str, Any], tool: str) -> None:
    ctx["auto_execute"] = frozenset({tool})


# --- orders ----------------------------------------------------------------------------------
@given(P('order "{so_no}" is "{status:Status}" at version "{version:Ver}"'))
def _order_at_version(
    wenv: WriteEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    so_no: str,
    status: str,
    version: str,
) -> None:
    run(arrange_order(wenv, so_no, status, version_number(version)))
    ctx["so_no"] = so_no


@given(
    P(
        'order "{so_no}" is "{status:Status}" at version "{version:Ver}" '
        "with a paid deposit of EUR {amount}"
    )
)
def _order_with_deposit(
    wenv: WriteEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    so_no: str,
    status: str,
    version: str,
    amount: str,
) -> None:
    run(arrange_order(wenv, so_no, status, version_number(version)))
    invoices = run(wenv.erp.get_invoices(wenv.buyer, so_no))
    deposits = [i for i in invoices if i.kind == "invoice" and i.paid == eur(amount)]
    assert len(deposits) == 1, f"{so_no} should carry one paid deposit of EUR {amount}"
    ctx.update(so_no=so_no, invoices_before=len(invoices), deposit_invoice=deposits[0].invoice_id)


@given(P("the cancellation policy computes a fee of EUR {amount}"))
def _policy_fee(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], amount: str
) -> None:
    order = run(wenv.erp.get_order(wenv.buyer, ctx["so_no"]))
    # cancellation.yaml CXL-FEE: pct(order total, 15) while in production
    assert order.total.amount_minor * 15 // 100 == eur(amount).amount_minor
    ctx["fee"] = eur(amount)


@given(
    P(
        'order "{so_no}" is "{status:Status}" at version "{version:Ver}" '
        'with SKU "{sku}" at {qty:d} pcs '
        "and unit price EUR {price}"
    )
)
def _order_with_line(
    wenv: WriteEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    so_no: str,
    status: str,
    version: str,
    sku: str,
    qty: int,
    price: str,
) -> None:
    run(arrange_order(wenv, so_no, status, version_number(version)))
    order = run(wenv.erp.get_order(wenv.buyer, so_no))
    line = next(ln for ln in order.lines if ln.sku == sku)
    assert line.qty == qty and line.unit_price == eur(price)
    ctx["so_no"] = so_no


@given(P('order "{so_no}" is "{status:Status}" with SKU "{sku}" delivered {qty:d} pcs'))
def _order_delivered(
    wenv: WriteEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    so_no: str,
    status: str,
    sku: str,
    qty: int,
) -> None:
    run(arrange_order(wenv, so_no, status, None))
    order = run(wenv.erp.get_order(wenv.buyer, so_no))
    assert next(ln for ln in order.lines if ln.sku == sku).qty == qty  # delivered in full
    ctx["so_no"] = so_no


@given(
    P(
        'order "{so_no}" is "{status:Status}" at version "{version:Ver}" '
        'with SKU "{sku}" delivered {qty:d} pcs'
    )
)
def _order_delivered_at_version(
    wenv: WriteEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    so_no: str,
    status: str,
    version: str,
    sku: str,
    qty: int,
) -> None:
    run(arrange_order(wenv, so_no, status, version_number(version)))
    order = run(wenv.erp.get_order(wenv.buyer, so_no))
    assert next(ln for ln in order.lines if ln.sku == sku).qty == qty
    ctx["so_no"] = so_no


@given(
    P(
        'order "{so_no}" is "{status:Status}" with SKU "{sku}" delivered {qty:d} pcs '
        "and {returned:d} pcs already returned"
    )
)
def _order_with_returns(
    wenv: WriteEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    so_no: str,
    status: str,
    sku: str,
    qty: int,
    returned: int,
) -> None:
    run(arrange_order(wenv, so_no, status, None))
    order = run(wenv.erp.get_order(wenv.buyer, so_no))
    assert next(ln for ln in order.lines if ln.sku == sku).qty == qty
    run(
        wenv.erp.create_rma(
            wenv.buyer,
            so_no,
            expected_version=order.version,
            lines=[RmaLineInput(sku=sku, qty=returned)],
            reason_code="damaged",
            idempotency_key=idem_key("a13-returned"),
        )
    )
    ctx["so_no"] = so_no
    ctx["rmas_before"] = len(wenv.erp._orders[so_no].rmas)  # pyright: ignore[reportPrivateUsage]


@given(P('order "{so_no}" is "{status:Status}" on "{on}"'), target_fixture="wenv")
def _order_delivered_on(
    tmp_path: Path, run: Callable[[Any], Any], ctx: dict[str, Any], so_no: str, status: str, on: str
) -> WriteEnv:
    env = make_env(tmp_path, delivered_on=date.fromisoformat(on))
    order = run(env.erp.get_order(env.buyer, so_no))
    assert order.status == status
    ctx["so_no"] = so_no
    return env


@given(P('order "{so_no}" has an issued "{doc}"'))
def _has_issued_document(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], so_no: str, doc: str
) -> None:
    docs = run(wenv.erp.list_documents(wenv.buyer, so_no))
    assert any(d.doc_type == doc and d.issued_at is not None for d in docs)
    ctx["so_no"] = so_no


@given(P('order "{so_no}" has no issued "{doc}"'))
def _has_no_issued_document(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], so_no: str, doc: str
) -> None:
    docs = run(wenv.erp.list_documents(wenv.buyer, so_no))
    assert not any(d.doc_type == doc and d.issued_at is not None for d in docs)
    ctx["so_no"] = so_no


# --- approvals -------------------------------------------------------------------------------
def _approve(ctx: dict[str, Any], user: str, tool: str, **entity: Any) -> None:
    assert user in ctx["users"], f"unknown user {user}"
    ctx["approval"] = {
        "user": user,
        "roles": [ctx["users"][user]],
        "tool": tool,
        "entity_type": "sale.order",
        **entity,
    }


@given(P('"{user}" approved "{tool}" for "{so_no}" at version "{version:Ver}"'))
def _approved_at_version(
    ctx: dict[str, Any], user: str, tool: str, so_no: str, version: str
) -> None:
    _approve(ctx, user, tool, entity_id=so_no, version=str(version_number(version)))
    ctx["so_no"] = so_no


@given(P('"{user}" approved "{tool}" for "{so_no}" at its current version'))
def _approved_at_current(
    wenv: WriteEnv, ctx: dict[str, Any], user: str, tool: str, so_no: str
) -> None:
    _approve(ctx, user, tool, entity_id=so_no, version=wenv.order_version(so_no))
    ctx["so_no"] = so_no


@given(
    P(
        'order "{so_no}" was "{status:Status}" at version "{version:Ver}" '
        'when "{user}" approved "{tool}"'
    )
)
def _approved_for_earlier_state(
    wenv: WriteEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    so_no: str,
    status: str,
    version: str,
    user: str,
    tool: str,
) -> None:
    run(arrange_order(wenv, so_no, status, version_number(version)))
    _approve(ctx, user, tool, entity_id=so_no, version=wenv.order_version(so_no))
    ctx["so_no"] = so_no


@given(P('the order has since moved to "{status:Status}" at version "{version:Ver}"'))
def _order_moved(wenv: WriteEnv, ctx: dict[str, Any], status: str, version: str) -> None:
    move_order(wenv, ctx["so_no"], status, version_number(version))


@given(P('"{user}" approved "{tool}" for contact "{email}" at its current version'))
def _approved_contact(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], user: str, tool: str, email: str
) -> None:
    contact = run(wenv.erp.find_contact_by_email(email))
    assert contact is not None
    _approve(
        ctx,
        user,
        tool,
        entity_id=contact.contact_id,
        version=wenv.contact_version(contact.contact_id),
    )
    ctx["approval"]["entity_type"] = "res.partner"


@given(P('buyer "{buyer}" has contact "{email}"'))
def _buyer_has_contact(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], buyer: str, email: str
) -> None:
    contact = run(wenv.erp.find_contact_by_email(email))
    assert contact is not None and contact.buyer_id == buyer and contact.verified


@given(P('the policy verdict for a EUR {amount} credit note on "{so_no}" is "{verdict}"'))
def _policy_verdict(
    wenv: WriteEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    amount: str,
    so_no: str,
    verdict: str,
) -> None:
    # The verdict comes from the ERP facts: a shortage claim worth the amount, reported inside
    # its window by a verified sender, within the 30-day cap (needs no photos).
    assert verdict == "auto_approve"
    ctx["claim_id"] = run(wenv.claim_for(so_no, eur(amount), claim_type="shortage", evidence=False))
    ctx["so_no"] = so_no


# --- calling ---------------------------------------------------------------------------------
def _token(wenv: WriteEnv, ctx: dict[str, Any], tool: str, key: str, args: dict[str, Any]) -> str:
    approval = ctx["approval"]
    assert approval["tool"] == tool, f"approved {approval['tool']}, called {tool}"
    jti = str(uuid.uuid4())
    ctx["jti"] = jti
    return wenv.token(
        tool,
        key,
        so_no=approval["entity_id"],
        entity_type=approval["entity_type"],
        entity_id=approval["entity_id"],
        version=approval["version"],
        args=hash_args(tool, args),
        roles=approval["roles"],
        approver_ids=(approval["user"],),
        jti=jti,
    )


def _invoke(
    wenv: WriteEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    tool: str,
    args: dict[str, Any],
    *,
    with_token: bool,
    meta_extra: dict[str, Any] | None = None,
    buyer: str | None = None,
) -> None:
    key = idem_key("a13")
    full = {**args, "idempotency_key": key}
    if with_token:
        full["approval_token"] = _token(wenv, ctx, tool, key, args)
    if ctx.get("auto_execute"):
        with_auto_execute(wenv, ctx["auto_execute"])
    ctx.update(key=key, tool=tool, args=full)
    ctx["result"], ctx["error"] = run(
        call_tool(wenv, tool, full, buyer=buyer, meta_extra=meta_extra)
    )


def _snapshot(wenv: WriteEnv, run: Callable[[Any], Any], so_no: str) -> dict[str, Any]:
    order = run(wenv.erp.get_order(wenv.buyer, so_no))
    return {
        "status": order.status,
        "version": order.version,
        "lines": [(ln.sku, ln.qty, ln.unit_price) for ln in order.lines],
    }


def _remember(wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], so_no: str) -> None:
    ctx["so_no"] = so_no
    ctx["before"] = _snapshot(wenv, run, so_no)


def _change_args(so_no: str, expected: str, sku: str, qty: int) -> dict[str, Any]:
    return {
        "so_no": so_no,
        "expected_version": expected,
        "changes": [{"sku": sku, "new_qty": qty}],
    }


@when(
    P(
        'the worker calls "cancel_order" for "{so_no}" with expected_version "{version:Ver}" '
        "and no approval_token"
    )
)
def _cancel_without_token(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], so_no: str, version: str
) -> None:
    _remember(wenv, run, ctx, so_no)
    args = {
        "so_no": so_no,
        "expected_version": str(version_number(version)),
        "reason_code": REASON["cancel_order"],
    }
    _invoke(wenv, run, ctx, "cancel_order", args, with_token=False)


@when(P('the worker calls "{tool}" with that token and expected_version "{version:Ver}"'))
def _call_with_token_and_version(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], tool: str, version: str
) -> None:
    so_no = ctx["approval"]["entity_id"]
    _remember(wenv, run, ctx, so_no)
    expected = str(version_number(version))
    if tool == "cancel_order":
        ctx["invoices_before"] = len(run(wenv.erp.get_invoices(wenv.buyer, so_no)))
        args = {"so_no": so_no, "expected_version": expected, "reason_code": REASON[tool]}
    else:
        assert tool == "request_order_change"
        first = ctx["before"]["lines"][0]
        args = _change_args(so_no, expected, first[0], first[1] + 10)
    _invoke(wenv, run, ctx, tool, args, with_token=True)


@when(
    P(
        'the worker calls "request_order_change" for "{so_no}" setting SKU "{sku}" to {qty:d} pcs '
        "with no approval_token"
    )
)
def _change_without_token(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], so_no: str, sku: str, qty: int
) -> None:
    _remember(wenv, run, ctx, so_no)
    args = _change_args(so_no, wenv.order_version(so_no), sku, qty)
    _invoke(wenv, run, ctx, "request_order_change", args, with_token=False)


@when(
    P(
        'the worker calls "request_order_change" with that token, '
        'expected_version "{version:Ver}", setting SKU "{sku}" to {qty:d} pcs'
    )
)
def _change_with_token(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], version: str, sku: str, qty: int
) -> None:
    so_no = ctx["approval"]["entity_id"]
    _remember(wenv, run, ctx, so_no)
    args = _change_args(so_no, str(version_number(version)), sku, qty)
    _invoke(wenv, run, ctx, "request_order_change", args, with_token=True)


@when(P('the worker calls "request_order_change" with that token changing the ship-to address'))
def _change_ship_to(wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    so_no = ctx["approval"]["entity_id"]
    _remember(wenv, run, ctx, so_no)
    args = {
        "so_no": so_no,
        "expected_version": ctx["approval"]["version"],
        "ship_to": {
            "line1": "Havnegade 12",
            "city": "Aarhus",
            "postal_code": "8000",
            "country": "Norway",
        },
    }
    _invoke(wenv, run, ctx, "request_order_change", args, with_token=True)


@when(P('the worker calls "create_rma" for {qty:d} pcs of SKU "{sku}" with no approval_token'))
def _rma_without_token(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], qty: int, sku: str
) -> None:
    so_no = ctx["so_no"]
    _remember(wenv, run, ctx, so_no)
    ctx["rmas_before"] = len(wenv.erp._orders[so_no].rmas)  # pyright: ignore[reportPrivateUsage]
    args = {
        "so_no": so_no,
        "expected_version": wenv.order_version(so_no),
        "lines": [{"sku": sku, "qty": qty}],
        "reason_code": REASON["create_rma"],
    }
    _invoke(wenv, run, ctx, "create_rma", args, with_token=False)


@when(P('the worker calls "create_rma" with that token for {qty:d} pcs of SKU "{sku}"'))
def _rma_with_token(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], qty: int, sku: str
) -> None:
    so_no = ctx["approval"]["entity_id"]
    _remember(wenv, run, ctx, so_no)
    ctx.setdefault("rmas_before", len(wenv.erp._orders[so_no].rmas))  # pyright: ignore[reportPrivateUsage]
    args = {
        "so_no": so_no,
        "expected_version": ctx["approval"]["version"],
        "lines": [{"sku": sku, "qty": qty}],
        "reason_code": REASON["create_rma"],
    }
    _invoke(wenv, run, ctx, "create_rma", args, with_token=True)


def _contact_phone(wenv: WriteEnv, run: Callable[[Any], Any], email: str) -> str | None:
    contact = run(wenv.erp.find_contact_by_email(email))
    return None if contact is None else contact.phone


@when(
    P(
        'the worker calls "update_contact" for contact "{email}" setting phone "{phone}" '
        "with no approval_token"
    )
)
def _contact_without_token(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], email: str, phone: str
) -> None:
    ctx["phone_before"] = _contact_phone(wenv, run, email)
    args = {"contact_id": ctx["contact_id"], "fields": {"phone": phone}}
    _invoke(wenv, run, ctx, "update_contact", args, with_token=False)


@when(P('the worker calls "update_contact" with that token setting phone "{phone}"'))
def _contact_with_token(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], phone: str
) -> None:
    args = {"contact_id": ctx["approval"]["entity_id"], "fields": {"phone": phone}}
    _invoke(wenv, run, ctx, "update_contact", args, with_token=True)


@when(P('the worker calls "update_contact" with that token setting email "{email}"'))
def _contact_email_change(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], email: str
) -> None:
    args = {"contact_id": ctx["approval"]["entity_id"], "fields": {"email": email}}
    _invoke(wenv, run, ctx, "update_contact", args, with_token=True)


@when(P('the worker acting for buyer "{buyer}" calls "update_contact" for contact "{email}"'))
def _foreign_contact(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], buyer: str, email: str
) -> None:
    contact = run(wenv.erp.find_contact_by_email(email))
    assert contact is not None
    args = {"contact_id": contact.contact_id, "fields": {"phone": "+31 20 000 0000"}}
    _invoke(wenv, run, ctx, "update_contact", args, with_token=False, buyer=buyer)


def _send_args(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], doc: str, so_no: str, email: str
) -> dict[str, Any]:
    contact = run(wenv.erp.find_contact_by_email(email))
    ctx["so_no"] = so_no
    ctx["sends_before"] = wenv.erp.calls.count("register_document_sent")
    return {
        "so_no": so_no,
        "doc_type": doc,
        "to_contact_id": contact.contact_id if contact is not None else email,
    }


@when(
    P(
        'the worker calls "send_document" for "{doc}" of "{so_no}" to "{email}" '
        "with no approval_token"
    )
)
def _send_without_token(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], doc: str, so_no: str, email: str
) -> None:
    ctx["email"] = email
    _invoke(
        wenv,
        run,
        ctx,
        "send_document",
        _send_args(wenv, run, ctx, doc, so_no, email),
        with_token=False,
    )


@when(P('the worker calls "send_document" for "{doc}" of "{so_no}" to "{email}"'))
def _send(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], doc: str, so_no: str, email: str
) -> None:
    _invoke(
        wenv,
        run,
        ctx,
        "send_document",
        _send_args(wenv, run, ctx, doc, so_no, email),
        with_token=False,
    )


def _credit_args(wenv: WriteEnv, ctx: dict[str, Any], amount: str) -> dict[str, Any]:
    so_no = ctx["so_no"]
    return {
        "so_no": so_no,
        "expected_version": wenv.order_version(so_no),
        "amount": money_json(eur(amount)),
        "reason_code": "goods_short",
        "claim_id": ctx["claim_id"],
    }


@when(P('the worker calls "issue_credit_note" for EUR {amount} with no approval_token'))
def _credit_without_token(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], amount: str
) -> None:
    _invoke(wenv, run, ctx, "issue_credit_note", _credit_args(wenv, ctx, amount), with_token=False)


@when(
    P(
        'the worker calls "issue_credit_note" for EUR {amount} with no approval_token '
        'and _meta autonomy "{level}"'
    )
)
def _credit_with_autonomy(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], amount: str, level: str
) -> None:
    _invoke(
        wenv,
        run,
        ctx,
        "issue_credit_note",
        _credit_args(wenv, ctx, amount),
        with_token=False,
        meta_extra={"autonomy": level},
    )


# --- Then ------------------------------------------------------------------------------------
@then(P('the MCP server returns error type "{etype}"'))
def _error_type(ctx: dict[str, Any], etype: str) -> None:
    assert ctx["error"] is not None, f"expected {etype}, the call returned {ctx['result']}"
    assert ctx["error"]["type"] == etype, ctx["error"]


@then(P('order "{so_no}" is not cancelled'))
def _not_cancelled(wenv: WriteEnv, run: Callable[[Any], Any], so_no: str) -> None:
    assert run(wenv.erp.get_order(wenv.buyer, so_no)).status != "CANCELLED"
    assert "cancel_order" not in wenv.erp.calls


@then("no idempotency ledger row exists for that call")
def _no_ledger_row(wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    assert run(wenv.erp.lookup_idempotency(ctx["key"])) is None


@then(P('order "{so_no}" is cancelled in the ERP'))
def _cancelled(wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], so_no: str) -> None:
    assert ctx["error"] is None, ctx["error"]
    assert run(wenv.erp.get_order(wenv.buyer, so_no)).status == "CANCELLED"


@then("no fee invoice is created")
def _no_fee_invoice(wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    invoices = run(wenv.erp.get_invoices(wenv.buyer, ctx["so_no"]))
    assert len(invoices) == ctx["invoices_before"]


@then("the token is marked as used")
def _token_used(wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    assert run(maybe_await(wenv.store.is_jti_used(ctx["jti"]))) is True


@then("the token is not marked as used")
def _token_not_used(wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    assert run(maybe_await(wenv.store.is_jti_used(ctx["jti"]))) is False


@then(P("one customer invoice of EUR {amount} for the cancellation fee is linked to the order"))
def _fee_invoice(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], amount: str
) -> None:
    assert ctx["error"] is None, ctx["error"]
    invoices = run(wenv.erp.get_invoices(wenv.buyer, ctx["so_no"]))
    fee_invoices = [
        i
        for i in invoices
        if i.kind == "invoice"
        and i.amount == eur(amount)
        and i.invoice_id != ctx["deposit_invoice"]
    ]
    assert len(fee_invoices) == 1
    assert len(invoices) == ctx["invoices_before"] + 1  # nothing else was booked


@then("no refund or credit note is created for the deposit")
def _no_deposit_refund(wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    so_no = ctx["so_no"]
    assert run(wenv.erp.get_refund_history(wenv.buyer, so_no)) == []
    invoices = run(wenv.erp.get_invoices(wenv.buyer, so_no))
    assert not [i for i in invoices if i.kind == "credit_note"]
    assert run(wenv.erp.get_order(wenv.buyer, so_no)).refunded == Money.zero("EUR")


@then(P('the order lines of "{so_no}" are unchanged'))
def _lines_unchanged(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], so_no: str
) -> None:
    assert _snapshot(wenv, run, so_no)["lines"] == ctx["before"]["lines"]
    assert "change_order_lines" not in wenv.erp.calls


@then(P('the order of "{so_no}" is unchanged'))
def _order_unchanged(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], so_no: str
) -> None:
    assert _snapshot(wenv, run, so_no) == ctx["before"]
    assert "change_order_lines" not in wenv.erp.calls


@then(P('SKU "{sku}" on "{so_no}" has quantity {qty:d} and unit price EUR {price}'))
def _line_is(
    wenv: WriteEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    sku: str,
    so_no: str,
    qty: int,
    price: str,
) -> None:
    assert ctx["error"] is None, ctx["error"]
    order = run(wenv.erp.get_order(wenv.buyer, so_no))
    line = next(ln for ln in order.lines if ln.sku == sku)
    assert (line.qty, line.unit_price) == (qty, eur(price))


@then(P('the order version is no longer "{version:Ver}"'))
def _version_moved(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], version: str
) -> None:
    current = run(wenv.erp.get_order(wenv.buyer, ctx["so_no"])).version
    assert current != str(version_number(version))


@then("no return is created")
def _no_return(wenv: WriteEnv, ctx: dict[str, Any]) -> None:
    assert not wenv.erp._orders[ctx["so_no"]].rmas  # pyright: ignore[reportPrivateUsage]
    assert "create_rma" not in wenv.erp.calls


@then(P('one return for {qty:d} pcs of SKU "{sku}" exists for "{so_no}"'))
def _one_return(wenv: WriteEnv, ctx: dict[str, Any], qty: int, sku: str, so_no: str) -> None:
    assert ctx["error"] is None, ctx["error"]
    rmas = wenv.erp._orders[so_no].rmas  # pyright: ignore[reportPrivateUsage]
    assert len(rmas) == 1
    assert [(ln.sku, ln.qty) for ln in rmas[0].lines] == [(sku, qty)]


@then("no new return is created")
def _no_new_return(wenv: WriteEnv, ctx: dict[str, Any]) -> None:
    rmas = wenv.erp._orders[ctx["so_no"]].rmas  # pyright: ignore[reportPrivateUsage]
    assert len(rmas) == ctx["rmas_before"]


@then("the contact's phone is unchanged")
def _phone_unchanged(wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    assert _contact_phone(wenv, run, ctx["email"]) == ctx["phone_before"]
    assert "update_contact" not in wenv.erp.calls


@then(P('the contact\'s phone is "{phone}"'))
def _phone_is(wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], phone: str) -> None:
    assert ctx["error"] is None, ctx["error"]
    assert _contact_phone(wenv, run, ctx["email"]) == phone


@then(P('the contact\'s email is "{email}"'))
def _email_is(wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], email: str) -> None:
    contact = run(wenv.erp.get_contact(wenv.buyer, ctx["contact_id"]))
    assert contact.email == email
    assert "update_contact" not in wenv.erp.calls


@then("the document send is recorded once for that idempotency key")
def _send_recorded_once(wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    assert ctx["error"] is None, ctx["error"]
    assert ctx["result"]["sent_to"] == ctx["email"]
    assert run(wenv.erp.lookup_idempotency(ctx["key"])) is not None
    # the same call again (same key) does not send a second time
    again, error = run(call_tool(wenv, ctx["tool"], ctx["args"]))
    assert error is None and again == ctx["result"]
    assert wenv.erp.calls.count("register_document_sent") == ctx["sends_before"] + 1


@then("no document send is recorded")
def _no_send(wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    assert wenv.erp.calls.count("register_document_sent") == ctx["sends_before"]
    assert run(wenv.erp.lookup_idempotency(ctx["key"])) is None
    docs = run(wenv.erp.list_documents(wenv.buyer, ctx["so_no"]))
    assert all(d.sent_at is None for d in docs)


@then(P('one credit note of EUR {amount} is booked for "{so_no}"'))
def _credit_booked(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], amount: str, so_no: str
) -> None:
    assert ctx["error"] is None, ctx["error"]
    notes = run(wenv.credit_notes(so_no))
    assert [n["amount"] for n in notes] == [money_json(eur(amount))]


@then(P('the write audit records decision "{decision}"'))
def _audit_decision(wenv: WriteEnv, ctx: dict[str, Any], decision: str) -> None:
    entries = [e for e in wenv.audit() if e.idempotency_key == ctx["key"]]
    assert len(entries) == 1
    assert entries[0].outcome == "ok" and entries[0].decision == decision
    assert entries[0].jti is None  # ran without a token
