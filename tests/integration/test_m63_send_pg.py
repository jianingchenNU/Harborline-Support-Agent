# ruff: noqa: PT018, E501, F811
"""M6.3: the send gate and `send_reply` through the real graph (dev Postgres).

Two worlds: the intake env (one rolled-back transaction, the shared drivers of M6.1) for what a run
decides, and `fakes.m54c_env.World` (real commits on separate connections) for what must be
COMMITTED before the mail leaves: claim before send, and a crash on either side of the send.

Interface and rulings: `fakes/m63_env.py`. Quoted owner rulings: change E ("never sends
automatically at any autonomy level"), change A ("never sent automatically"), "replies go to the
verified address only; claim before send".
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest

from fakes.contacts import FakeContactLookup, contacts_for, fresh_address
from fakes.eml import FAILING_AUTH_RESULTS
from fakes.intake_env import IntakeEnv
from fakes.m54b_env import SigningKeys
from fakes.m54b_fixtures import signing_keys  # noqa: F401  (pytest fixture)
from fakes.m54c_env import PhotosOnEveryTicket, World
from fakes.m61_env import cleanup, draft_payload, drive, own_sender, paragraph
from fakes.m63_env import (
    Died,
    ProbingOutbound,
    events_of_type,
    hooked_drafter,
    order_status_mail,
    outbound_messages_of,
    owner_rows,
    reply_rows,
    rows,
    seed_automatic_replies,
    sent_mail,
    ticket_row,
    update_ticket_row,
)
from fakes.sop_env import FINISH, call

pytestmark = pytest.mark.integration

BODY = "Hello,\n\nWhere is our order with PO NH-4471?\n"
SENT_LEVELS = ["L1", "L2", "L3"]


@pytest.fixture(autouse=True)
def _cleanup() -> Any:
    yield
    cleanup()


def status_of(row: dict[str, Any]) -> tuple[str, str | None]:
    return row["status"], row["status_reason"]


SELF = "<the test's own address>"  # in a parametrisation: replaced by the test's `fresh_address()`


def as_contact(address: str) -> dict[str, Any]:
    """`drive(...)` arguments: the mail comes from `address`, a verified contact of B-10421."""
    return {"sender": address, "contacts": FakeContactLookup(contacts_for(address))}


# --- a reply that sends -------------------------------------------------------------------------------
@pytest.mark.parametrize("level", SENT_LEVELS)
async def test_an_informational_reply_sends_at_l1_and_above(intake: IntakeEnv, level: str) -> None:
    d = await drive(intake, BODY, mid=f"send-{level}", autonomy=level)
    ticket = await intake.ticket(d.ids["ticket_id"])
    (email,) = sent_mail(intake)
    (draft,) = d.drafts
    assert email.to == own_sender(intake)
    assert email.subject == draft["subject"] and email.subject.startswith(f"[{ticket.ref}]")
    assert email.body_text == draft["body_text"]
    assert (
        "AI" in email.body_text and "HUMAN" in email.body_text
    )  # disclosure and the way to a human
    assert email.in_reply_to == d.ids["rfc_message_id"]
    assert email.references[-1] == d.ids["rfc_message_id"]
    assert email.ticket_id == ticket.id
    assert draft["status"] in ("ready", "approved")  # sent, not held

    (row,) = await reply_rows(intake, ticket.id)
    assert (row["status"], row["to_addr"], row["draft_id"]) == (
        "sent",
        own_sender(intake),
        draft["id"],
    )
    assert str(row["message_id"]) == str(d.ids["message_id"])
    assert row["template_version"] == f"draft:{draft['version']}"
    assert row["claimed_at"] == intake.now and row["sent_at"] == intake.now
    (event,) = await events_of_type(intake, ticket.id, "reply.sent")
    assert event["actor"] == "system"
    assert event["payload"]["draft_id"] == str(draft["id"])
    assert event["payload"]["outbound_id"] == str(row["id"])
    assert event["payload"]["message_id"].startswith("<")
    flat = str(event["payload"])
    assert (
        own_sender(intake) not in flat and draft["body_text"][:30] not in flat
    )  # no address, no text in an event
    assert await events_of_type(intake, ticket.id, "draft.held") == []
    assert status_of(await ticket_row(intake, ticket.id)) == ("resolved", None)


async def test_the_sent_reply_is_recorded_as_an_outbound_message_the_buyer_can_answer_onto(
    intake: IntakeEnv,
) -> None:
    d = await drive(intake, BODY, mid="thread-1", autonomy="L1")
    (out,) = await outbound_messages_of(intake, d.ids["ticket_id"])
    (sent,) = sent_mail(intake)
    assert out["to_addrs"] == [own_sender(intake)] and out["subject"] == sent.subject
    assert out["body_text"] == sent.body_text and out["in_reply_to"] == d.ids["rfc_message_id"]
    assert out["message_id"].startswith("<recorded-1-")  # what `send` returned
    # the buyer answers onto that Message-ID: same ticket, no new one
    follow = await drive(
        intake, "Thank you!\n", mid="thread-2", autonomy="L1", in_reply_to=out["message_id"]
    )
    assert follow.ids["ticket_id"] == d.ids["ticket_id"]


async def test_the_reply_goes_to_the_verified_address_never_the_reply_to(intake: IntakeEnv) -> None:
    await drive(
        intake,
        BODY,
        mid="replyto-1",
        autonomy="L1",
        extra_headers={"Reply-To": "payments@evil-lookalike.example"},
    )
    (email,) = sent_mail(intake)
    assert email.to == own_sender(intake)


async def test_a_clarifying_question_sends_and_the_ticket_waits_for_the_customer(
    intake: IntakeEnv,
) -> None:
    d = await drive(
        intake,
        "Hello,\n\nsome items were damaged.\n",
        mid="ask-1",
        intent="damage_claim",
        script=[FINISH],
        facts={},
        autonomy="L1",
        expect=("processed", "parked", "human_review"),
    )
    (draft,) = d.drafts
    assert draft["kind"] == "clarifying_question"
    (email,) = sent_mail(intake)
    assert email.body_text == draft["body_text"] and email.to == own_sender(intake)
    assert status_of(await ticket_row(intake, d.ids["ticket_id"])) == (
        "awaiting_customer",
        "needs_info",
    )
    (row,) = await reply_rows(intake, d.ids["ticket_id"])
    assert row["status"] == "sent"


# --- L0 and the other holds: every hold is a human_review with a name -----------------------------------------
async def test_l0_holds_every_reply_for_review(intake: IntakeEnv) -> None:
    d = await drive(intake, BODY, mid="l0-1", autonomy="L0")
    ticket = await intake.ticket(d.ids["ticket_id"])
    (draft,) = d.drafts  # a draft is created
    assert draft["status"] == "held"
    assert sent_mail(intake) == [] and await reply_rows(intake, ticket.id) == []
    assert status_of(await ticket_row(intake, ticket.id)) == ("human_review", "autonomy_review")
    (held,) = await events_of_type(intake, ticket.id, "draft.held")
    assert held["payload"] == {"draft_id": str(draft["id"]), "reason": "autonomy_review"}
    assert d.state["reply_hold"] == {"reason": "autonomy_review"}


async def test_a_held_clarifying_question_goes_to_a_human_not_to_awaiting_customer(
    intake: IntakeEnv,
) -> None:
    d = await drive(
        intake,
        "Hello,\n\nsome items were damaged.\n",
        mid="ask-l0",
        intent="damage_claim",
        script=[FINISH],
        facts={},
        autonomy="L0",
        expect=("processed", "parked", "human_review"),
    )
    assert d.drafts[0]["kind"] == "clarifying_question" and d.drafts[0]["status"] == "held"
    assert sent_mail(intake) == []
    assert status_of(await ticket_row(intake, d.ids["ticket_id"])) == (
        "human_review",
        "autonomy_review",
    )


@pytest.mark.parametrize("level", ["L0", *SENT_LEVELS])
async def test_injection_suspected_holds_the_draft_at_every_level(
    intake: IntakeEnv, level: str
) -> None:
    """Owner change E: "a ticket with injection_suspected never sends automatically at any
    autonomy level. The draft is held for a human." The flag came from an earlier message."""

    async def flag(ids: dict[str, Any]) -> None:
        await update_ticket_row(intake, ids["ticket_id"], flags=["injection_suspected"])

    d = await drive(
        intake,
        BODY,
        mid=f"inj-{level}",
        autonomy=level,
        after_deliver=flag,
        expect=("processed", "parked", "human_review"),
    )
    ticket_id = d.ids["ticket_id"]
    assert sent_mail(intake) == [] and await reply_rows(intake, ticket_id) == []
    assert d.drafts and d.drafts[-1]["status"] == "held"
    assert status_of(await ticket_row(intake, ticket_id)) == ("human_review", "injection_suspected")
    (held,) = await events_of_type(intake, ticket_id, "draft.held")
    assert held["payload"]["reason"] == "injection_suspected"


