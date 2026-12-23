# ruff: noqa: E501, PT018, RUF015
# ruff: noqa: PT018
"""features/06 (M6.1): the four scenarios whose last steps name a drafted reply.

Bound here, whole: "Small in-policy claim is auto-approved within the L3 band", "Refund above the
auto band waits for supervisor approval", "Approver edits the amount downward" and "Rejection
leads to a policy-based decline draft". They run the real graph on `fakes.m54c_env.World` (dev
Postgres, the shared approval API as `app_api`, the recording commerce-mcp world, fake models).

Not bound here (stay deferred, tasks.md): "Supervisor approves and the agent resumes" (M6.3: its
last step, "the reply is sent and the ticket status becomes resolved", is the send gate).

Owner rulings (quoted):
- "Drafter context follows the decision-38 ruling ... such a draft is never sent automatically."
- the M6.1 task: after `execute_actions` succeeds the reply is drafted from what was EXECUTED
  (`[executed:<action_type>]`: the amount and currency of the executed action), so a superseded
  amount (the proposal an approver edited) is not in the context outside the buyer's own email;
  after a rejection a decline is drafted and HELD for the reviewer (no automatic send).
- the send gate holds everything in M6.1 (no outbound row of kind 'reply' exists).

Interfaces: `fakes/m61_env.py`. The approval detail GET gains `draft_reply` and `photos`.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pytest_bdd import given, parsers, scenario, then, when
from sqlalchemy import text

from fakes.m52b_claims_env import add_photos, buyer_facts, claim_script, damage_photos
from fakes.m54b_env import Env, SigningKeys
from fakes.m54b_fixtures import signing_keys  # noqa: F401  (pytest fixture)
from fakes.m54c_env import PhotosOnEveryTicket, World
from fakes.m61_env import (
    DraftContext,
    commitment,
    draft_payload,
    draft_requests,
    outside_wrappers,
    paragraph,
    parse_context,
    script_drafts,
)
from fakes.mcp_write_env import eur
from fakes.sop_env import SopScriptModel, classification_for

FEATURE = "06_refund_approval.feature"
AUTO = {"issue_credit_note"}


@scenario(FEATURE, "Small in-policy claim is auto-approved within the L3 band")
def test_small_in_policy_claim() -> None: ...


@scenario(FEATURE, "Refund above the auto band waits for supervisor approval")
def test_refund_above_the_auto_band() -> None: ...


@scenario(FEATURE, "Approver edits the amount downward")
def test_approver_edits_the_amount_downward() -> None: ...


@scenario(FEATURE, "Rejection leads to a policy-based decline draft")
def test_rejection_leads_to_a_decline_draft() -> None: ...


# --- the scenario's worlds -----------------------------------------------------------------------
@pytest.fixture
def approval_env(run: Callable[[Any], Any], signing_keys: SigningKeys) -> Iterator[Env]:  # noqa: F811
    env = Env(signing_keys)
    try:
        yield env
    finally:
        run(env.close())


class Holder:
    """The graph world of the scenario, opened on first use from the Background's arrangement."""

    def __init__(self, run: Callable[[Any], Any], env: Env, ctx: dict[str, Any], tmp: Path) -> None:
        self.run, self.env, self.ctx, self.tmp = run, env, ctx, tmp
        self.world: World | None = None

    def open(self, **extra: Any) -> World:
        assert self.world is None
        world: World = self.run(
            World.open(
                self.tmp / "graph",
                self.env.keys,
                api=self.env,
                autonomy_for=self.ctx["autonomy_for"],
                evidence=PhotosOnEveryTicket(2),
                **{**self.ctx["arrangement"], **extra},
            )
        )
        self.world = world
        return world

    def get(self) -> World:
        return self.world if self.world is not None else self.open()


@pytest.fixture
def graph(
    run: Callable[[Any], Any], approval_env: Env, ctx: dict[str, Any], tmp_path: Path
) -> Iterator[Holder]:
    holder = Holder(run, approval_env, ctx, tmp_path)
    try:
        yield holder
    finally:
        if holder.world is not None:
            run(holder.world.close())


