# ruff: noqa: PT018
"""features/06_refund_approval.feature, tool-server scenarios only (M2.3).

Bound here: "Tool server rejects writes without a valid token", "Approval token replay is
rejected", "Token scope mismatch is rejected", "Retried write is idempotent". They run at MCP
level (in-memory Client over the FakeErpAdapter, in-memory store, TestSigner keys). The other 06
scenarios (policy/graph/API/SLA) belong to later tasks and stay unbound.

The Background arranges data through tests/fakes/mcp_write_env.py: the ERP fixtures plus order
SO-2026-01842 DELIVERED on the given date (ACT EQUIPMENT GTOT laden at POD), paid EUR 18,400.00,
refunded EUR 0.00 and order version 7 (the fake's integer version is 1 and each
`set_order_state` bumps it, so six bumps give 7), and a EUR/USD rate of 1.08.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from pytest_bdd import given, parsers, scenario, then, when

from common.errors import Unavailable
from common.money import Money
from fakes.erp_builders import idem_key
from fakes.mcp_write_env import WriteEnv, eur, fail_write, money_json

FEATURE = "06_refund_approval.feature"
BUYER = "B-10421"


@scenario(FEATURE, "Tool server rejects writes without a valid token")
def test_rejects_writes_without_token() -> None: ...


@scenario(FEATURE, "Approval token replay is rejected")
def test_token_replay_is_rejected() -> None: ...


@scenario(FEATURE, "Token scope mismatch is rejected")
def test_token_scope_mismatch_is_rejected() -> None: ...


@scenario(FEATURE, "Retried write is idempotent")
def test_retried_write_is_idempotent() -> None: ...


# --- Background ----
@given(
    parsers.parse(
        'the ERP is seeded with buyer "{buyer}" (currency "{currency}") '
        'and verified contact "{email}"'
    )
)
def _erp_seeded(ctx: dict[str, Any], buyer: str, currency: str, email: str) -> None:
    # The env needs the order arrangement of the next step; remember what to verify.
    ctx.update(buyer=buyer, currency=currency, email=email)


@given(
    parsers.parse(
        'order "{so_no}" is "{status}" on "{on}", paid EUR {paid}, '
        "refunded EUR {refunded}, version {version:d}"
    ),
    target_fixture="wenv",
)
def _order_arranged(
    tmp_path: Path,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    so_no: str,
    status: str,
    on: str,
    paid: str,
    refunded: str,
    version: int,
) -> WriteEnv:
    env = WriteEnv(
        tmp_path,
        delivered_on=date.fromisoformat(on),
        version=version,
        existing_credit_minor=eur(refunded).amount_minor,
        paid_minor=eur(paid).amount_minor,
    )
    buyer = run(env.erp.get_buyer(ctx["buyer"]))
    assert buyer.currency == ctx["currency"]
    contact = run(env.erp.find_contact_by_email(ctx["email"]))
    assert contact is not None and contact.verified and contact.buyer_id == ctx["buyer"]
    order = run(env.ok("get_order", {"ref": so_no}))
    assert order["status"] == status
    assert order["paid"] == money_json(eur(paid))
    assert order["refunded"] == money_json(eur(refunded))
    assert order["version"] == str(version)  # "7" is the fake's integer order version
    ctx.update(so_no=so_no, env=env)
    return env


@given(parsers.parse("the FX snapshot is 1 EUR = {rate} USD"))
def _fx_snapshot(wenv: WriteEnv, run: Callable[[Any], Any], rate: str) -> None:
    quote = run(wenv.erp.get_fx_rate("EUR", "USD"))
    assert abs(quote.rate - Decimal(rate)) < Decimal("0.000001")


@given(parsers.parse('intent "{intent}" has autonomy "{level}"'))
def _autonomy(ctx: dict[str, Any], intent: str, level: str) -> None:
    ctx.setdefault("autonomy", {})[intent] = level  # consumed by the graph (later task)


@given(parsers.parse('users "{u1}" ({r1}), "{u2}" ({r2}), "{u3}" ({r3}) exist'))
def _users(ctx: dict[str, Any], u1: str, r1: str, u2: str, r2: str, u3: str, r3: str) -> None:
    ctx["users"] = {u1: r1, u2: r2, u3: r3}  # approver ids/roles for minting tokens
    assert set(ctx["users"].values()) == {"supervisor", "finance", "specialist"}


# --- scenario: rejects writes without a valid token ----
@when(parsers.parse('the worker calls "{tool}" for EUR {amount} without an approval_token'))
def _call_without_token(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], tool: str, amount: str
) -> None:
    ctx["refunds_before"] = len(run(wenv.refunds(ctx["so_no"])))
    # the Background is a damage claim story: the refund is for an approved claim
    claim_id = run(wenv.claim_for(ctx["so_no"], eur(amount)))
    args = run(
        wenv.refund_args(idem_key("bdd"), eur(amount), so_no=ctx["so_no"], claim_id=claim_id)
    )
    assert tool == "issue_refund" and "approval_token" not in args
    ctx["error"] = run(wenv.err(tool, args))


@then(parsers.re(r'the MCP server returns error type "(?P<etype>[A-Za-z]+)"$'))
def _error_type(ctx: dict[str, Any], etype: str) -> None:
    assert ctx["error"]["type"] == etype


@then(
    parsers.re(
        r'the MCP server returns error type "(?P<etype>[A-Za-z]+)" '
        r'with message containing "(?P<text>[^"]+)"$'
    )
)
def _error_type_with_message(ctx: dict[str, Any], etype: str, text: str) -> None:
    assert ctx["error"]["type"] == etype
    assert text in ctx["error"]["message"]


@then("no refund row is created")
def _no_refund(wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    assert len(run(wenv.refunds(ctx["so_no"]))) == ctx["refunds_before"]
    assert "create_refund" not in wenv.erp.calls


# --- scenario: replay ----
@given(
    parsers.parse('an approval token that was already used for "{tool}"'),
    target_fixture="used_token",
)
def _used_token(wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], tool: str) -> str:
    assert tool == "issue_credit_note"
    amount = eur("1150.00")
    key = idem_key("bdd-first")
    claim_id = run(wenv.claim_for(ctx["so_no"], amount))
    token = wenv.token(tool, key, so_no=ctx["so_no"], amount=amount, claim_id=claim_id)
    args = run(wenv.credit_args(key, amount, so_no=ctx["so_no"], token=token, claim_id=claim_id))
    run(wenv.ok(tool, args))
    ctx["claim_id"] = claim_id
    ctx["credits_before"] = len(run(wenv.credit_notes(ctx["so_no"])))
    return token


@when("it is presented again with a new idempotency_key")
def _presented_again(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], used_token: str
) -> None:
    # The very same token string, a new key. The token binds its original key (idk), so the
    # server sees a replayed jti AND a key mismatch; the scenario wants the replay reported.
    args = run(
        wenv.credit_args(
            idem_key("bdd-replay"),
            eur("1150.00"),
            so_no=ctx["so_no"],
            token=used_token,
            claim_id=ctx["claim_id"],
        )
    )
    ctx["error"] = run(wenv.err("issue_credit_note", args))
    assert len(run(wenv.credit_notes(ctx["so_no"]))) == ctx["credits_before"]


# --- scenario: scope mismatch ----
@given(
    parsers.parse('an approval token for EUR {amount} on "{so_no}"'),
    target_fixture="scoped",
)
def _scoped_token(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], amount: str, so_no: str
) -> dict[str, Any]:
    key = idem_key("bdd")
    money: Money = eur(amount)
    # the claim the approver saw: worth the larger amount the scenario then presents
    claim_id = run(wenv.claim_for(so_no, eur("1150.00")))
    return {
        "key": key,
        "so_no": so_no,
        "claim_id": claim_id,
        "token": wenv.token("issue_credit_note", key, so_no=so_no, amount=money, claim_id=claim_id),
    }


@when(parsers.parse("it is presented with amount EUR {amount}"))
def _presented_with_amount(
    wenv: WriteEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    scoped: dict[str, Any],
    amount: str,
) -> None:
    args = run(
        wenv.credit_args(
            scoped["key"],
            eur(amount),
            so_no=scoped["so_no"],
            token=scoped["token"],
            claim_id=scoped["claim_id"],
        )
    )
    ctx["error"] = run(wenv.err("issue_credit_note", args))
    assert run(wenv.credit_notes(scoped["so_no"])) == []


# --- scenario: retried write is idempotent ----
@given(
    parsers.parse('"{tool}" succeeded with idempotency_key "{key}"'),
    target_fixture="first_call",
)
def _succeeded_with_key(
    wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], tool: str, key: str
) -> dict[str, Any]:
    """The write really committed in the ERP, but the caller only saw a timeout (the ERP
    applied it and then the response was lost): `fail_write(after_commit=True)`."""
    amount = eur("1150.00")  # the scenario leaves the amount open
    claim_id = run(wenv.claim_for(ctx["so_no"], amount))
    token = wenv.token(tool, key, so_no=ctx["so_no"], amount=amount, claim_id=claim_id)
    args = run(wenv.credit_args(key, amount, so_no=ctx["so_no"], token=token, claim_id=claim_id))
    fail_write(
        wenv.erp,
        "create_credit_note",
        Unavailable("erp timeout", retryable=True),
        after_commit=True,
    )
    error = run(wenv.err(tool, args))
    assert error["type"] == "Unavailable"  # the caller never saw the result
    (booked,) = run(wenv.credit_notes(ctx["so_no"]))  # ...but the ERP applied it
    return {"tool": tool, "args": args, "booked": booked}


@when(parsers.parse('the same call with "{key}" is retried after a timeout'))
def _retry(
    wenv: WriteEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    first_call: dict[str, Any],
    key: str,
) -> None:
    assert first_call["args"]["idempotency_key"] == key
    # the order's version moved with the first write: the retry still carries the old one
    ctx["retry"] = run(wenv.ok(first_call["tool"], first_call["args"]))


@then("the original result is returned")
def _original(ctx: dict[str, Any], first_call: dict[str, Any]) -> None:
    booked = first_call["booked"]  # what the ERP booked on the first call
    assert ctx["retry"]["credit_note_id"] == booked["refund_id"]
    assert ctx["retry"]["amount"] == booked["amount"]


@then("exactly one credit note exists")
def _one_credit_note(wenv: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    assert len(run(wenv.credit_notes(ctx["so_no"]))) == 1
