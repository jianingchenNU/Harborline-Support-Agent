# ruff: noqa: PT018
"""pytest-bdd wiring. Each phase binds its feature files with `scenarios(...)` in its own
module; step definitions use `fake_model` (no real LLM) and, from M1, the ERP gateway.

ERP fixtures (M1.5/M1.6): `backend` yields the FakeErpAdapter (default) or, marked `odoo`, the
OdooAdapter. Scenarios in ODOO_AND_FAKE run on both; ODOO_ONLY scenarios only on Odoo; every
other ERP scenario only on the Fake. pytest-bdd has no async steps, so steps drive the async
gateway through the `run` fixture (one event loop per test).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, parsers, then, when

from common.errors import Unavailable
from common.money import Money
from fakes.erp_arrange import ErpArranger, FakeArranger, OdooArranger
from fakes.erp_backends import BACKEND_PARAMS, make_fake, make_odoo
from fakes.erp_builders import idem_key, maybe_await, state
from fakes.fake_chat_model import FakeChatModel
from fakes.gated_guard import guard_report
from fakes.intake_env import IntakeEnv
from fakes.mcp_write_env import WriteEnv, eur, fail_write, money_json

CLAIM_TYPE = "shortage"  # no photos needed: a shortage claim does not depend on photo evidence
ODOO_AND_FAKE = {"test_buyer_po_is_resolved", "test_order_status_is_derived"}
ODOO_ONLY = {
    "test_integration_user_least_privilege",
    "test_only_json2_is_used",
    "test_credit_note_is_booked_in_odoo",
}


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Any:
    """A gated @deterministic scenario of 01/02 must not be skipped or xfailed at run time."""
    outcome = yield
    guard_report(item, outcome.get_result())


@pytest.fixture
def fake_model() -> Callable[[str], FakeChatModel]:
    """Factory: `fake_model("fixture_name")` replays tests/fixtures/llm/fixture_name.json."""
    return FakeChatModel.from_fixture


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "backend" not in metafunc.fixturenames:
        return
    name = metafunc.definition.originalname
    if name in ODOO_ONLY:
        params: list[Any] = [BACKEND_PARAMS[1]]
    elif name in ODOO_AND_FAKE:
        params = BACKEND_PARAMS
    else:
        params = ["fake"]
    metafunc.parametrize("backend", params, indirect=True)


@pytest.fixture
def run() -> Iterator[Callable[[Any], Any]]:
    loop = asyncio.new_event_loop()
    try:
        yield loop.run_until_complete
    finally:
        loop.close()


@dataclass
class Backend:
    erp: Any
    logistics: Any
    arranger: ErpArranger
    client: Any = None  # Json2Client on the odoo leg


@pytest.fixture
def backend(
    request: pytest.FixtureRequest, tmp_path: Path, run: Callable[[Any], Any]
) -> Iterator[Backend]:
    if request.param == "fake":
        # The status outline starts without logistics events: each row controls the one
        # "latest event" (the fixture seed carries an ACT DEPA otherwise).
        empty = "order_status_is_derived" in request.node.name
        erp, logistics = make_fake(tmp_path, empty_events=empty)
        yield Backend(erp, logistics, FakeArranger(erp, logistics))
        return
    erp, logistics, client = make_odoo()
    try:
        yield Backend(erp, logistics, OdooArranger(erp, logistics), client)
    finally:
        run(client.aclose())


@pytest.fixture
def erp(backend: Backend) -> Any:
    return backend.erp


@pytest.fixture
def logistics(backend: Backend) -> Any:
    return backend.logistics


@pytest.fixture
def arranger(backend: Backend) -> ErpArranger:
    return backend.arranger


@pytest.fixture
def ctx() -> dict[str, Any]:
    return {}


@pytest.fixture
def intake(run: Callable[[Any], Any]) -> Iterator[IntakeEnv]:
    """Email intake environment (M3.1+): real app in-process, in-memory object store, recording
    enqueuer, fixed clock, dev Postgres inside one outer transaction rolled back at teardown.
    Created and used on the `run` fixture's event loop (BDD steps are sync)."""
    env = run(IntakeEnv.open())
    try:
        yield env
    finally:
        run(env.close())


# --- Background of features/12_erp_integration.feature ---------------------------------------
@given("the ERP adapter is configured")
def _configured(erp: Any) -> None:
    assert erp is not None


@given(parsers.parse('buyer "{buyer}" ("{company}", currency "{currency}") is seeded'))
def _buyer_seeded(erp: Any, run: Any, buyer: str, company: str, currency: str) -> None:
    b = run(erp.get_buyer(buyer))
    assert (b.company, b.currency) == (company, currency)


@given(
    parsers.parse('order "{so_no}" with customer reference "{po_no}" belongs to buyer "{buyer}"')
)
def _order_belongs(
    erp: Any, run: Any, ctx: dict[str, Any], so_no: str, po_no: str, buyer: str
) -> None:
    order = run(erp.get_order(buyer, so_no))
    assert order.po_no == po_no
    ctx.update(so_no=so_no, buyer=buyer, pol=order.pol, pod=order.pod, bl_no=order.bl_no)


