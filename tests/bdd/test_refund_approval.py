# ruff: noqa: PT018
"""features/06_refund_approval.feature: tool-server scenarios (M2.3) and the approval-API
scenarios of M5.4b.

Bound here: "Tool server rejects writes without a valid token", "Approval token replay is
rejected", "Token scope mismatch is rejected", "Retried write is idempotent". They run at MCP
level (in-memory Client over the FakeErpAdapter, in-memory store, TestSigner keys).

M5.4b binds "Edit cannot increase the amount" and "Requester cannot approve their own request"
(approval API on the dev Postgres as `app_api`, `fakes.m54b_env`), and defines the API-level
steps of "Large refunds need two keys" (`the approval requires`, `only ... approves`, `...
also approves`). That scenario is bound as a whole by M5.4e (D-OVERPAY), which owns its graph
steps ("the buyer requests a refund ...", "the graph stays interrupted", "... is executed
once"); the two-key behaviour is also covered by tests/integration/test_m54b_decision_pg.py
(T-API-2). The
M5.6 binds "Approval SLA reminder and reassignment" (the cron, fakes.m56_env). The other 06
scenarios (policy/graph) belong to later tasks and stay unbound.

The Background arranges data through tests/fakes/mcp_write_env.py: the ERP fixtures plus order
SO-2026-01842 DELIVERED on the given date (ACT EQUIPMENT GTOT laden at POD), paid EUR 18,400.00,
refunded EUR 0.00 and order version 7 (the fake's integer version is 1 and each
`set_order_state` bumps it, so six bumps give 7), and a EUR/USD rate of 1.08.
"""

from __future__ import annotations

import importlib
import uuid
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from pytest_bdd import given, parsers, scenario, then, when

from common.errors import Unavailable
from common.money import Money
from fakes.erp_builders import idem_key
from fakes.m52b_claims_env import buyer_facts, claim_script
from fakes.m54b_env import Env, Req, SigningKeys, Spec, User, claim_facts
from fakes.m54b_fixtures import signing_keys  # noqa: F401  (pytest fixture)
from fakes.m54c_env import PhotosOnEveryTicket, World
from fakes.m56_env import CAL, REQUESTED_AT, SlaWorld
from fakes.m56_env import Req as SlaReq
from fakes.mcp_write_env import WriteEnv, eur, fail_write, money_json
from fakes.sop_env import SopScriptModel, classification_for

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
    ctx.update(
        so_no=so_no,
        env=env,
        arrangement={
            "delivered_on": date.fromisoformat(on),
            "version": version,
            "paid_minor": eur(paid).amount_minor,
        },
    )
    return env


@given(parsers.parse("the FX snapshot is 1 EUR = {rate} USD"))
def _fx_snapshot(wenv: WriteEnv, run: Callable[[Any], Any], rate: str) -> None:
    quote = run(wenv.erp.get_fx_rate("EUR", "USD"))
    assert abs(quote.rate - Decimal(rate)) < Decimal("0.000001")


def _autonomy_lookup(levels: dict[str, str]) -> Callable[[str], str]:
    """`GraphDeps.autonomy_for` of the scenario (m5b-plan 4.8): the levels the Background set,
    the SOP registry's default for any other intent."""
    intent_map = importlib.import_module("policy.sops.intent_map").load_intent_map()
    registry = importlib.import_module("policy.sops.registry").default_sop_registry()

    def autonomy_for(intent: str) -> str:
        if intent in levels:
            return levels[intent]
        return str(registry.get(intent_map[intent].sop_id).default_autonomy)

    return autonomy_for


@given(parsers.parse('intent "{intent}" has autonomy "{level}"'))
def _autonomy(ctx: dict[str, Any], intent: str, level: str) -> None:
    """Bound for real (M5.4f, m5b-plan 1.2 / 4.8): the override is the `autonomy_for` the
    scenario's graph workers get in their `GraphDeps` (`GraphWorld.open`), not a note in `ctx`."""
    levels: dict[str, str] = ctx.setdefault("autonomy", {})
    levels[intent] = level
    ctx["autonomy_for"] = _autonomy_lookup(levels)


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