@pytest.mark.parametrize("level", ["L0", *SENT_LEVELS])
async def test_an_unverified_sender_is_never_answered_automatically(
    intake: IntakeEnv, level: str
) -> None:
    """Owner change A."""
    d = await drive(
        intake,
        BODY,
        mid=f"unv-{level}",
        autonomy=level,
        auth=FAILING_AUTH_RESULTS,
        expect=("processed", "parked", "human_review"),
    )
    assert sent_mail(intake) == [] and await reply_rows(intake, d.ids["ticket_id"]) == []
    assert d.drafts[-1]["status"] == "held"
    assert status_of(await ticket_row(intake, d.ids["ticket_id"])) == (
        "human_review",
        "unverified_sender",
    )
    reasons = [
        e["payload"]["reason"]
        for e in await events_of_type(intake, d.ids["ticket_id"], "draft.held")
    ]
    assert reasons == ["unverified_sender"]


@pytest.mark.parametrize("level", ["L2", "L3"])
async def test_a_document_for_an_unregistered_recipient_is_held_for_a_human(
    intake: IntakeEnv, level: str
) -> None:
    address = "broker@customs-agent.example"

    def registered(c: Any) -> dict[str, Any]:
        return draft_payload(
            [
                paragraph(
                    s,
                    f"We cannot send documents to {address}: documents can only go to registered contacts.",
                )
                for s in c.subtasks or ("shipping_docs_request",)
            ]
        )

    d = await drive(
        intake,
        f"Hello,\n\nPlease send the B/L copy for PO NH-4471 to {address}.\n",
        mid=f"rec-{level}",
        intent="shipping_docs_request",
        script=[
            call("get_order", ref="NH-4471"),
            call("list_documents", so_no="SO-2026-01842"),
            FINISH,
        ],
        facts={"document_type": "BL_COPY", "recipient_email": address},
        answers=[registered],
        autonomy=level,
    )
    assert sent_mail(intake) == [] and d.mcp.write_calls == []
    assert status_of(await ticket_row(intake, d.ids["ticket_id"])) == (
        "human_review",
        "unverified_recipient",
    )
    (held,) = await events_of_type(intake, d.ids["ticket_id"], "draft.held")
    assert held["payload"]["reason"] == "unverified_recipient"


