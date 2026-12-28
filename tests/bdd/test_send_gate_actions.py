# ruff: noqa: PT018, E501
"""features/05 and features/06 (M6.3): the reply after an executed action is sent.

Bound here: 05 "Issued documents are sent automatically at autonomy L2" and 06 "Supervisor
approves and the agent resumes" (new step texts, no feature edits). They run the real graph on
`fakes.m54c_env.World` (dev Postgres with real commits, the in-process commerce-mcp, fake models,
the recording outbound port). Interface and rulings: `fakes/m63_env.py`.

Owner rulings (quoted): "the auto-exec allowlist is empty by default" (the L2 scenario names
`send_document`, an R1 action the gate lets through at L2; no money action is auto-executed here);
the reply goes "to the verified address only"; "claim before send".
"""

from __future__ import annotations

import base64
import json
import re
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pytest_bdd import given, parsers, scenario, then, when

from fakes.contacts import ANNA
from fakes.m54b_env import SigningKeys
from fakes.m54b_fixtures import signing_keys  # noqa: F401  (pytest fixture)
from fakes.m54c_env import PhotosOnEveryTicket, World
from fakes.m61_env import draft_payload, paragraph, script_drafts
from fakes.m63_env import ProbingOutbound, executed_answer, issue_documents, owner_rows
from fakes.mcp_write_env import eur
from fakes.sop_env import FINISH, SopScriptModel, call, classification_for

F05, F06 = "05_order_tools.feature", "06_refund_approval.feature"
SO = "SO-2026-01842"


@scenario(F05, "Issued documents are sent automatically at autonomy L2")
def test_issued_documents_sent_at_l2() -> None: ...


@scenario(F06, "Supervisor approves and the agent resumes")
def test_supervisor_approves_and_the_agent_resumes() -> None: ...


class Holder:
    """The world of the scenario, opened on first use from what the Background arranged."""

    def __init__(
        self, run: Callable[[Any], Any], keys: SigningKeys, ctx: dict[str, Any], tmp: Path
    ) -> None:
        self.run, self.keys, self.ctx, self.tmp = run, keys, ctx, tmp
        self.world: World | None = None
        self.outbound = ProbingOutbound()

    def get(self) -> World:
        if self.world is None:
            self.world = self.run(
                World.open(
                    self.tmp / "world",
                    self.keys,
                    autonomy_for=self.ctx.get("autonomy_for"),
                    evidence=PhotosOnEveryTicket(2),
                    **self.ctx.get("arrangement", {}),
                )
            )
            assert self.world is not None
            if self.ctx.get("documents"):
                issue_documents(self.world, self.ctx["documents"])
        return self.world


@pytest.fixture
def graph(
    run: Callable[[Any], Any],
    signing_keys: SigningKeys,  # noqa: F811
    ctx: dict[str, Any],
    tmp_path: Path,
) -> Iterator[Holder]:
    holder = Holder(run, signing_keys, ctx, tmp_path)
    try:
        yield holder
    finally:
        if holder.world is not None:
            run(holder.world.close())


# --- Backgrounds ---------------------------------------------------------------------------------
@given(parsers.parse('order "{so_no}" (PO "{po}") is "{status}" with B/L "{bl}" and ETA "{eta}"'))
def _order_shipped(so_no: str, po: str, status: str, bl: str, eta: str) -> None:
    assert (so_no, po, status) == (SO, "NH-4471", "SHIPPED")


@given(parsers.parse('documents "{issued}" are issued for "{so_no}" and "{missing}" is not issued'))
def _documents(ctx: dict[str, Any], issued: str, so_no: str, missing: str) -> None:
    docs = tuple(d.strip() for d in issued.split(","))
    assert so_no == SO and missing not in docs
    ctx["documents"] = docs


@given(
    parsers.parse(
        'the ERP is seeded with buyer "{buyer}" (currency "{currency}") '
        'and verified contact "{email}"'
    )
)
def _erp_seeded_06(ctx: dict[str, Any], buyer: str, currency: str, email: str) -> None:
    ctx.update(buyer=buyer, currency=currency, contact=email)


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