# --- M5.4b: the approval API (dev Postgres as app_api; steps drive it through `run`) ----------
@scenario(FEATURE, "Edit cannot increase the amount")
def test_edit_cannot_increase_the_amount() -> None: ...


@scenario(FEATURE, "Requester cannot approve their own request")
def test_requester_cannot_approve_their_own_request() -> None: ...


# M5.4c: the scenarios that run the graph (fakes.m54c_env.World over the shared approval API)
# M5.4e: "Large refunds need two keys" is bound as a whole with the overpayment path (D-OVERPAY:
# the world has an order worth EUR 16,000.00 paid EUR 18,400.00, the Background literally); the
# claim-based two-key flow stays covered in tests/integration/test_m54c_approval_graph_pg.py.


@scenario(FEATURE, "Large refunds need two keys")
def test_large_refunds_need_two_keys() -> None: ...


@scenario(FEATURE, "Stale state is revalidated before executing")
def test_stale_state_is_revalidated_before_executing() -> None: ...


@scenario(FEATURE, "Pending approvals survive a worker restart")
def test_pending_approvals_survive_a_worker_restart() -> None: ...


@pytest.fixture
def approval_env(
    run: Callable[[Any], Any],
    signing_keys: SigningKeys,  # noqa: F811
    ctx: dict[str, Any],
) -> Iterator[Env]:
    env = Env(signing_keys)
    ctx["people"] = {}
    try:
        yield env
    finally:
        run(env.close())


def _person(run: Callable[[Any], Any], env: Env, ctx: dict[str, Any], name: str) -> User:
    """The Background's user `name` ("sam" supervisor, "fei" finance, "lee" specialist), created
    on first use with the role the Background gave."""
    people: dict[str, User] = ctx["people"]
    if name not in people:
        people[name] = run(env.user([ctx["users"][name]]))
    return people[name]


def _minor(amount: str) -> int:
    return eur(amount).amount_minor


@given(
    parsers.re(
        r"a pending (?P<role>supervisor|finance) approval for a EUR (?P<amount>[0-9,]+\.[0-9]{2}) "
        r"credit note$"
    ),
    target_fixture="approval",
)
def _pending_approval(
    approval_env: Env, run: Callable[[Any], Any], ctx: dict[str, Any], role: str, amount: str
) -> Req:
    req = run(approval_env.request(Spec.money(claim_facts(eur(amount)))))
    assert role in run(approval_env.row(req.id))["approvers_required"]
    return req


@given(
    parsers.re(r'"(?P<who>[a-z]+)" took over the ticket and requested approval$'),
    target_fixture="approval",
)
def _took_over_and_requested(
    approval_env: Env, run: Callable[[Any], Any], ctx: dict[str, Any], who: str
) -> Req:
    req = run(approval_env.request(Spec.money(claim_facts(eur("1150.00")))))
    needed = run(approval_env.row(req.id))["approvers_required"]
    # The requester also holds the role the request needs: the role check alone would let the
    # approval through, so the 403 below can only come from the requester check (M5b gate fix 4;
    # the Background's "lee" is a specialist, M5b has no human-initiated request, so the
    # requester is arranged as the taker, as tests/integration/test_m54b_decision_pg.py does).
    people: dict[str, User] = ctx["people"]
    assert who not in people
    people[who] = run(approval_env.user([ctx["users"][who], *needed]))
    resp = run(approval_env.takeover(people[who], req.ticket_id))
    assert resp.status_code == 200, resp.text
    ctx["requester"] = who
    ctx["could_approve_by_role"] = bool(set(needed) & set(people[who].roles))
    return req


@when(parsers.re(r'"(?P<who>[a-z]+)" edits the amount to EUR (?P<amount>[0-9,]+\.[0-9]{2})$'))
def _edits_the_amount(
    approval_env: Env,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    approval: Req,
    who: str,
    amount: str,
) -> None:
    ctx["response"] = run(
        approval_env.edit(_person(run, approval_env, ctx, who), approval, eur(amount))
    )