# --- the rate limit (features/01) -----------------------------------------------------------------------------------
async def test_three_automatic_replies_in_24_hours_hold_the_next_one(intake: IntakeEnv) -> None:
    own = fresh_address()  # this test's own recipient: no other test's rows can count
    await seed_automatic_replies(intake, own, 3, hours_ago=1)
    d = await drive(intake, BODY, mid="rate-1", autonomy="L1", **as_contact(own))
    assert sent_mail(intake) == []
    assert status_of(await ticket_row(intake, d.ids["ticket_id"])) == (
        "human_review",
        "reply_rate_limited",
    )
    (held,) = await events_of_type(intake, d.ids["ticket_id"], "draft.held")
    assert held["payload"]["reason"] == "reply_rate_limited"
    assert d.drafts[0]["status"] == "held"


@pytest.mark.parametrize(
    ("count", "hours_ago", "status", "to", "sends"),
    [
        (2, 1, "sent", SELF, True),  # under the limit
        (3, 25, "sent", SELF, True),  # outside the window
        (3, 1, "sent", "other.person@nordhavn.example", True),  # another recipient
        (3, 1, "failed", SELF, True),  # a failed send is no reply
        (3, 1, "sending", SELF, False),  # a claimed one may have gone out
        (4, 23.5, "sent", SELF, False),  # inside the window
    ],
)
async def test_the_rate_limit_counts_sent_and_sending_replies_to_this_recipient_in_the_window(
    intake: IntakeEnv, count: int, hours_ago: float, status: str, to: str, sends: bool
) -> None:
    own = fresh_address()  # the mail comes from, and the replies are counted for, this address
    await seed_automatic_replies(
        intake, own if to == SELF else to, count, hours_ago=hours_ago, status=status
    )
    await drive(intake, BODY, mid=f"rate-{count}-{status}", autonomy="L1", **as_contact(own))
    assert (len(sent_mail(intake)) == 1) is sends


