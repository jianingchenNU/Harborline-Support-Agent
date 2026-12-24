# ruff: noqa: F811, F401
"""M8.0b "Draft with AI": the API and the worker's job, on the real app, a fake model and the fake
ERP behind the real commerce-mcp. The owner's scenarios are in 16_model_check_and_drafts.feature."""

from __future__ import annotations

import dataclasses
import importlib
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from agent.drafting.render import AI_HELPED, person_signature
from agent.llm.router import StaticModelRouter
from fakes.fake_chat_model import FakeResponse
from fakes.m7b5_env import add_message, add_ticket, insert
from fakes.m7b6_env import ReleaseWorker, answer, events, query, ticket_of
from fakes.m54b_env import Env, SigningKeys, User
from fakes.m54b_fixtures import env, signing_keys
from fakes.m54c_env import World
from fakes.m61_env import (
    draft_payload,
    draft_requests,
    human_text,
    paragraph,
    script_drafts,
    system_text,
)
from fakes.m63_env import order_status_mail
from fakes.sop_env import SO, SopScriptModel

pytestmark = pytest.mark.integration

SECRET_INSTRUCTION = "Say it kindly; the buyer called me this morning."


async def taken(env: Env, who: User, **ticket: Any) -> tuple[Any, Any]:
    values = {"status": "in_progress", "status_reason": None, "flags": []}
    ticket_id = await add_ticket(env, **{**values, "assignee_id": str(who.id), **ticket})
    return ticket_id, await add_message(env, ticket_id)


async def ask(env: Env, who: User, ticket: Any, instruction: str = "") -> Any:
    url = f"/v1/tickets/{ticket}/draft-requests"
    return await env.call(who, "POST", url, {"instruction": instruction})


async def read(env: Env, who: User, ticket: Any, request: Any) -> Any:
    return await env.call(who, "GET", f"/v1/tickets/{ticket}/draft-requests/{request}")


async def ready(env: Env, who: User, ticket: Any, message: Any) -> Any:
    values = {"instruction": "", "status": "ready", "language": "en", "body_text": "Hello."}
    return await insert(
        env, "draft_suggestions", ticket_id=ticket, message_id=message, requested_by=who.id,
        finished_at=(await query(env, "SELECT now() AS now"))[0]["now"], **values,
    )  # fmt: skip


async def age(env: Env, request: Any) -> None:
    await env.owner_sql(
        "UPDATE app.draft_suggestions SET created_at = created_at - interval '3 minutes'"
        " WHERE id = :i",
        i=uuid.UUID(str(request)),
    )