# --- Background -----------------------------------------------------------------------------------
@given(
    parsers.parse(
        'the ERP is seeded with buyer "{buyer}" (currency "{currency}") '
        'and verified contact "{email}"'
    )
)
def _erp_seeded(ctx: dict[str, Any], buyer: str, currency: str, email: str) -> None:
    ctx.update(buyer=buyer, currency=currency, email=email)


@given(
    parsers.parse(
        'order "{so_no}" is "{status}" on "{on}", paid EUR {paid}, '
        "refunded EUR {refunded}, version {version:d}"
    )
)
def _order_arranged(
    ctx: dict[str, Any], so_no: str, status: str, on: str, paid: str, refunded: str, version: int
) -> None:
    from datetime import date

    assert (status, refunded) == ("DELIVERED", "0.00")
    ctx.update(
        so_no=so_no,
        arrangement={
            "delivered_on": date.fromisoformat(on),
            "version": version,
            "paid_minor": eur(paid).amount_minor,
        },
    )


@given(parsers.parse("the FX snapshot is 1 EUR = {rate} USD"))
def _fx(ctx: dict[str, Any], rate: str) -> None:
    ctx["fx"] = rate


@given(parsers.parse('intent "{intent}" has autonomy "{level}"'))
def _autonomy(ctx: dict[str, Any], intent: str, level: str) -> None:
    ctx["autonomy_for"] = lambda i, _lv=level, _in=intent: _lv if i == _in else "L1"


@given(parsers.parse('users "{u1}" ({r1}), "{u2}" ({r2}), "{u3}" ({r3}) exist'))
def _users(ctx: dict[str, Any], u1: str, r1: str, u2: str, r2: str, u3: str, r3: str) -> None:
    ctx["users"] = {u1: r1, u2: r2, u3: r3}


# --- helpers ---------------------------------------------------------------------------------------
async def drafts_of(world: World, ticket_id: Any) -> list[dict[str, Any]]:
    async with world.api.owner.connect() as c:
        if not (
            await c.execute(text("SELECT to_regclass('app.reply_drafts') IS NOT NULL"))
        ).scalar_one():
            return []
        rows = await c.execute(
            text(
                "SELECT * FROM app.reply_drafts WHERE ticket_id = :t ORDER BY message_id, version"
            ),
            {"t": uuid.UUID(str(ticket_id))},
        )
        return [dict(r._mapping) for r in rows]


def executed_answer(ctx: DraftContext) -> dict[str, Any]:
    """A drafter that writes from what was executed: the amount of the `[executed:...]` block."""
    block = ctx.text.split("[executed:", 1)[1] if ctx.executed else ""
    minor = int(re.search(r"amount_minor\W+(\d+)", block).group(1)) if block else None  # type: ignore[union-attr]
    shown = f"EUR {minor // 100:,}.{minor % 100:02d}" if minor is not None else "EUR ?"
    return draft_payload(
        [
            paragraph(s, f"We have issued a credit note of {shown} for the damaged goods.")
            for s in (ctx.subtasks or ("damage_claim",))
        ],
        commitments=[commitment("credit_note", minor, "EUR")] if minor is not None else [],
    )


def draft_calls(worker: Any) -> list[DraftContext]:
    return [parse_context(m) for m in draft_requests(worker.model)]


# --- Small in-policy claim ----------------------------------------------------------------------------
@when(
    parsers.parse(
        'the buyer reports {qty:d} broken mugs (SKU "{sku}") worth EUR {amount} with {photos:d} '
        'photos on "{on}"'
    ),
    target_fixture="run_",
)
def _reports_mugs(
    graph: Holder, run: Callable[[Any], Any], qty: int, sku: str, amount: str, photos: int, on: str
) -> SimpleNamespace:
    """Both auto-execute lists (the agent's and commerce-mcp's) hold `issue_credit_note`, as the
    owner's M6.1c decision 3 requires for a money action without an approval; 12 mugs of SKU 37446
    are EUR 8.00 each on the seeded order, so the claim is worth EUR 96.00."""
    # Coordinator ruling 2026-12-20: the Background stays literal (delivered 2026-12-05) and the
    # scenario runs with now = the report date, 2026-12-08 UTC: the worker's clock gives the policy
    # facts, and the fake ERP gets an injected clock for the claim's opened date
    # (`FakeErpAdapter.from_seed_dir(..., clock=)`, optional, default unchanged)
    from datetime import UTC, datetime

    now = datetime.fromisoformat(on).replace(hour=10, tzinfo=UTC)
    world = graph.open(auto_execute=AUTO, erp_clock=lambda: now)
    world.agent_auto_execute = frozenset(AUTO)
    assert eur(amount).amount_minor == qty * 800
    ids = run(
        world.durable.deliver_mail(
            body=f"Hello,\n\n{qty} mugs broke on PO NH-4471, please credit.\n"
        )
    )
    run(add_photos(world.durable, ids["message_id"], damage_photos(photos)))  # type: ignore[arg-type]
    model = SopScriptModel(
        responses=[],
        classification=classification_for("damage_claim"),
        script=claim_script(),
        extract_facts=buyer_facts(qty, sku=sku, resolution="credit_note", claim_type="damage"),
    )
    worker = run(world.worker("W1", model=model, clock=lambda: now, lease_seconds=3e8))
    script_drafts(worker.model, executed_answer)
    got = run(worker.inbound(ids["message_id"]))
    assert got == "processed", got
    return SimpleNamespace(ids=ids, worker=worker, world=world)