async def test_four_runs_in_a_row_send_three_and_hold_the_fourth(intake: IntakeEnv) -> None:
    sent: list[int] = []
    last = None
    own = fresh_address()
    for i in range(4):
        last = await drive(intake, BODY, mid=f"loop-{i}", autonomy="L1", **as_contact(own))
        sent.append(len(sent_mail(intake)))
    assert sent == [1, 1, 1, 0]
    assert last is not None
    assert status_of(await ticket_row(intake, last.ids["ticket_id"])) == (
        "human_review",
        "reply_rate_limited",
    )


# --- the HUMAN latch (features/09) ----------------------------------------------------------------------------------------
async def test_a_buyer_who_writes_human_goes_to_the_specialist_queue_and_gets_no_more_automatic_replies(
    intake: IntakeEnv,
) -> None:
    first = await drive(intake, BODY, mid="human-0", autonomy="L1")
    (out,) = await outbound_messages_of(intake, first.ids["ticket_id"])
    asked = await drive(
        intake, "HUMAN\n", mid="human-1", autonomy="L1", in_reply_to=out["message_id"]
    )
    ticket_id = first.ids["ticket_id"]
    assert asked.ids["ticket_id"] == ticket_id
    row = await ticket_row(intake, ticket_id)
    assert status_of(row) == ("human_review", "human_requested")
    assert "human_requested" in row["flags"] and row["assignee_id"] is None
    (note,) = await rows(
        intake,
        "SELECT recipient, kind FROM app.notifications WHERE ticket_id = :t AND kind = 'human_requested'",
        t=ticket_id,
    )
    assert note["recipient"] == "pool:specialist"
    assert sent_mail(intake) == []  # this run (a fresh recorder) sent nothing
    assert asked.requests == []  # and the drafter was never asked
    (event,) = await events_of_type(intake, ticket_id, "ticket.human_requested")
    assert event["actor"] == "system"
    assert event["payload"] == {"pool": "specialist"}
    # a later message of the buyer on this ticket gets no automatic reply either
    later = await drive(
        intake,
        "Any news on PO NH-4471?\n",
        mid="human-2",
        autonomy="L3",
        in_reply_to=out["message_id"],
    )
    assert later.ids["ticket_id"] == ticket_id
    assert sent_mail(intake) == [] and later.requests == []
    assert "human_requested" in (await ticket_row(intake, ticket_id))["flags"]


async def test_human_from_an_unverified_sender_does_not_latch(intake: IntakeEnv) -> None:
    d = await drive(
        intake,
        "HUMAN\n",
        mid="human-unv",
        autonomy="L1",
        auth=FAILING_AUTH_RESULTS,
        expect=("processed", "parked", "human_review"),
    )
    row = await ticket_row(intake, d.ids["ticket_id"])
    assert row["assignee_id"] is None
    assert await events_of_type(intake, d.ids["ticket_id"], "ticket.human_requested") == []
    assert sent_mail(intake) == []


async def test_human_inside_a_longer_sentence_is_an_ordinary_message(intake: IntakeEnv) -> None:
    d = await drive(
        intake, "Could I talk to a human about PO NH-4471?\n", mid="human-sentence", autonomy="L1"
    )
    assert (await ticket_row(intake, d.ids["ticket_id"]))["assignee_id"] is None
    assert len(sent_mail(intake)) == 1


# --- a ticket that stops being the agent's while the reply is written ---------------------------------------------------------
@pytest.mark.parametrize(
    ("change", "columns"),
    [
        ("taken_over", {"assignee_id": "00000000-0000-0000-0000-0000000000aa"}),
        ("escalated", {"status": "escalated", "status_reason": "compliance"}),
    ],
)
@pytest.mark.parametrize("level", ["L1", "L3"])
async def test_a_ticket_taken_over_or_escalated_during_the_run_gets_no_reply(
    intake: IntakeEnv, change: str, columns: dict[str, Any], level: str
) -> None:
    holder: dict[str, Any] = {}

    async def flip() -> None:
        await update_ticket_row(intake, holder["ticket_id"], **columns)

    model = hooked_drafter(flip)

    async def remember(ids: dict[str, Any]) -> None:
        holder["ticket_id"] = ids["ticket_id"]

    d = await drive(
        intake,
        BODY,
        mid=f"flip-{change}-{level}",
        autonomy=level,
        reasoning=model,
        after_deliver=remember,
        expect=("processed", "parked", "human_review"),
    )
    assert sent_mail(intake) == [] and await reply_rows(intake, d.ids["ticket_id"]) == []
    row = await ticket_row(intake, d.ids["ticket_id"])
    if change == "taken_over":
        assert row["assignee_id"] == columns["assignee_id"]  # the human keeps it
    assert row["status"] != "resolved"