# --- write-tool steps shared by features/12 (Fake and Odoo legs) ----
# The commerce-mcp write tools are driven through the in-memory MCP client over the backend's
# gateway (`WriteEnv(erp=..., logistics=...)`), exactly like the read tools in M2.1.
@pytest.fixture
def mcp(backend: Backend, tmp_path: Path) -> WriteEnv:
    return WriteEnv(tmp_path, erp=backend.erp, logistics=backend.logistics)


def _plan_credit_note(
    mcp: WriteEnv, run: Callable[[Any], Any], so_no: str, amount: Money, tool: str
) -> dict[str, Any]:
    """A credit-note call ready to run: fresh key, the order's current version, a supervisor
    token scoped to (tool, order, amount, ticket, key)."""
    key = idem_key("bdd")
    # a credit note without a claim is an overpayment refund (limited to what the ERP shows as
    # overpaid, nothing on a correctly paid order): arrange the claim the approver approved
    # (create_claim is R1: no token, works on Fake and Odoo)
    run(mcp.deliver(so_no))  # the claim windows count from the delivery
    claim_id = run(mcp.claim_for(so_no, amount, claim_type=CLAIM_TYPE, via_tool=True))
    # the approver saw the order as it is now (read through the tool: works on Fake and Odoo)
    token = mcp.token(
        tool, key, so_no=so_no, amount=amount, version=run(mcp.version(so_no)), claim_id=claim_id
    )
    args = run(mcp.credit_args(key, amount, so_no=so_no, token=token, claim_id=claim_id))
    return {"tool": tool, "so_no": so_no, "amount": amount, "key": key, "args": args}


@given(parsers.parse('an approved token for "{tool}" EUR {amount} on "{so_no}"'))
def _approved_token(
    mcp: WriteEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    tool: str,
    amount: str,
    so_no: str,
) -> None:
    ctx["plan"] = _plan_credit_note(mcp, run, so_no, eur(amount), tool)


@when(parsers.parse('commerce-mcp executes "{tool}" with the order\'s current version'))
def _execute_with_current_version(
    mcp: WriteEnv, erp: Any, run: Callable[[Any], Any], ctx: dict[str, Any], tool: str
) -> None:
    plan = ctx["plan"]
    assert plan["tool"] == tool
    ctx["credits_before"] = run(erp.get_invoices(ctx["buyer"], plan["so_no"]))
    ctx["order_before"] = run(erp.get_order(ctx["buyer"], plan["so_no"]))
    ctx["result"] = run(mcp.ok(tool, plan["args"]))  # args carry the current version


@then(
    parsers.parse(
        "the ERP has one new credit note (out_refund) for EUR {amount} "
        "linked to the order's invoice"
    )
)
def _one_new_credit_note(
    erp: Any, run: Callable[[Any], Any], ctx: dict[str, Any], amount: str
) -> None:
    after = run(erp.get_invoices(ctx["buyer"], ctx["plan"]["so_no"]))
    before_ids = {i.invoice_id for i in ctx["credits_before"]}
    new = [i for i in after if i.invoice_id not in before_ids]
    assert len(new) == 1 and new[0].kind == "credit_note"
    assert new[0].amount == eur(amount)
    assert ctx["result"]["credit_note_id"] and ctx["result"]["number"] == new[0].number
    invoices = {i.number for i in after if i.kind == "invoice"}
    assert ctx["result"]["invoice_number"] in invoices  # linked to the order's invoice


@then(parsers.parse("the order's refunded-or-credited total increases by EUR {amount}"))
def _refunded_increases(
    erp: Any, run: Callable[[Any], Any], ctx: dict[str, Any], amount: str
) -> None:
    order = run(erp.get_order(ctx["buyer"], ctx["plan"]["so_no"]))
    delta = order.refunded.amount_minor - ctx["order_before"].refunded.amount_minor
    assert delta == eur(amount).amount_minor
    assert order.version != ctx["order_before"].version


@given(
    parsers.parse('two approved credit-note actions for "{so_no}" with the same expected version')
)
def _two_actions(mcp: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], so_no: str) -> None:
    amount = eur("1150.00")  # the scenario leaves the amount open
    ctx["version_read"] = run(mcp.version(so_no))
    ctx["plans"] = [
        _plan_credit_note(mcp, run, so_no, amount, "issue_credit_note") for _ in range(2)
    ]
    assert all(p["args"]["expected_version"] == ctx["version_read"] for p in ctx["plans"])
    assert ctx["plans"][0]["key"] != ctx["plans"][1]["key"]


