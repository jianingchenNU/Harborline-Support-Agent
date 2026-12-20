# ruff: noqa: PT018, F811
"""M5.5 T-ESC-5: an escalated ticket with a pending approval, the takeover of it, and the agent
afterwards (m5b-plan §6.3, §6.4, §11.0 C-3), on COMMITTED rows of the dev Postgres through the
worker (as `app_worker`) and the API (as `app_api`), `fakes/m54c_env.World`.

Owner decisions (quoted):
- constitution / FR-ESC-02: the agent never acts on an escalated case;
- plan C-3: "after a takeover the agent executes nothing";
- plan §6.4 (S5b): on an escalated ticket "only `compliance` or `admin` may take it over (else 403
  `role_not_permitted`), and its status stays `escalated`";
- plan §6.3: "A request of another message still `awaiting_approval` cannot be decided any more
  (API check 7, 409) ... It stays `awaiting_approval` and visible ... a human ends it through
  takeover; event `ticket.escalated` lists these `open_approvals`".

The approved-but-unconsumed request voided by the worker (T-REV-6) and check 7 of the API alone are
covered by test_m54c_revalidate_pg.py and test_m54b_decision_pg.py; this file adds the path where
the escalation is made by the real worker run and the human acts afterwards.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest

from fakes.m54c_env import World
from fakes.m54c_fixtures import signing_keys, world  # noqa: F401  (pytest fixtures)
from fakes.m55_env import BANK_TEXT
from fakes.sop_env import SopScriptModel, classification_for

pytestmark = pytest.mark.integration


def error_of(resp: httpx.Response, status: int, code: str) -> None:
    assert resp.status_code == status, resp.text
    assert resp.json()["error"] == code, resp.text


def bank_model() -> SopScriptModel:
    return SopScriptModel(
        responses=[], classification=classification_for("payment_details_change"), script=[]
    )


async def escalated_while_parked(world: World) -> Any:
    """A claim parks for approval; a second mail of the buyer asks to change the bank details."""
    parked = await world.park()
    ids = await world.durable.deliver_mail(body=BANK_TEXT, in_reply_to=parked.ids["rfc_message_id"])
    assert ids["ticket_id"] == parked.ids["ticket_id"]
    world.messages.append(uuid.UUID(ids["message_id"]))
    worker = await world.worker("W2", model=bank_model())
    assert await worker.inbound(ids["message_id"]) == "processed"
    parked.second = ids  # type: ignore[attr-defined]
    parked.second_worker = worker  # type: ignore[attr-defined]
    return parked


async def test_an_escalation_while_a_request_is_parked_leaves_the_request_visible_and_undecidable(
    world: World,
) -> None:
    p = await escalated_while_parked(world)
    ticket = await world.durable.ticket(p.ids["ticket_id"])
    assert (ticket.status, ticket.status_reason, ticket.escalated_to) == (
        "escalated",
        "payment_details_change",
        "compliance",
    )
    (event,) = await world.events(p.ids["ticket_id"], "ticket.escalated")
    assert event.actor == "system"
    assert event.payload["open_approvals"] == [str(p.approval_id)]
    assert (await world.row(p.approval_id))["status"] == "awaiting_approval"  # visible, not closed
    sam = await world.person("sam")
    error_of(await world.api.decide(sam, p.approval_id, "approve"), 409, "ticket_not_actionable")
    assert (await world.row(p.approval_id))["revision"] == 1
    assert world.resumes.resumes == []
    assert world.mcp.write_calls == [] and await world.mcp.credit_notes() == []
    assert p.second_worker.deps.outbound.sent == []


@pytest.mark.parametrize("role", ["compliance", "admin"])
async def test_compliance_or_admin_takes_over_an_escalated_ticket_and_the_agent_executes_nothing(
    world: World, role: str
) -> None:
    p = await escalated_while_parked(world)
    lee = await world.person("lee")
    error_of(await world.api.takeover(lee, p.ticket_id), 403, "role_not_permitted")
    assert (await world.api.ticket_row(p.ticket_id))["assignee_id"] is None
    assert await world.api.takeovers(p.ticket_id) == []
    assert (await world.row(p.approval_id))[
        "status"
    ] == "awaiting_approval"  # the 403 changed nothing

    taker = await world.api.user([role])
    response = await world.api.takeover(taker, p.ticket_id)
    assert response.status_code == 200, response.text
    row = await world.api.ticket_row(p.ticket_id)
    assert (row["status"], row["assignee_id"]) == ("escalated", str(taker.id))  # not reopened
    assert await world.api.takeovers(p.ticket_id) == [taker.id]
    assert await world.effective_status(p.approval_id) == "taken_over"
    (taken,) = await world.events(p.ids["ticket_id"], "ticket.taken_over")
    assert taken.actor == f"user:{taker.id}"
    (approval_taken,) = await world.events(p.ids["ticket_id"], "approval.taken_over")
    assert approval_taken.actor == f"user:{taker.id}"
    assert world.resumes.resumes == [p.approval_id]

    assert await world.resume(p) == "processed"  # the parked run ends in human_review, no write
    state = await world.state_of(p.ids["ticket_id"], p.ids["message_id"])
    assert state["approval_outcome"] == "taken_over" and state["review_reason"] == "taken_over"
    assert world.mcp.write_calls == [] and await world.mcp.credit_notes() == []
    assert await world.tokens_of(p.approval_id) == []
    assert await world.events(p.ids["ticket_id"], "approval.revalidated") == []
    after = await world.durable.ticket(p.ids["ticket_id"])
    assert after.status == "escalated"  # still the compliance case


async def test_after_the_takeover_a_later_message_proposes_nothing_executable(
    world: World,
) -> None:
    """C-3 on the escalated ticket: another claim mail of the verified buyer is read, but the
    agent proposes no request, executes nothing and sends nothing (`agent_not_actionable`)."""
    p = await escalated_while_parked(world)
    admin = await world.api.user(["admin"])
    assert (await world.api.takeover(admin, p.ticket_id)).status_code == 200
    assert await world.resume(p) == "processed"
    ids, model = await world.claim_mail(
        "1150.00", in_reply_to=p.ids["rfc_message_id"], with_claim=False
    )
    assert ids["ticket_id"] == p.ids["ticket_id"]
    worker = await world.worker("W3", model=model)
    assert await worker.inbound(ids["message_id"]) == "processed"
    assert await world.requests_of(ids["message_id"]) == []
    assert world.mcp.write_calls == [] and worker.deps.outbound.sent == []
    state = await world.state_of(ids["ticket_id"], ids["message_id"])
    assert state["review_reason"] == "agent_not_actionable"
    assert (await world.durable.ticket(ids["ticket_id"])).status == "escalated"