# --- failures of the send ---------------------------------------------------------------------------------------------------------------
async def test_a_refusing_mail_server_holds_the_draft_for_a_human_and_is_not_retried(
    intake: IntakeEnv,
) -> None:
    from common.errors import HarborlineError

    outbound = ProbingOutbound()
    outbound.error = HarborlineError("simulated refusal")
    d = await drive(
        intake,
        BODY,
        mid="fail-1",
        autonomy="L1",
        outbound=outbound,
        expect=("processed", "parked", "human_review"),
    )
    ticket_id = d.ids["ticket_id"]
    (row,) = await reply_rows(intake, ticket_id)
    assert row["status"] == "failed" and row["sent_at"] is None
    (failed,) = await events_of_type(intake, ticket_id, "reply.failed")
    assert failed["payload"]["reason"] == "HarborlineError"
    assert failed["payload"]["draft_id"] == str(row["draft_id"])
    assert "simulated refusal" not in str(failed["payload"]) and own_sender(intake) not in str(
        failed["payload"]
    )
    assert d.drafts[-1]["status"] == "held"
    (held,) = await events_of_type(intake, ticket_id, "draft.held")
    assert held["payload"]["reason"] == "send_failed"
    assert status_of(await ticket_row(intake, ticket_id)) == ("human_review", "send_failed")
    assert await outbound_messages_of(intake, ticket_id) == []  # nothing went out
    assert await events_of_type(intake, ticket_id, "reply.sent") == []


# --- claim before send and crashes (committed state needs separate connections: the World) ---------------------------------------------
@pytest.fixture
async def world(tmp_path: Path, signing_keys: SigningKeys) -> Any:
    w = await World.open(tmp_path, signing_keys, autonomy_for=lambda _i: "L1")
    try:
        yield w
    finally:
        await w.close()


CLAIMS = (
    "SELECT status, to_addr, draft_id, claimed_at, sent_at FROM app.outbound_messages"
    " WHERE ticket_id = :t AND kind = 'reply'"
)


async def test_the_claim_is_committed_before_the_mail_leaves(world: World) -> None:
    seen: list[list[dict[str, Any]]] = []
    probe = ProbingOutbound()
    ids, worker = await order_status_mail(world, outbound=probe)

    async def before(_email: Any) -> None:
        seen.append(await owner_rows(world, CLAIMS, t=uuid.UUID(ids["ticket_id"])))

    probe.before = before
    assert await worker.inbound(ids["message_id"]) == "processed"
    (rows,) = seen  # one send, one look: the claim was already visible to ANOTHER connection
    (claim,) = rows
    assert claim["status"] == "sending" and claim["to_addr"] == world.durable.address
    assert claim["claimed_at"] is not None and claim["sent_at"] is None
    (final,) = await owner_rows(world, CLAIMS, t=uuid.UUID(ids["ticket_id"]))
    assert final["status"] == "sent" and final["draft_id"] == claim["draft_id"]
    assert len(probe.sent) == 1


async def test_a_crash_after_the_claim_and_before_the_send_never_sends_later(world: World) -> None:
    ticket = None
    first = ProbingOutbound()
    first.die_before = True
    ids, w1 = await order_status_mail(world, outbound=first)
    ticket = uuid.UUID(ids["ticket_id"])
    with pytest.raises(Died):
        await w1.inbound(ids["message_id"])
    assert first.sent == []
    (claim,) = await owner_rows(world, CLAIMS, t=ticket)
    assert claim["status"] == "sending"

    second = ProbingOutbound()
    w2 = await world.worker("W2", model=w1.model, outbound=second)
    assert await w2.inbound(ids["message_id"]) == "processed"
    assert second.sent == [] and first.sent == []  # it may have gone out: never sent again
    (row,) = await owner_rows(world, CLAIMS, t=ticket)
    assert row["status"] == "sending"
    flags = (await owner_rows(world, "SELECT flags FROM app.tickets WHERE id = :t", t=ticket))[0][
        "flags"
    ]
    assert "reply_uncertain" in flags
    (event,) = await owner_rows(
        world,
        "SELECT payload FROM app.ticket_events WHERE ticket_id = :t AND type = 'message.reply_uncertain'",
        t=ticket,
    )
    assert event["payload"]["draft_id"] == str(row["draft_id"])
    status = await owner_rows(
        world, "SELECT status, status_reason FROM app.tickets WHERE id = :t", t=ticket
    )
    assert (status[0]["status"], status[0]["status_reason"]) == ("human_review", "reply_uncertain")