@when(parsers.re(r'"(?P<who>[a-z]+)" tries to approve$'))
def _tries_to_approve(
    approval_env: Env, run: Callable[[Any], Any], ctx: dict[str, Any], approval: Req, who: str
) -> None:
    ctx["response"] = run(
        approval_env.decide(_person(run, approval_env, ctx, who), approval.id, "approve")
    )
    if ctx.get("requester") == who:
        assert ctx["could_approve_by_role"]  # only the requester check can refuse this user
        assert ctx["response"].json()["error"] == "requester_cannot_approve", ctx["response"].text


@then(parsers.parse('the API responds {status:d} with error "{code}"'))
def _api_error(ctx: dict[str, Any], status: int, code: str) -> None:
    resp = ctx["response"]
    assert resp.status_code == status, resp.text
    assert resp.json()["error"] == code


@then(parsers.parse("the API responds {status:d}"))
def _api_status(ctx: dict[str, Any], status: int) -> None:
    assert ctx["response"].status_code == status, ctx["response"].text


# "Large refunds need two keys", the API steps (the scenario itself is bound in M5.4e, which
# supplies the Given/When that parks the graph and the Then steps that read the ERP): they use
# the pending request `approval` that step arranges.
@then(parsers.re(r'the approval requires "(?P<a>[a-z]+)" and "(?P<b>[a-z]+)"$'))
def _approval_requires(
    approval_env: Env, run: Callable[[Any], Any], approval: Req, a: str, b: str
) -> None:
    assert set(run(approval_env.row(approval.id))["approvers_required"]) == {a, b}


@when(parsers.re(r'only "(?P<who>[a-z]+)" approves$'))
def _only_approves(
    approval_env: Env, run: Callable[[Any], Any], ctx: dict[str, Any], approval: Req, who: str
) -> None:
    ctx["response"] = run(
        approval_env.decide(_person(run, approval_env, ctx, who), approval.id, "approve")
    )
    if ctx.get("requester") == who:
        assert ctx["could_approve_by_role"]  # only the requester check can refuse this user
        assert ctx["response"].json()["error"] == "requester_cannot_approve", ctx["response"].text
    assert ctx["response"].status_code == 200, ctx["response"].text
    assert ctx["response"].json()["status"] == "awaiting_approval"  # one key is not enough


@when(parsers.re(r'"(?P<who>[a-z]+)" also approves$'))
def _also_approves(
    approval_env: Env, run: Callable[[Any], Any], ctx: dict[str, Any], approval: Req, who: str
) -> None:
    ctx["response"] = run(
        approval_env.decide(_person(run, approval_env, ctx, who), approval.id, "approve")
    )
    if ctx.get("requester") == who:
        assert ctx["could_approve_by_role"]  # only the requester check can refuse this user
        assert ctx["response"].json()["error"] == "requester_cannot_approve", ctx["response"].text
    assert ctx["response"].status_code == 200, ctx["response"].text
    assert ctx["response"].json()["status"] == "approved"


# --- M5.4c: the graph steps ---
class GraphWorld:
    """The graph world of a scenario, built on first use from the Background's arrangement and
    sharing the scenario's approval API (so the API-level steps above act on the same rows)."""

    def __init__(self, run: Callable[[Any], Any], env: Env, ctx: dict[str, Any], tmp: Path) -> None:
        self.run, self.env, self.ctx, self.tmp = run, env, ctx, tmp
        self.world: World | None = None

    def open(self, **extra: Any) -> World:
        assert self.world is None, "the graph world is built once per scenario"
        arrangement = self.ctx["arrangement"]
        world: World = self.run(
            World.open(
                self.tmp / "graph",
                self.env.keys,
                api=self.env,
                autonomy_for=self.ctx.get("autonomy_for"),
                evidence=PhotosOnEveryTicket(2),
                **arrangement,
                **extra,
            )
        )
        self.world = world
        return world

    def assert_autonomy_in_force(self) -> None:
        """The Background's L3 for `damage_claim` is what the world's workers' deps carry."""
        autonomy_for = self.get().autonomy_for
        assert autonomy_for is not None, "the Background's autonomy step reached no GraphDeps"
        assert autonomy_for("damage_claim") == self.ctx["autonomy"]["damage_claim"] == "L3"

    def get(self) -> World:
        return self.world if self.world is not None else self.open()

    def drain(self) -> list[str]:
        return self.run(self.get().drain_resumes())