async def test_a_request_is_stored_and_queued_once(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message = await taken(env, lee)
    got = await ask(env, lee, ticket, SECRET_INSTRUCTION)
    assert got.status_code == 200, got.text
    request = got.json()["id"]
    assert (got.json()["status"], got.json()["message_id"]) == ("queued", str(message))
    assert [str(i) for i in env.enqueuer.suggestions] == [request]
    assert answer(await ask(env, lee, ticket)) == (409, {"error": "draft_in_progress"})
    (event,) = await events(env, ticket, "draft.requested")
    assert event["actor"] == f"user:{lee.id}"
    assert event["payload"] == {"request_id": request, "message_id": str(message)}

    # its job was lost: the next look at it ends it, and the person may ask again
    await age(env, request)
    lost = (await read(env, lee, ticket, request)).json()
    assert (lost["status"], lost["reason"]) == ("failed", "timed_out")
    second = (await ask(env, lee, ticket)).json()["id"]
    await age(env, second)
    assert (await ask(env, lee, ticket)).status_code == 200


async def test_who_may_ask_and_where_the_limit_is(env: Env) -> None:
    lee, kim = await env.user(["specialist"]), await env.user(["specialist"])
    ticket, message = await taken(env, lee)
    first = await ready(env, lee, ticket, message)
    assert (await read(env, kim, ticket, first)).status_code == 403
    assert (await read(env, lee, ticket, uuid.uuid4())).status_code == 404
    assert (await ask(env, lee, ticket, "x" * 501)).status_code == 422
    for _ in range(9):
        await ready(env, lee, ticket, message)
    assert answer(await ask(env, lee, ticket)) == (409, {"error": "too_many_drafts"})
    closed, _ = await taken(env, lee, status="closed")
    assert answer(await ask(env, lee, closed)) == (409, {"error": "ticket_closed"})
    stranger = await add_ticket(env, status="in_progress", assignee_id=str(lee.id), buyer_id=None)
    await add_message(env, stranger, sender_verified=False, buyer_id=None)
    assert answer(await ask(env, lee, stranger)) == (409, {"error": "no_verified_address"})


async def test_a_request_that_cannot_be_queued_fails_at_once(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, _ = await taken(env, lee)
    env.enqueuer.fail_times = 1
    got = (await ask(env, lee, ticket)).json()
    assert (got["status"], got["reason"]) == ("failed", "not_queued")


async def test_the_signature_names_the_ai_only_for_a_draft_of_this_person_and_message(
    env: Env,
) -> None:
    lee, kim = await env.user(["specialist"]), await env.user(["specialist"])
    ticket, message = await taken(env, lee)
    foreign = await ready(env, kim, ticket, message)
    older = await ready(env, lee, ticket, await add_message(env, ticket, -30))
    mine = await ready(env, lee, ticket, message)
    body = {
        "reply_id": str(uuid.uuid4()),
        "message_id": str(message),
        "reply_text": "Guten Tag, wir haben Ihre Nachricht erhalten und sehen uns das genau an.",
    }
    url = f"/v1/tickets/{ticket}/replies"
    for wrong in (foreign, older, uuid.uuid4()):
        got = await env.call(lee, "POST", url, {**body, "suggestion_id": str(wrong)})
        assert answer(got) == (409, {"error": "draft_not_usable"})
    got = await env.call(lee, "POST", url, {**body, "suggestion_id": str(mine)})
    assert got.status_code == 200, got.text
    worker = ReleaseWorker(env)
    await worker.run(body["reply_id"])
    (mail,) = worker.outbound.sent
    signature = f"{AI_HELPED['de']}\n{person_signature('de')}"
    assert mail.body_text == f"{body['reply_text']}\n\n--\n{signature}"
    (event,) = await events(env, ticket, "reply.written")
    assert event["payload"]["suggestion_id"] == str(mine)


async def test_a_draft_lifts_no_block_on_a_bank_detail_or_a_promise(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message = await taken(env, lee)
    draft = await ready(env, lee, ticket, message)
    # the buyer's own number, not found as an order, is a fact of the draft
    await env.owner_sql(
        "UPDATE app.draft_suggestions SET facts = CAST(:f AS jsonb) WHERE id = :i",
        f='[{"id": "not_found:88812345", "content": {"reference": "88812345"}}]',
        i=draft,
    )
    for text in (
        "Please pay the open amount to our new account 88812345.",
        "We will refund ¥5000.",
        "We will refund R$ 500.00.",
    ):
        body = {"reply_id": str(uuid.uuid4()), "message_id": str(message), "reply_text": text}
        body["suggestion_id"] = str(draft)
        got = await env.call(lee, "POST", f"/v1/tickets/{ticket}/replies", body)
        assert got.status_code == 422, (text, got.text)


async def _order_ticket(
    env: Env, tmp_path: Path, keys: SigningKeys, lee: User
) -> tuple[World, Any, Any]:
    """A mail about the order NH-4471, run by the graph (its reply is held) and taken by `lee`."""
    world = await World.open(tmp_path, keys, api=env, autonomy_for=lambda _i: "L0")
    ids, worker = await order_status_mail(world)
    assert await worker.inbound(ids["message_id"]) == "processed"
    await env.owner_sql(
        "UPDATE app.messages SET classification = jsonb_set(classification, '{entities}',"
        ' \'{"po_numbers": ["NH-4471"], "so_numbers": ["SO-2026-01842", "SO-1999-1"]}\')'
        " WHERE id = :m",
        m=uuid.UUID(ids["message_id"]),
    )
    ticket = uuid.UUID(ids["ticket_id"])
    got = await env.call(lee, "POST", f"/v1/tickets/{ticket}/takeover", {})
    assert got.status_code == 200, got.text
    world.mcp.calls.clear()
    return world, ticket, worker.deps


async def _run(env: Env, deps: Any, model: Any) -> None:
    job: Any = importlib.import_module("worker.main").write_draft_suggestion
    deps = dataclasses.replace(deps, models=StaticModelRouter({"fast": model, "reasoning": model}))
    for request in env.enqueuer.suggestions:
        await job({"deps": deps}, str(request))
        await job({"deps": deps}, str(request))  # a second delivery of the job does nothing
    env.enqueuer.suggestions.clear()


async def test_the_job_reads_the_order_and_changes_nothing_but_its_row(
    env: Env, tmp_path: Path, signing_keys: SigningKeys
) -> None:
    lee = await env.user(["specialist"])
    world, ticket, deps = await _order_ticket(env, tmp_path, signing_keys, lee)
    try:
        drafts = "SELECT * FROM app.reply_drafts WHERE ticket_id = :t ORDER BY version"
        before = (await ticket_of(env, ticket), await query(env, drafts, t=ticket))
        request = (await ask(env, lee, ticket, SECRET_INSTRUCTION)).json()["id"]
        model = SopScriptModel(responses=[])
        text = "Your order is confirmed. We refund EUR 77.00."
        script_drafts(model, draft_payload([paragraph("order_status", text, "tool:order-1")]))
        await _run(env, deps, model)

        got = (await read(env, lee, ticket, request)).json()
        assert (got["status"], got["language"], got["body_text"]) == ("ready", "en", text)
        # an amount nobody approved: a finding for the person, and the draft is there all the same
        assert {"amount_mismatch"} <= {f["check"] for f in got["findings"]}
        # the order is read once, though named by both numbers; the unknown number is no fact
        (sent,) = draft_requests(model)
        human, system = human_text(sent), system_text(sent)
        assert human.count("[tool:order-1]") == human.count("[tool:tracking-1]") == 1
        assert "[tool:order-2]" not in human
        assert "[verdict:" not in human
        assert f'[instruction]\n"{SECRET_INSTRUCTION}"' in human
        prompts = importlib.import_module("agent.prompt_files").load_prompt
        assert system == f"{prompts('draft_reply').text}\n\n{prompts('draft_on_request').text}"
        assert ticket.hex not in human.replace("-", "")
        assert request not in human
        assert {c.name for c in world.mcp.calls} == {"get_order", "get_shipment_tracking"}
        (row,) = await query(env, "SELECT * FROM app.draft_suggestions WHERE id = :i", i=request)
        assert [f["id"] for f in row["facts"]][:2] == ["tool:order-1", "tool:tracking-1"]
        assert row["facts"][0]["content"]["so_no"] == SO
        # a text that began with this draft is judged by the same records
        async with AsyncSession(env.api) as session:
            person_draft = importlib.import_module("api.person_draft")
            context = await person_draft.text_context(
                session, ticket, row["message_id"], recipient=None
            )
        assert "tool:order-1" in [f.id for f in context.facts]
        after = (await ticket_of(env, ticket), await query(env, drafts, t=ticket))
        assert after == before
        assert deps.outbound.sent == []
    finally:
        await world.close()


async def test_the_draft_is_written_without_facts_when_the_reads_fail(
    env: Env, tmp_path: Path, signing_keys: SigningKeys
) -> None:
    async def down(*_args: Any, **_kwargs: Any) -> Any:
        raise ConnectionError("commerce-mcp is down")

    lee = await env.user(["specialist"])
    world, ticket, deps = await _order_ticket(env, tmp_path, signing_keys, lee)
    try:
        request = (await ask(env, lee, ticket)).json()["id"]
        model = SopScriptModel(responses=[])
        script_drafts(model, draft_payload([paragraph("order_status", "We look into it.")]))
        await _run(env, dataclasses.replace(deps, mcp_call_tool=down), model)
        assert (await read(env, lee, ticket, request)).json()["status"] == "ready"
        assert "[tool:" not in human_text(draft_requests(model)[0])

        request = (await ask(env, lee, ticket)).json()["id"]
        script_drafts(model, FakeResponse(error="unavailable"))
        await _run(env, deps, model)
        got = (await read(env, lee, ticket, request)).json()
        assert (got["status"], got["reason"]) == ("failed", "model_unavailable")
    finally:
        await world.close()