@given(parsers.parse('users "{u1}" ({r1}), "{u2}" ({r2}), "{u3}" ({r3}) exist'))
def _users(ctx: dict[str, Any], u1: str, r1: str, u2: str, r2: str, u3: str, r3: str) -> None:
    ctx["users"] = {u1: r1, u2: r2, u3: r3}


# --- 05 L2 ---------------------------------------------------------------------------------------------
def documents_sent_answer(ctx: Any) -> dict[str, Any]:
    """A drafter that writes from what was executed: the documents of the `[executed:..]` blocks of
    its context, BL_COPY in plain words (M10.2: a system code in the text is a finding)."""
    block = ctx.text.split("[executed:", 1)[1] if ctx.executed else ""
    codes = [c for c in ("BL_COPY", "PL", "CI", "COO") if re.search(rf"\b{c}\b", block)]
    named = ", ".join(codes).replace("BL_COPY", "B/L copy")
    text = f"We have sent you the requested documents: {named or 'none'}."
    return draft_payload([paragraph(s, text) for s in ctx.subtasks or ("shipping_docs_request",)])


@when("the buyer asks for the B/L copy and packing list", target_fixture="run_")
def _asks_for_documents(graph: Holder, run: Callable[[Any], Any]) -> SimpleNamespace:
    world = graph.get()
    ids = run(
        world.durable.deliver_mail(
            body="Hello,\n\nPlease send us the B/L copy and the packing list for PO NH-4471.\n"
        )
    )
    world.tickets.append(uuid.UUID(ids["ticket_id"]))
    world.messages.append(uuid.UUID(ids["message_id"]))
    model = SopScriptModel(
        responses=[],
        classification=classification_for("shipping_docs_request"),
        script=[call("get_order", ref="NH-4471"), call("list_documents", so_no=SO), FINISH],
        extract_facts={"document_type": "BL_COPY, PL"},
    )
    worker = run(world.worker("W1", model=model, outbound=graph.outbound))
    script_drafts(worker.model, documents_sent_answer)
    status = run(worker.inbound(ids["message_id"]))
    assert status == "processed", status
    return SimpleNamespace(ids=ids, worker=worker)


@then(parsers.parse('"{tool}" is called for "{first}" and "{second}" to contact "{email}"'))
def _called_for(
    graph: Holder, run: Callable[[Any], Any], tool: str, first: str, second: str, email: str
) -> None:
    world = graph.get()
    calls = [c for c in world.mcp.write_calls if c.name == tool]
    assert [c.outcome for c in calls] == ["ok", "ok"]
    assert [c.arguments["doc_type"] for c in calls] == [first, second]
    assert all(c.token_sent is False for c in calls)  # an R1 action at L2: no approval token
    assert all(c.arguments["so_no"] == SO for c in calls)
    assert email == ANNA
    orders = world.mcp.erp._orders[SO]  # pyright: ignore[reportPrivateUsage]
    sent = {d.doc_type: d.sent_to for d in orders.documents if d.sent_to}
    assert sent == {first: email, second: email}  # the ERP registered both to the verified contact
    assert world.mcp.write_calls == calls  # nothing else was written, no money action


@then("each call carries an idempotency_key")
def _idempotency_keys(graph: Holder) -> None:
    calls = [c for c in graph.get().mcp.write_calls if c.name == "send_document"]
    keys = [c.arguments.get("idempotency_key") for c in calls]
    assert all(isinstance(k, str) and k for k in keys) and len(set(keys)) == len(keys)