@pytest.fixture
def graph(
    run: Callable[[Any], Any], approval_env: Env, ctx: dict[str, Any], tmp_path: Path
) -> Iterator[GraphWorld]:
    holder = GraphWorld(run, approval_env, ctx, tmp_path)
    try:
        yield holder
    finally:
        if holder.world is not None:
            run(holder.world.close())


def _park(graph: GraphWorld, run: Callable[[Any], Any], amount: str) -> SimpleNamespace:
    world = graph.get()
    graph.assert_autonomy_in_force()
    # the Background is a damage claim story, and its autonomy override is for `damage_claim`
    parked = run(world.park(amount, intent="damage_claim", photos=2, claim_type="damage"))
    return SimpleNamespace(
        id=parked.approval_id, ticket_id=parked.ticket_id, message_id=parked.message_id
    )


@when(
    parsers.re(
        r"the buyer requests a refund of EUR (?P<amount>[0-9,]+\.[0-9]{2}) for an overpayment$"
    ),
    target_fixture="approval",
)
def _requests_overpayment_refund(
    graph: GraphWorld, run: Callable[[Any], Any], amount: str
) -> SimpleNamespace:
    """The buyer paid EUR `amount` too much (the order is worth and is invoiced EUR `amount`
    less than the Background's EUR 18,400.00 paid, D-OVERPAY) and asks for it back: the SOP
    proposes `issue_refund` from facts read by code (EUR 2,400 = USD 2,592: finance and
    supervisor). No claim is involved (an overpayment has none, D-CLAIM-1 does not apply)."""
    minor = eur(amount).amount_minor
    world = graph.open(overpaid_minor=minor)
    graph.assert_autonomy_in_force()
    ids = run(
        world.durable.deliver_mail(
            body=f"Hello,\n\nWe paid twice for PO NH-4471: please refund EUR {amount}.\n"
        )
    )
    model = SopScriptModel(
        responses=[],
        classification=classification_for("refund_request"),
        script=claim_script(),
        extract_facts=buyer_facts(0, resolution="refund", claim_type="overpayment", claim_lines=[]),
    )
    worker = run(world.worker("W1", model=model))
    got = run(worker.inbound(ids["message_id"]))
    assert got == "parked", f"the inbound job returned {got!r}, expected 'parked'"
    approval_id = run(world.the_request(ids["message_id"]))
    return SimpleNamespace(id=approval_id, ticket_id=ids["ticket_id"], message_id=ids["message_id"])


@then("the graph stays interrupted")
def _graph_stays_interrupted(graph: GraphWorld, run: Callable[[Any], Any], approval: Any) -> None:
    world = graph.get()
    interrupts = run(world.interrupts_of(str(approval.ticket_id), str(approval.message_id)))
    assert [i.value for i in interrupts] == [{"approval_id": str(approval.id)}]
    assert run(world.durable.message(str(approval.message_id))).processed_at is None
    assert world.mcp.write_calls == []  # one key of two: nothing was minted, nothing written


@then(parsers.re(r'"(?P<tool>[a-z_]+)" is executed once$'))
def _executed_once(graph: GraphWorld, run: Callable[[Any], Any], approval: Any, tool: str) -> None:
    world = graph.get()
    assert graph.drain() == ["processed"]
    assert [c.name for c in world.mcp.write_calls] == [tool]
    assert world.mcp.write_calls[0].outcome == "ok"
    refunds = run(world.mcp.refunds())
    assert len(refunds) == 1 and refunds[0]["amount"]["amount_minor"] == 240_000
    assert len(run(world.events(str(approval.ticket_id), "action.executed"))) == 1