@then(parsers.parse('the policy verdict is "{decision}" with rule "{rule}"'))
def _verdict_with_rule(
    graph: Holder, run: Callable[[Any], Any], run_: Any, decision: str, rule: str
) -> None:
    events = run(graph.get().events(run_.ids["ticket_id"], "sop.verdict"))
    assert [e.payload["decision"] for e in events] == [decision]
    assert rule in events[0].payload["rule_ids"]


@then(parsers.parse('"{first}" and "{second}" are executed without an approval request'))
def _both_executed(
    graph: Holder, run: Callable[[Any], Any], run_: Any, first: str, second: str
) -> None:
    world = graph.get()
    assert [(c.name, c.outcome) for c in world.mcp.write_calls] == [(first, "ok"), (second, "ok")]
    assert run(world.requests_of(run_.ids["message_id"])) == []
    claims = run(world.mcp.wenv.ok("get_claims", {"so_no": "SO-2026-01842"}))["claims"]
    assert [c["opened_at"][:10] for c in claims] == ["2026-12-08"]  # the injected clock's date
    assert len(run(world.mcp.credit_notes())) == 1


@then(parsers.parse("the reply confirms a credit note of EUR {amount}"))
def _reply_confirms(graph: Holder, run: Callable[[Any], Any], run_: Any, amount: str) -> None:
    calls = draft_calls(run_.worker)
    assert len(calls) == 1, "the reply is drafted once, after the actions were executed"
    assert calls[0].executed == ("issue_credit_note",)
    (draft,) = run(drafts_of(graph.get(), run_.ids["ticket_id"]))
    assert f"EUR {amount}" in draft["body_text"]
    assert [json.loads(c) if isinstance(c, str) else c for c in [draft["commitments"]]][0] == [
        {"kind": "credit_note", "amount_minor": eur(amount).amount_minor, "currency": "EUR"}
    ]
    # M6.3: an auto-executed action at L3 sends its reply (the draft stays `ready`, no `sent` status)
    assert draft["status"] == "ready"
    assert len(run(world_outbound(graph.get(), run_.ids["ticket_id"]))) == 1  # the claimed row


async def world_outbound(world: World, ticket_id: Any) -> list[Any]:
    async with world.api.owner.connect() as c:
        rows = await c.execute(
            text("SELECT id FROM app.outbound_messages WHERE ticket_id = :t"),
            {"t": uuid.UUID(str(ticket_id))},
        )
        return list(rows)


# --- Refund above the auto band ---------------------------------------------------------------------------
@when(
    parsers.parse('the buyer reports damaged goods worth EUR {amount} with photos on "{on}"'),
    target_fixture="approval",
)
def _reports_damage(
    graph: Holder, run: Callable[[Any], Any], amount: str, on: str
) -> SimpleNamespace:
    world = graph.get()
    parked = run(world.park(amount, intent="damage_claim", photos=2, claim_type="damage"))
    return SimpleNamespace(
        id=parked.approval_id,
        ticket_id=parked.ticket_id,
        message_id=parked.message_id,
        worker=parked.worker,
        parked=parked,
    )