@then("the reply confirms both documents were sent")
def _reply_confirms(graph: Holder, run: Callable[[Any], Any], run_: Any) -> None:
    (email,) = graph.outbound.sent
    assert email.to == graph.get().durable.address  # this scenario's own verified address
    assert "B/L copy" in email.body_text and "PL" in email.body_text
    (row,) = run(
        owner_rows(
            graph.get(),
            "SELECT status, kind FROM app.outbound_messages WHERE ticket_id = :t AND kind = 'reply'",
            t=uuid.UUID(run_.ids["ticket_id"]),
        )
    )
    assert row["status"] == "sent"
    ticket = run(graph.get().durable.ticket(run_.ids["ticket_id"]))
    assert (ticket.status, ticket.status_reason) == ("resolved", None)


# --- 06 Supervisor approves and the agent resumes -------------------------------------------------------
@given(
    parsers.re(
        r'a pending supervisor approval for a EUR (?P<amount>[0-9,]+\.[0-9]{2}) credit note on "(?P<so_no>[^"]+)"$'
    ),
    target_fixture="approval",
)
def _pending(graph: Holder, run: Callable[[Any], Any], amount: str, so_no: str) -> SimpleNamespace:
    assert so_no == SO
    world = graph.get()
    parked = run(world.park(amount, intent="damage_claim", photos=2, claim_type="damage"))
    assert "supervisor" in run(world.row(parked.approval_id))["approvers_required"]
    return SimpleNamespace(
        id=parked.approval_id,
        ticket_id=parked.ticket_id,
        message_id=parked.message_id,
        amount=amount,
    )


@when(parsers.re(r'"(?P<who>[a-z]+)" approves it$'))
def _approves(
    graph: Holder, run: Callable[[Any], Any], ctx: dict[str, Any], approval: Any, who: str
) -> None:
    world = graph.get()
    run(world.approve(approval.id, who))
    resumer = run(world.worker("W2", outbound=graph.outbound))
    script_drafts(resumer.model, executed_answer)
    ctx["resume"] = run(resumer.resume(approval.id))


def claims_of(token: str) -> dict[str, Any]:
    payload = token.split(".")[1]
    return dict(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))))


@then(
    parsers.re(
        r'a single-use approval token scoped to "(?P<action>[a-z_]+)", "(?P<so_no>[^"]+)", EUR (?P<amount>[0-9,]+\.[0-9]{2}) is minted$'
    )
)
def _token_minted(
    graph: Holder, run: Callable[[Any], Any], approval: Any, action: str, so_no: str, amount: str
) -> None:
    (token,) = run(graph.get().tokens_of(approval.id))
    claims = claims_of(token)
    assert (claims["action_type"], claims["entity_id"]) == (action, so_no)
    assert (claims["amount_minor"], claims["currency"]) == (eur(amount).amount_minor, "EUR")
    assert claims["jti"] and claims["exp"] - claims["iat"] == 900
    # single-use: the request is consumed by the one execution
    assert run(graph.get().effective_status(approval.id)) == "consumed"


@then("the graph resumes from the checkpoint")
def _resumes(ctx: dict[str, Any]) -> None:
    assert ctx["resume"] == "processed"


@then(parsers.re(r'"(?P<tool>[a-z_]+)" succeeds with expected_version (?P<version>[0-9]+)$'))
def _succeeds(graph: Holder, tool: str, version: str) -> None:
    (call_,) = [c for c in graph.get().mcp.write_calls if c.name == tool]
    assert call_.outcome == "ok" and str(call_.arguments["expected_version"]) == version


@then(parsers.parse('the reply is sent and the ticket status becomes "{status}"'))
def _reply_sent(graph: Holder, run: Callable[[Any], Any], approval: Any, status: str) -> None:
    (email,) = graph.outbound.sent
    assert email.to == graph.get().durable.address and "1,150.00" in email.body_text
    assert email.in_reply_to and email.subject.startswith("[HL-#")
    ticket = run(graph.get().durable.ticket(str(approval.ticket_id)))
    assert (ticket.status, ticket.status_reason) == (status, None)
    (row,) = run(
        owner_rows(
            graph.get(),
            "SELECT status FROM app.outbound_messages WHERE ticket_id = :t AND kind = 'reply'",
            t=approval.ticket_id,
        )
    )
    assert row["status"] == "sent"