@given(
    parsers.re(
        r"a pending approval for a EUR (?P<amount>[0-9,]+\.[0-9]{2}) credit note proposed at "
        r"order version (?P<version>[0-9]+)$"
    ),
    target_fixture="approval",
)
def _pending_at_version(
    graph: GraphWorld, run: Callable[[Any], Any], amount: str, version: str
) -> SimpleNamespace:
    approval = _park(graph, run, amount)
    action = run(graph.get().row(approval.id))["actions"][0]
    assert action["action_type"] == "issue_credit_note"
    assert action["expected_version"] == version == action["approval_version"]
    return approval


@given(
    parsers.re(
        r"a separate credit note of EUR (?P<amount>[0-9,]+\.[0-9]{2}) was issued meanwhile, "
        r"making the order version (?P<version>[0-9]+)$"
    )
)
def _separate_credit_note(
    graph: GraphWorld, run: Callable[[Any], Any], ctx: dict[str, Any], amount: str, version: str
) -> None:
    world = graph.get()
    run(world.mcp.book_credit_note(eur(amount)))
    assert run(world.mcp.version()) == version
    ctx["notes_before"] = len(run(world.mcp.credit_notes()))


@when(parsers.re(r'"(?P<who>[a-z]+)" approves$'))
def _approves(
    approval_env: Env,
    graph: GraphWorld,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    approval: Any,
    who: str,
) -> None:
    ctx["response"] = run(
        approval_env.decide(_person(run, approval_env, ctx, who), approval.id, "approve")
    )
    if ctx.get("requester") == who:
        assert ctx["could_approve_by_role"]  # only the requester check can refuse this user
        assert ctx["response"].json()["error"] == "requester_cannot_approve", ctx["response"].text
    assert ctx["response"].status_code == 200, ctx["response"].text


@then(parsers.re(r"revalidation detects version (?P<version>[0-9]+)$"))
def _revalidation_detects(
    graph: GraphWorld, run: Callable[[Any], Any], ctx: dict[str, Any], approval: Any, version: str
) -> None:
    ctx["resume_results"] = graph.drain()
    voided = run(graph.get().events(str(approval.ticket_id), "approval.voided"))
    assert [e.payload["reason"] for e in voided] == ["version_changed"]
    assert voided[0].payload["version"] == version
    ctx["voided"] = voided[0].payload


@then(
    parsers.re(
        r'the policy now returns "(?P<decision>[a-z_]+)" because cumulative credits would exceed '
        r"the paid amount$"
    )
)
def _policy_now_returns(ctx: dict[str, Any], decision: str) -> None:
    assert ctx["voided"]["decision"] == decision
    assert "REF-CUMULATIVE-CAP" in ctx["voided"]["rule_ids"]


@then("no credit note is issued from the stale approval")
def _no_credit_note_from_stale(
    graph: GraphWorld, run: Callable[[Any], Any], ctx: dict[str, Any], approval: Any
) -> None:
    world = graph.get()
    assert world.mcp.write_calls == []
    assert len(run(world.mcp.credit_notes())) == ctx["notes_before"]
    ticket = run(world.durable.ticket(str(approval.ticket_id)))
    assert ticket.status_reason == "action_blocked"


@given(
    parsers.re(r'a pending approval exists for ticket "(?P<ticket_no>[^"]+)"$'),
    target_fixture="approval",
)
def _pending_for_ticket(
    graph: GraphWorld, run: Callable[[Any], Any], ctx: dict[str, Any], ticket_no: str
) -> SimpleNamespace:
    """The ticket number of the scenario ("HL-#100231") cannot be created (ticket numbers come
    from the sequence, >= 100500, and are unique): the pending approval is for the ticket the
    harness delivers; its number is recorded."""
    approval = _park(graph, run, "1150.00")
    ctx["ticket_label"] = ticket_no
    return approval


@when("all worker processes are restarted")
def _restart_workers(graph: GraphWorld, run: Callable[[Any], Any]) -> None:
    run(graph.get().restart_workers())