@then(parsers.parse('the policy verdict is "{decision}" at level "{level}"'))
def _verdict_at_level(
    graph: Holder, run: Callable[[Any], Any], approval: Any, decision: str, level: str
) -> None:
    row = run(graph.get().row(approval.id))
    assert any(v and v.get("decision") == decision for v in row["verdicts"])
    assert level in row["approvers_required"]


@then(parsers.parse('the graph is interrupted at node "{node}"'))
def _interrupted_at(graph: Holder, run: Callable[[Any], Any], approval: Any, node: str) -> None:
    world = graph.get()
    interrupts = run(world.interrupts_of(str(approval.ticket_id), str(approval.message_id)))
    assert [i.value for i in interrupts] == [{"approval_id": str(approval.id)}]
    assert node == "await_approval" and run(world.row(approval.id))["node"] == node


@then(parsers.parse('the ticket status is "{status}"'))
def _ticket_status(graph: Holder, run: Callable[[Any], Any], approval: Any, status: str) -> None:
    ticket = run(graph.get().durable.ticket(str(approval.ticket_id)))
    assert ticket.status == status


@then("the approval request shows proposed action, rule ids, photo summaries, and the draft reply")
def _request_shows(
    graph: Holder, approval_env: Env, run: Callable[[Any], Any], ctx: dict[str, Any], approval: Any
) -> None:
    sam = run(graph.get().person("sam"))
    detail = run(approval_env.call(sam, "GET", f"/v1/approvals/{approval.id}")).json()
    assert [a["action_type"] for a in detail["proposed_actions"]] == ["issue_credit_note"]
    rule_ids = [r for v in detail["verdicts"] if v for r in v["rule_ids"]]
    assert rule_ids and all(isinstance(r, str) for r in rule_ids)
    photos = detail["photos"]
    assert len(photos) == 2 and all(p["summary"] and p["filename"] for p in photos)
    reply = detail["draft_reply"]
    assert reply is not None and reply["kind"] == "reply" and reply["version"] == 1
    assert reply["body_text"].strip() and reply["subject"].startswith("[HL-")
    assert reply["status"] == "ready"  # guarded and waiting for the decision; not held, not sent


@then(parsers.parse('no write tool beyond "{allowed}" has been called'))
def _no_write_beyond(graph: Holder, run: Callable[[Any], Any], approval: Any, allowed: str) -> None:
    assert {c.name for c in graph.get().mcp.write_calls} <= {allowed}
    assert run(graph.get().mcp.credit_notes()) == []


# --- Approver edits the amount downward -------------------------------------------------------------------
@given(
    parsers.re(
        r"a pending (?P<role>supervisor|finance) approval for a EUR (?P<amount>[0-9,]+\.[0-9]{2}) credit note$"
    ),
    target_fixture="approval",
)
def _pending(graph: Holder, run: Callable[[Any], Any], role: str, amount: str) -> SimpleNamespace:
    world = graph.get()
    parked = run(world.park(amount, intent="damage_claim", photos=2, claim_type="damage"))
    assert role in run(world.row(parked.approval_id))["approvers_required"]
    return SimpleNamespace(
        id=parked.approval_id,
        ticket_id=parked.ticket_id,
        message_id=parked.message_id,
        worker=parked.worker,
        parked=parked,
        amount=amount,
    )


@when(
    parsers.re(
        r'"(?P<who>[a-z]+)" edits the amount to EUR (?P<amount>[0-9,]+\.[0-9]{2}) with comment "(?P<comment>[^"]+)"$'
    )
)
def _edits(
    graph: Holder,
    approval_env: Env,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    approval: Any,
    who: str,
    amount: str,
    comment: str,
) -> None:
    world = graph.get()
    resp = run(
        approval_env.edit(
            run(world.person(who)),
            cast(Any, SimpleNamespace(id=approval.id)),  # only `.id` is read
            eur(amount),  # type: ignore[arg-type]
            action_index=0,
            comment=comment,
        )
    )
    assert resp.status_code == 200, resp.text
    ctx["edited"] = amount
    resumer = run(world.worker("W2"))
    script_drafts(resumer.model, executed_answer)
    ctx["resume"] = run(resumer.resume(approval.id))
    ctx["resumer"] = resumer