@when("both are executed at the same time")
def _execute_both(mcp: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    async def both() -> list[Any]:
        return list(await asyncio.gather(*(mcp.call(p["tool"], p["args"]) for p in ctx["plans"])))

    ctx["results"] = run(both())


@then("exactly one succeeds")
def _exactly_one_ok(ctx: dict[str, Any]) -> None:
    ok = [r for r in ctx["results"] if not r.is_error]
    assert len(ok) == 1, [r.structured_content for r in ctx["results"]]


@then(parsers.parse('the other returns error type "{etype}" with the new version'))
def _other_conflicts(
    mcp: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], etype: str
) -> None:
    (failed,) = [r for r in ctx["results"] if r.is_error]
    error = failed.structured_content["error"]
    assert error["type"] == etype
    new_version = run(mcp.version(ctx["plans"][0]["so_no"]))
    assert new_version != ctx["version_read"]
    assert error["details"]["current_version"] == new_version


@given(parsers.parse('the order was changed after the agent read version "{label}"'))
def _order_changed(
    mcp: WriteEnv, erp: Any, run: Callable[[Any], Any], ctx: dict[str, Any], label: str
) -> None:
    """The opaque label stands for the version the agent really read; the order then changes."""
    ctx.setdefault("versions", {})[label] = run(mcp.version(ctx["so_no"]))
    ctx["order_before"] = run(erp.get_order(ctx["buyer"], ctx["so_no"]))
    # Fake-only hook (the scenario is @deterministic): any order write bumps the version.
    run(maybe_await(erp.set_order_state(ctx["so_no"], state(picking="done"))))
    ctx["changed_version"] = run(mcp.version(ctx["so_no"]))
    assert ctx["changed_version"] != ctx["versions"][label]


@when(parsers.parse('"{tool}" is called with expected_version "{label}"'))
def _call_with_old_version(
    mcp: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any], tool: str, label: str
) -> None:
    args = {
        "so_no": ctx["so_no"],
        "expected_version": ctx["versions"].get(label, label),
        "reason_code": "customer_request",
        "idempotency_key": idem_key("bdd"),
    }
    ctx["error"] = run(mcp.err(tool, args))


@then(parsers.re(r'the gateway returns error type "(?P<etype>[A-Za-z]+)"$'))
def _gateway_error(ctx: dict[str, Any], etype: str) -> None:
    assert ctx["error"]["type"] == etype
    if etype == "Conflict":
        assert ctx["error"]["details"]["current_version"] == ctx["changed_version"]


@then("nothing is written to the ERP")
def _nothing_written(erp: Any, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    writes = {"cancel_order", "change_order_lines", "create_credit_note", "create_refund"}
    assert not writes & set(erp.calls), erp.calls
    order = run(erp.get_order(ctx["buyer"], ctx["so_no"]))
    assert order.version == ctx["changed_version"] and order.status == ctx["order_before"].status


@given(parsers.parse('"{tool}" timed out after the ERP had created the credit note'))
def _timed_out_after_commit(
    mcp: WriteEnv, erp: Any, run: Callable[[Any], Any], ctx: dict[str, Any], tool: str
) -> None:
    plan = _plan_credit_note(mcp, run, ctx["so_no"], eur("1150.00"), tool)
    ctx["plan"] = plan
    ctx["credits_before"] = run(erp.get_invoices(ctx["buyer"], plan["so_no"]))
    fail_write(
        erp, "create_credit_note", Unavailable("erp timeout", retryable=True), after_commit=True
    )
    error = run(mcp.err(tool, plan["args"]))
    assert error["type"] == "Unavailable"


@when("the same call is retried with the same idempotency_key")
def _retry_same_key(mcp: WriteEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    ctx["result"] = run(mcp.ok(ctx["plan"]["tool"], ctx["plan"]["args"]))


@then("commerce-mcp finds the idempotency record and returns the existing credit note")
def _existing_credit_note(erp: Any, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    record = run(erp.lookup_idempotency(ctx["plan"]["key"]))
    assert record is not None and record.operation == "create_credit_note"
    assert record.res_ids == [ctx["result"]["credit_note_id"]]
    assert ctx["result"]["amount"] == money_json(ctx["plan"]["amount"])


@then("the ERP has exactly one credit note for that action")
def _exactly_one_credit_note(erp: Any, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    after = run(erp.get_invoices(ctx["buyer"], ctx["plan"]["so_no"]))
    before_ids = {i.invoice_id for i in ctx["credits_before"]}
    new = [i for i in after if i.invoice_id not in before_ids]
    assert [i.number for i in new] == [ctx["result"]["number"]]


# --- M6.3: steps shared by the send-gate scenarios (tests/bdd/test_send_gate*.py) ---
# Features 05, 06 and 09 arrange an intent's autonomy and a verified contact the same way. The
# other modules that need them keep their own copies (a module's own definition wins).
@given(parsers.parse('intent "{intent}" has autonomy "{level}"'))
def _m63_autonomy(ctx: dict[str, Any], intent: str, level: str) -> None:
    ctx["autonomy_for"] = lambda i, _lv=level, _in=intent: _lv if i == _in else "L1"
    ctx["autonomy_level"] = level


@given(parsers.parse('the ERP is seeded with buyer "{buyer}" and verified contact "{email}"'))
def _m63_buyer_and_contact(ctx: dict[str, Any], buyer: str, email: str) -> None:
    assert (buyer, email) == ("B-10421", "anna.berg@nordhavn.example")
    ctx.update(buyer=buyer, contact=email)