@then("the graph resumes from the persisted checkpoint and completes")
def _graph_resumes_and_completes(
    graph: GraphWorld, run: Callable[[Any], Any], approval: Any
) -> None:
    world = graph.get()
    assert graph.drain() == ["processed"]  # a NEW worker process: nothing of the old one exists
    assert run(world.durable.message(str(approval.message_id))).processed_at is not None
    assert len(run(world.mcp.credit_notes())) == 1
    assert len(run(world.events(str(approval.ticket_id), "action.executed"))) == 1


# --- M5.6: the approval SLA cron (fakes.m56_env; the job runs as app_worker, time is injected) ---
@scenario(FEATURE, "Approval SLA reminder and reassignment")
def test_approval_sla_reminder_and_reassignment() -> None: ...


@pytest.fixture
def sla_world(run: Callable[[Any], Any]) -> Iterator[SlaWorld]:
    world = SlaWorld.open()
    try:
        yield world
    finally:
        run(world.close())


@given(
    parsers.re(
        r"a (?P<role>supervisor|finance) approval requested at (?P<hour>[0-9]{2}):00 business "
        r"time with a (?P<hours>[0-9]+) business-hour SLA$"
    ),
    target_fixture="sla_request",
)
def _approval_requested_at(
    sla_world: SlaWorld, run: Callable[[Any], Any], role: str, hour: str, hours: str
) -> SlaReq:
    # an R2 order change (a `request_order_change`), assigned to one person of the role
    assigned = f"user:{uuid.uuid4()}"
    req = run(sla_world.request(approvers=[role], sla_hours=int(hours), assigned_to=assigned))
    local = REQUESTED_AT.astimezone(ZoneInfo(CAL.tz))
    assert (local.hour, local.minute) == (int(hour), 0)
    assert CAL.is_business_time(REQUESTED_AT)
    assert run(sla_world.request_row(req))["sla_business_hours"] == int(hours)
    return req


@when(parsers.re(r"(?P<hours>[0-9]+) business hours pass without a decision$"))
def _business_hours_pass(
    sla_world: SlaWorld, run: Callable[[Any], Any], sla_request: SlaReq, hours: str
) -> None:
    """Hours since the request (the scenario's second step counts from the same start)."""
    sla_world.at(CAL.add_business_hours(REQUESTED_AT, timedelta(hours=int(hours))))
    run(sla_world.tick())
    assert run(sla_world.request_row(sla_request))["status"] == "awaiting_approval"


@then("a reminder is sent to the assigned approver")
def _reminder_sent(sla_world: SlaWorld, run: Callable[[Any], Any], sla_request: SlaReq) -> None:
    (note,) = run(sla_world.notifications(sla_request, "approval_reminder"))
    assert note["recipient"] == sla_request.assigned_to
    assert len(run(sla_world.events(sla_request.ticket_id, "approval.reminder_sent"))) == 1
    assert run(sla_world.events(sla_request.ticket_id, "approval.reassigned")) == []  # not yet


@then(parsers.re(r"the approval is reassigned to the (?P<role>supervisor|finance) pool$"))
def _reassigned_to_pool(
    sla_world: SlaWorld, run: Callable[[Any], Any], sla_request: SlaReq, role: str
) -> None:
    assert run(sla_world.request_row(sla_request))["assigned_to"] == f"pool:{role}"
    (event,) = run(sla_world.events(sla_request.ticket_id, "approval.reassigned"))
    assert event["payload"]["to"] == [f"pool:{role}"]
    assert len(run(sla_world.notifications(sla_request, "approval_reminder"))) == 1  # still one


@then("the buyer receives at most one templated holding reply")
def _at_most_one_holding_reply(
    sla_world: SlaWorld, run: Callable[[Any], Any], sla_request: SlaReq
) -> None:
    run(sla_world.tick())  # a later run adds nothing
    sent = sla_world.outbound.to(sla_request.ticket_id)
    assert len(sent) == 1
    assert sent[0].to == sla_world.address
    (row,) = run(sla_world.outbound_rows(sla_request.ticket_id))
    assert (row["kind"], row["status"]) == ("holding_reply", "sent")
    assert row["template_version"] == template().version


def template() -> Any:
    """The holding-reply template (loaded late: its module is part of M5.6)."""
    return importlib.import_module("agent.templates").load_template("holding_reply")