@then(parsers.parse("the policy engine re-evaluates EUR {amount} and allows it"))
def _re_evaluated(
    graph: Holder, run: Callable[[Any], Any], ctx: dict[str, Any], approval: Any, amount: str
) -> None:
    world = graph.get()
    row = run(world.row(approval.id))
    assert row["status"] == "approved"
    assert (
        row["approved_actions"][0]["payload"]["amount"]["amount_minor"] == eur(amount).amount_minor
    )
    assert ctx["resume"] == "processed", ctx["resume"]


@then(parsers.parse('"{tool}" is executed for EUR {amount}'))
def _executed_for(graph: Holder, run: Callable[[Any], Any], tool: str, amount: str) -> None:
    world = graph.get()
    assert [c.name for c in world.mcp.write_calls] == [tool]
    (note,) = run(world.mcp.credit_notes())
    assert note["amount"] == {"amount_minor": eur(amount).amount_minor, "currency": "EUR"}


@then(parsers.parse("the reply states EUR {amount} and does not mention EUR {old}"))
def _reply_states(
    graph: Holder,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    approval: Any,
    amount: str,
    old: str,
) -> None:
    world = graph.get()
    calls = draft_calls(ctx["resumer"])
    assert len(calls) == 1 and calls[0].executed == ("issue_credit_note",)
    old_minor = str(eur(old).amount_minor)
    # the superseded amount is not in the drafter's context outside the buyer's own email
    visible = outside_wrappers(calls[0].text)
    assert old not in visible and old_minor not in visible
    final = [d for d in run(drafts_of(world, approval.ticket_id)) if d["status"] != "superseded"]
    (draft,) = final
    assert f"EUR {amount}" in draft["body_text"]
    assert old not in draft["body_text"] and old_minor not in draft["body_text"]
    assert draft["version"] == 2  # v1 (before the decision) is kept
    assert draft["status"] == "ready"  # M6.3: the approved action ran, the reply was sent


# --- Rejection --------------------------------------------------------------------------------------------
@when(
    parsers.re(r'"(?P<who>[a-z]+)" rejects it with reason "(?P<reason>[^"]+)"$'),
    target_fixture="rejected",
)
def _rejects(
    graph: Holder,
    approval_env: Env,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    approval: Any,
    who: str,
    reason: str,
) -> SimpleNamespace:
    world = graph.get()
    resp = run(approval_env.decide(run(world.person(who)), approval.id, "reject", comment=reason))
    assert resp.status_code == 200, resp.text
    resumer = run(world.worker("W2"))
    ctx["resume"] = run(resumer.resume(approval.id))
    return SimpleNamespace(worker=resumer, who=who, reason=reason)


@then("no money-moving tool is called")
def _no_money_tool(graph: Holder, run: Callable[[Any], Any]) -> None:
    world = graph.get()
    assert [c.name for c in world.mcp.write_calls] == []
    assert run(world.mcp.credit_notes()) == [] and run(world.mcp.refunds()) == []


@then(parsers.parse('a decline reply is drafted and held for "{who}" to review'))
def _decline_held(
    graph: Holder, run: Callable[[Any], Any], approval: Any, rejected: Any, who: str
) -> None:
    world = graph.get()
    calls = draft_calls(rejected.worker)
    assert len(calls) == 1 and calls[0].executed == ()  # nothing was executed to write about
    assert calls[0].verdicts, "a decline is written from the policy verdict and its rule ids"
    final = [d for d in run(drafts_of(world, approval.ticket_id)) if d["status"] != "superseded"]
    (draft,) = final
    assert draft["kind"] == "decline" and draft["status"] == "held"
    held = [e.payload for e in run(world.events(approval.ticket_id, "draft.held"))]
    assert [h["draft_id"] for h in held] == [str(draft["id"])] and held[0]["reason"]
    # the decision is the reviewer's: the ticket stays with a human, as before M6.1
    ticket = run(world.durable.ticket(str(approval.ticket_id)))
    assert (ticket.status, ticket.status_reason) == ("human_review", "approval_rejected")
    assert run(world_outbound(world, approval.ticket_id)) == []
    decided = [e for e in run(world.events(approval.ticket_id, "approval.decided"))]
    assert decided and str(decided[-1].payload.get("user_id"))  # `who` rejected it
    assert who == rejected.who == "sam"