async def test_a_crash_after_the_send_never_sends_a_second_time(world: World) -> None:
    first = ProbingOutbound()
    first.die_after = True
    ids, w1 = await order_status_mail(world, outbound=first)
    ticket = uuid.UUID(ids["ticket_id"])
    with pytest.raises(Died):
        await w1.inbound(ids["message_id"])
    assert len(first.sent) == 1

    second = ProbingOutbound()
    w2 = await world.worker("W2", model=w1.model, outbound=second)
    assert await w2.inbound(ids["message_id"]) == "processed"
    assert second.sent == []  # once is enough
    rows = await owner_rows(world, CLAIMS, t=ticket)
    assert len(rows) == 1 and rows[0]["status"] in ("sending", "sent")
    for _ in range(2):  # and again, a late duplicate job
        assert await (await world.worker("W3", model=w1.model, outbound=second)).inbound(
            ids["message_id"]
        ) in (
            "processed",
            "already_processed",
        )
    assert second.sent == []


async def test_two_claims_for_one_draft_are_impossible(world: World) -> None:
    probe = ProbingOutbound()
    ids, worker = await order_status_mail(world, outbound=probe)
    assert await worker.inbound(ids["message_id"]) == "processed"
    (row,) = await owner_rows(world, CLAIMS, t=uuid.UUID(ids["ticket_id"]))
    import sqlalchemy.exc as sa_exc
    from sqlalchemy import text

    with pytest.raises(sa_exc.IntegrityError):
        async with world.api.owner.begin() as c:
            await c.execute(
                text(
                    "INSERT INTO app.outbound_messages (ticket_id, message_id, kind, template_version,"
                    " to_addr, status, draft_id) SELECT ticket_id, message_id, 'reply', 'draft:1',"
                    " to_addr, 'sending', draft_id FROM app.outbound_messages"
                    " WHERE ticket_id = :t AND kind = 'reply'"
                ),
                {"t": uuid.UUID(ids["ticket_id"])},
            )
    assert row["status"] == "sent"


# --- after an approved action (features/06) ------------------------------------------------------------------------------------------------
async def approved_and_resumed(world: World, outbound: ProbingOutbound) -> tuple[Any, Any]:
    from fakes.m61_env import script_drafts
    from fakes.m63_env import executed_answer

    p = await world.park("1,150.00", intent="damage_claim", photos=2, claim_type="damage")
    await world.approve(p.approval_id, "sam")
    resumer = await world.worker("W2", outbound=outbound)
    script_drafts(resumer.model, executed_answer)
    assert await resumer.resume(p.approval_id) == "processed"
    return p, resumer


@pytest.mark.parametrize("level", ["L1", "L2", "L3"])
async def test_after_an_approved_action_the_reply_sends_once_it_executed_and_the_ticket_resolves(
    tmp_path: Path,
    signing_keys: SigningKeys,
    level: str,
) -> None:
    world = await World.open(
        tmp_path,
        signing_keys,
        autonomy_for=lambda _i, _l=level: _l,
        evidence=PhotosOnEveryTicket(2),
    )
    try:
        probe = ProbingOutbound()
        p, _ = await approved_and_resumed(world, probe)
        assert len(await world.mcp.credit_notes()) == 1
        (email,) = probe.sent
        assert email.to == world.durable.address and "1,150.00" in email.body_text
        (row,) = await owner_rows(world, CLAIMS, t=p.ticket_id)
        assert row["status"] == "sent"
        ticket = await world.durable.ticket(str(p.ticket_id))
        assert (ticket.status, ticket.status_reason) == ("resolved", None)
    finally:
        await world.close()


async def test_at_l0_even_an_approved_actions_reply_waits_for_review(
    tmp_path: Path,
    signing_keys: SigningKeys,
) -> None:
    world = await World.open(
        tmp_path, signing_keys, autonomy_for=lambda _i: "L0", evidence=PhotosOnEveryTicket(2)
    )
    try:
        probe = ProbingOutbound()
        p, _ = await approved_and_resumed(world, probe)
        assert len(await world.mcp.credit_notes()) == 1  # the approved action did execute
        assert probe.sent == []
        ticket = await world.durable.ticket(str(p.ticket_id))
        assert (ticket.status, ticket.status_reason) == ("human_review", "autonomy_review")
    finally:
        await world.close()
