# ruff: noqa: F811, F401, S608 - column names are written here, never input
"""M7b.2: a person changes a held reply before it is sent, and the check of a person's text.

The scenarios "A held reply is changed before it is released", "An approver changes the reply with
the last approval" and "A promise of an amount nobody approved is refused" of
15_console_replies.feature, on the real app and the real send job. What the agent does after an
approval with a text (it writes no other reply) is in test_m61_drafter_pg.py."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from agent.drafting.render import SIGNATURES
from fakes.m7b5_env import add_draft, held_ticket, insert
from fakes.m7b6_env import (
    EVENT_RELEASED,
    ReleaseWorker,
    address_of,
    answer,
    decisions,
    draft_row,
    events,
    mail_rows,
    query,
    refused,
    release,
    released,
    ticket_of,
)
from fakes.m54b_env import Env, SigningKeys, Spec
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration

SIGNATURE = f"\n\n--\n{SIGNATURES['en']}"
BEFORE = f"We are sorry about the cups.{SIGNATURE}"
AFTER = "We are very sorry about the twelve cups. Please keep them for now."


async def held(env: Env, **draft: Any) -> tuple[Any, Any, Any]:
    ticket, message, draft_id = await held_ticket(env)
    values = {"body_text": BEFORE, **draft}
    sets = ", ".join(f"{k} = :{k}" for k in values)
    await env.owner_sql(f"UPDATE app.reply_drafts SET {sets} WHERE id = :d", d=draft_id, **values)
    return ticket, message, draft_id


async def drafts(env: Env, message: Any) -> list[dict[str, Any]]:
    sql = "SELECT * FROM app.reply_drafts WHERE message_id = :m ORDER BY version"
    return await query(env, sql, m=message)


async def assert_refused(env: Env, response: Any, ticket: Any, message: Any) -> list[Any]:
    """Refused by the text check, with nothing written; returns what blocks."""
    assert response.status_code == 422, response.text
    assert response.json()["error"] == "reply_text_rejected"
    assert [d["status"] for d in await drafts(env, message)] == ["held"]
    assert await events(env, ticket, EVENT_RELEASED) == []
    assert env.enqueuer.release_attempts == []
    return [f for f in response.json()["findings"] if f["effect"] == "block"]


async def test_a_changed_reply_is_sent_once_and_both_texts_are_kept(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held(env)
    first = await release(env, lee, ticket, draft, reply_text=AFTER, comment="twelve")
    again = await release(env, lee, ticket, draft, reply_text=AFTER, comment="twelve")
    old, new = await drafts(env, message)
    assert answer(first) == answer(again) == released(new["id"])
    assert (old["id"], old["status"], old["body_text"]) == (draft, "superseded", BEFORE)
    # the signature with the sentence about the AI stays, whatever the person sent
    assert (new["status"], new["body_text"]) == ("released", AFTER + SIGNATURE)
    assert (new["author"], new["edited_by"]) == (f"user:{lee.id}", lee.id)
    (decision,) = await decisions(env, new["id"])
    assert (decision["user_id"], decision["hold_reason"]) == (lee.id, "autonomy_review")
    (event,) = await events(env, ticket, EVENT_RELEASED)
    assert event["actor"] == f"user:{lee.id}"
    assert event["payload"] == {
        "draft_id": str(new["id"]), "reason": "autonomy_review", "edited": True,
        "previous_draft_id": str(draft),
    }  # fmt: skip

    worker = ReleaseWorker(env)
    await worker.run(new["id"])
    await worker.run(new["id"])
    (mail,) = worker.outbound.sent
    assert mail.to == await address_of(env, message)
    assert mail.body_text == AFTER + SIGNATURE
    assert [r["status"] for r in await mail_rows(env, new["id"])] == ["sent"]
    assert await mail_rows(env, draft) == []
    assert (await ticket_of(env, ticket))["status"] == "resolved"


async def test_another_text_after_the_release_is_too_late(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, _, draft = await held(env)
    assert (await release(env, lee, ticket, draft, reply_text=AFTER)).status_code == 200
    late = await release(env, lee, ticket, draft, reply_text="Something else.")
    assert late.status_code == 409
    assert len(await events(env, ticket, EVENT_RELEASED)) == 1


async def test_a_text_that_was_not_changed_is_a_plain_release(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held(env)
    got = await release(env, lee, ticket, draft, reply_text="We are sorry about the cups.")
    assert answer(got) == released(draft)
    assert len(await drafts(env, message)) == 1


async def test_a_promise_of_an_amount_nobody_approved_is_refused(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held(env)
    got = await release(env, lee, ticket, draft, reply_text="We will refund EUR 500.00.")
    (finding,) = await assert_refused(env, got, ticket, message)
    assert finding["passage"] == "EUR 500.00"
    assert finding.get("confirmable") is None  # a specialist confirms nothing


async def test_a_sentence_of_the_agents_own_draft_is_never_refused(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, _, draft = await held(env, body_text=f"We will credit EUR 96.00.{SIGNATURE}")
    text = "Hello Anna. We will credit EUR 96.00."
    assert (await release(env, lee, ticket, draft, reply_text=text)).status_code == 200


async def test_the_data_of_another_customer_is_refused(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held(env)
    text = "Please write to mia.keller@another-shop.example about it."
    got = await release(env, lee, ticket, draft, reply_text=text)
    (finding,) = await assert_refused(env, got, ticket, message)
    assert finding["check"] == "other_party_pii"


async def test_a_supervisor_confirms_an_amount_up_to_the_limit(env: Env) -> None:
    sam = await env.user(["supervisor"])
    ticket, message, draft = await held(env)
    money = {"amount_minor": 9600, "currency": "EUR"}
    text = "We will credit EUR 96.00."
    got = await release(env, sam, ticket, draft, reply_text=text)
    (finding,) = await assert_refused(env, got, ticket, message)
    assert finding["confirmable"] == money
    # USD 2,000 are EUR 1,840.00; a person cannot confirm more
    high = {"amount_minor": 184001, "currency": "EUR"}
    text_high = "We will credit EUR 1,840.01."
    got = await release(env, sam, ticket, draft, reply_text=text_high, confirmed_amounts=[high])
    await assert_refused(env, got, ticket, message)
    got = await release(env, sam, ticket, draft, reply_text=text, confirmed_amounts=[money])
    assert got.status_code == 200, got.text
    (event,) = await events(env, ticket, EVENT_RELEASED)
    assert event["payload"]["confirmed_amounts"] == [money]
    assert event["actor"] == f"user:{sam.id}"


async def test_the_limit_is_for_the_whole_reply(env: Env) -> None:
    sam = await env.user(["supervisor"])
    ticket, message, draft = await held(env)
    first, rest, more = (
        {"amount_minor": minor, "currency": "EUR"} for minor in (100000, 84000, 84001)
    )
    # USD 2,000 are EUR 1,840.00; the same amount for two things counts twice
    for text, amounts in (
        ("We will credit EUR 1,000.00. We will also refund EUR 840.01.", [first, more]),
        ("We will credit EUR 1,000.00 for the cups and EUR 1,000.00 for the plates.", [first]),
    ):
        got = await release(env, sam, ticket, draft, reply_text=text, confirmed_amounts=amounts)
        findings = await assert_refused(env, got, ticket, message)
        assert [f.get("confirmable") for f in findings] == [None] * len(amounts)
    text = "We will credit EUR 1,000.00. We will also refund EUR 840.00."
    got = await release(env, sam, ticket, draft, reply_text=text, confirmed_amounts=[first, rest])
    assert got.status_code == 200, got.text


async def test_no_amount_is_confirmed_where_an_action_was_proposed(env: Env) -> None:
    sam = await env.user(["supervisor"])
    ticket, message, draft = await held(env)
    await insert(
        env, "ticket_events", ticket_id=ticket, type="sop.action_proposed", actor="agent",
        payload={"message_id": str(message), "action_type": "issue_credit_note"},
    )  # fmt: skip
    got = await release(
        env, sam, ticket, draft, reply_text="We will credit EUR 96.00.",
        confirmed_amounts=[{"amount_minor": 9600, "currency": "EUR"}],
    )  # fmt: skip
    (finding,) = await assert_refused(env, got, ticket, message)
    assert finding.get("confirmable") is None


async def test_the_check_reads_only_and_says_when_no_model_looked(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held(env)
    path = f"/v1/tickets/{ticket}/reply-check"
    text = "Your cups cost EUR 12.00 in our list."
    got = await env.call(lee, "POST", path, {"draft_id": str(draft), "reply_text": text})
    assert got.status_code == 200, got.text
    assert got.json()["model_check"] == "not_checked"
    findings = got.json()["findings"]
    assert {f["effect"] for f in findings} == {"warning"}
    assert "EUR 12.00" in [f["passage"] for f in findings]
    assert len(await drafts(env, message)) == 1


async def test_step_one_of_a_claim_takes_no_text(env: Env) -> None:
    sam = await env.user(["supervisor"])
    spec = Spec.credit_note_1150()
    spec = replace(spec, actions=[{**spec.actions[0], "follow_up": "money"}])
    req = await env.request(spec)
    got = await env.decide(sam, req.id, "approve", reply_text="We are sorry about the cups.")
    assert (got.status_code, got.json()["error"]) == (422, "edit_not_allowed")
    assert await env.decisions(req.id) == []


async def test_the_last_approval_takes_a_changed_reply(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req.ticket_id, req.message_id, body_text=BEFORE, status="ready")
    text = "Hello Anna, we credit EUR 1,150.00 and we are very sorry."
    got = await env.decide(sam, req.id, "approve", reply_text=text)
    assert got.status_code == 200, got.text
    old, new = await drafts(env, req.message_id)
    assert (old["status"], old["body_text"]) == ("superseded", BEFORE)
    assert (new["status"], new["body_text"]) == ("approved", text + SIGNATURE)
    (event,) = await events(env, req.ticket_id, "approval.decided")
    assert (event["actor"], event["payload"]["reply_edited"]) == (f"user:{sam.id}", True)


async def test_a_text_is_taken_with_the_last_of_two_keys_only(env: Env) -> None:
    """The gate review of M7b: a text given with the first key would outlive a lower amount."""
    sam, fei = await env.user(["supervisor"]), await env.user(["finance"])
    req = await env.request(Spec.refund_2400())
    await add_draft(env, req.ticket_id, req.message_id, body_text=BEFORE, status="ready")
    text = "We will refund EUR 2,400.00."
    got = await env.decide(sam, req.id, "approve", reply_text=text)
    assert (got.status_code, got.json()["error"]) == (422, "edit_not_allowed")
    assert await env.decisions(req.id) == []  # no key was given
    assert (await env.decide(sam, req.id, "approve")).status_code == 200
    got = await env.decide(fei, req.id, "approve", reply_text=text)
    assert (got.status_code, got.json()["status"]) == (200, "approved")
