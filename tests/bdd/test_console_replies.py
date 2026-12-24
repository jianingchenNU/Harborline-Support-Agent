# ruff: noqa: F403, PT018
"""features/15_console_replies.feature: people finish the work in the console (M7b).

The tickets, drafts and requests are made by the real graph (`fakes.m54c_env.World`, fake models),
the people act through the API with their console session, and the jobs the API queued are run as
the queue would run them. The run of the graph and the send job share one recording mail port, so
"exactly one email" and "no email" count everything the worker sent for the ticket.

The label "made by a model" is a text of the console, not of the API: the step reads it in the
component that shows the photo. How the page renders it is tested in
apps/console/tests/approvals/view.test.tsx.
"""

from __future__ import annotations

import dataclasses
import importlib
import uuid
from pathlib import Path
from typing import Any

import httpx
from pytest_bdd import given, parsers, scenario, then, when

from agent.drafting.render import SIGNATURES
from agent.normalize.attachments import attachment_key
from fakes.attachments import fixture_bytes
from fakes.console_steps import *  # the shared steps
from fakes.console_steps import Console, sign_in
from fakes.m7b4_env import APPROVALS
from fakes.m7b6_env import ReleaseWorker, draft_row, path, query
from fakes.m54b_env import SigningKeys
from fakes.m54c_env import World
from fakes.m61_env import ScriptedReranker, kb_deps
from fakes.sop_env import SopScriptModel, classification_for

FEATURE = "15_console_replies.feature"
PHOTO = fixture_bytes("damage_photo_1.jpg")
PHOTO_COMPONENT = Path(__file__).parents[2] / "apps/console/src/components/photo.tsx"
CHANGED = "Hello Anna, your order is on its way. We are sorry that you had to ask."
CHANGED_BY_APPROVER = "Hello Anna, we credit EUR 1,150.00 and we are very sorry."
OWN = "Hello Anna, I looked into your question myself and will come back to you."


@scenario(FEATURE, "An approver sees the photo the buyer sent")
def test_an_approver_sees_the_photo() -> None: ...


@scenario(FEATURE, "A held reply is changed before it is released")
def test_a_held_reply_is_changed_before_the_release() -> None: ...


@scenario(FEATURE, "An approver changes the reply with the last approval")
def test_an_approver_changes_the_reply() -> None: ...


@scenario(FEATURE, "A promise of an amount nobody approved is refused")
def test_an_unapproved_amount_is_refused() -> None: ...


@scenario(FEATURE, "A supervisor confirms an amount in his own reply")
def test_a_supervisor_confirms_an_amount() -> None: ...


@scenario(FEATURE, "A person answers a ticket the agent declined to answer")
def test_a_person_answers_a_declined_ticket() -> None: ...


@scenario(FEATURE, "A person closes a ticket with a reason")
def test_a_person_closes_a_ticket() -> None: ...


@scenario(FEATURE, "A taken ticket stays in sight when the buyer writes again")
def test_a_taken_ticket_stays_in_sight() -> None: ...


# --- shared by the steps --------------------------------------------------------------------------
def _get(run: Any, console: Console, name: str, url: str) -> httpx.Response:
    response: httpx.Response = run(console.env.get(console.sids[name], url))
    assert response.status_code == 200, response.text
    return response


def _post(run: Any, console: Console, name: str, url: str, body: Any) -> httpx.Response:
    console.last = name
    response: httpx.Response = run(console.env.post(console.sids[name], url, json=body))
    console.response = response
    return response


def _run_queued_jobs(run: Any, console: Console) -> None:
    """The queue: one `release_reply` for every job the API asked for, each once."""
    worker = ReleaseWorker(console.env, outbound=console.port)
    console.port = worker.outbound
    for draft in console.env.enqueuer.releases:
        run(worker.run(draft))
    console.env.enqueuer.releases.clear()


def _drafts(run: Any, console: Console) -> list[dict[str, Any]]:
    sql = "SELECT * FROM app.reply_drafts WHERE ticket_id = :t ORDER BY version, created_at"
    return run(query(console.env, sql, t=console.ticket))


def _audit(run: Any, console: Console, type_: str) -> dict[str, Any]:
    """The one event of the type in the audit trail, as the console shows it."""
    items = _get(run, console, console.last, f"/v1/tickets/{console.ticket}/events").json()["items"]
    (event,) = [i for i in items if i["type"] == type_]
    return event


def _is_actor(console: Console, event: dict[str, Any], name: str) -> bool:
    actor = event["actor"]
    return (actor["type"], actor["user_id"]) == ("user", str(console.users[name].id))


async def _claim(console: Console, tmp_path: Path, signing_keys: SigningKeys, **claim: Any) -> None:
    """A buyer's claim run by the graph until it waits for the credit note's approval."""
    world = await World.open(tmp_path, signing_keys, api=console.env, autonomy_for=lambda _i: "L1")
    console.world = world
    parked = await world.park("1150.00", **claim)
    console.ids, console.ticket = parked.ids, parked.ticket_id
    console.port = parked.worker.deps.outbound
    row = await world.row(parked.approval_id)
    assert [a["action_type"] for a in row["actions"]] == ["issue_credit_note"]
    assert row["actions"][0].get("follow_up") is None  # the last approval of the claim
    assert row["approvers_required"] == ["supervisor"]
    console.approval = parked.approval_id


async def _declined(console: Console, tmp_path: Path, signing_keys: SigningKeys) -> None:
    """A question for which the agent finds nothing in the knowledge base: it writes no reply."""
    world = await World.open(tmp_path, signing_keys, api=console.env, autonomy_for=lambda _i: "L1")
    console.world = world
    body = "Hello,\n\nDo you ship to Antarctica research stations by drone?\n"
    console.ids = await world.durable.deliver_mail(body=body)
    console.ticket = uuid.UUID(console.ids["ticket_id"])
    world.tickets.append(console.ticket)
    world.messages.append(uuid.UUID(console.ids["message_id"]))
    model = SopScriptModel(
        responses=[], classification=classification_for("customs_duties_inquiry"), script=[]
    )
    worker = await world.worker("W1", model=model)
    deps = dataclasses.replace(worker.deps, **kb_deps(ScriptedReranker({"": 0.0})))
    build: Any = importlib.import_module("agent.pipeline").build_pipeline
    worker.ctx["pipeline"] = build(deps, checkpointer=worker.saver)
    assert await worker.inbound(console.ids["message_id"]) == "processed"
    (row,) = await query(
        console.env,
        "SELECT status, status_reason FROM app.tickets WHERE id = :t",
        t=console.ticket,
    )
    assert (row["status"], row["status_reason"]) == ("human_review", "no_grounding")
    console.port = deps.outbound


def _declined_and_taken(
    run: Any, console: Console, tmp_path: Path, signing_keys: SigningKeys, name: str
) -> None:
    run(_declined(console, tmp_path, signing_keys))
    assert _drafts(run, console) == [] and console.port.sent == []
    sign_in(run, console, name)  # the scenario says nothing about the sign-in
    response = _post(run, console, name, f"/v1/tickets/{console.ticket}/takeover", None)
    assert response.status_code == 200, response.text


# --- the photo ------------------------------------------------------------------------------------
@given("an approval request for a damage claim with one photo")
def _claim_with_a_photo(
    run: Any, console: Console, tmp_path: Path, signing_keys: SigningKeys
) -> None:
    damage = {"intent": "damage_claim", "claim_type": "damage"}
    run(_claim(console, tmp_path, signing_keys, photos=1, **damage))
    sql = "SELECT sha256 FROM app.attachments WHERE message_id = :m"
    (row,) = run(query(console.env, sql, m=uuid.UUID(console.ids["message_id"])))
    key = attachment_key(console.ticket, row["sha256"])
    run(console.env.store.put(key, PHOTO, content_type="image/jpeg"))


@when(parsers.parse('"{name}" opens the photo from the approval page'))
def _opens_the_photo(run: Any, console: Console, name: str) -> None:
    console.last = name
    approval = _get(run, console, name, f"{APPROVALS}/{console.approval}").json()
    (console.listed,) = approval["photos"]
    assert console.listed is not None
    url = f"/v1/tickets/{console.ticket}/attachments/{console.listed['attachment_id']}/image"
    console.response = _get(run, console, name, url)


@then("he gets the image the buyer sent")
def _the_image(console: Console) -> None:
    assert console.response is not None
    assert console.response.content == PHOTO
    assert console.response.headers["content-type"] == "image/jpeg"


@then("the description beside it is labelled as made by a model")
def _the_label(run: Any, console: Console) -> None:
    sql = "SELECT vision_summary FROM app.attachments WHERE message_id = :m"
    (row,) = run(query(console.env, sql, m=uuid.UUID(console.ids["message_id"])))
    assert console.listed is not None
    summary = console.listed["summary"]
    assert summary["description"] and summary["description"] == row["vision_summary"]["description"]
    page = PHOTO_COMPONENT.read_text(encoding="utf-8")
    label = page.index("Description made by a model")
    assert label < page.index("summary.description")


# --- a held reply is changed ----------------------------------------------------------------------
def _changes_and_releases(run: Any, console: Console, name: str, text: str) -> httpx.Response:
    console.before = run(draft_row(console.env, console.draft))
    assert text not in console.before["body_text"]
    url = path(console.ticket, console.draft, "release")
    return _post(run, console, name, url, {"reply_text": text})


@when(parsers.parse('"{name}" changes the text of the reply and releases it'))
def _changes_the_text(run: Any, console: Console, name: str) -> None:
    response = _changes_and_releases(run, console, name, CHANGED)
    assert response.status_code == 200, response.text
    _run_queued_jobs(run, console)


@when(parsers.parse('"{name}" changes the reply to "{text}" and releases it'))
def _changes_the_reply_to(run: Any, console: Console, name: str, text: str) -> None:
    _changes_and_releases(run, console, name, text)
    _run_queued_jobs(run, console)


@then("the email has the changed text")
def _mail_has_the_text(console: Console) -> None:
    (mail,) = console.port.sent
    assert mail.body_text == f"{CHANGED}\n\n--\n{SIGNATURES['en']}"  # an AI draft: still says so


@then("the text before the change is kept")
def _text_before(run: Any, console: Console) -> None:
    old = run(draft_row(console.env, console.draft))
    assert old["body_text"] == console.before["body_text"]
    assert old["status"] == "superseded"


@then(parsers.parse('the release is refused and the answer names "{amount}"'))
def _refused(console: Console, amount: str) -> None:
    assert console.response is not None
    assert console.response.status_code == 422, console.response.text
    body = console.response.json()
    assert body["error"] == "reply_text_rejected"
    assert amount in [f["passage"] for f in body["findings"] if f["effect"] == "block"]


@then("no email is sent")
def _no_mail(run: Any, console: Console) -> None:
    """Also when a job runs for the drafts of the ticket although the API queued none."""
    assert console.env.enqueuer.release_attempts == []
    worker = ReleaseWorker(console.env, outbound=console.port)
    console.port = worker.outbound
    for draft in _drafts(run, console):
        run(worker.run(draft["id"]))
    assert console.port.sent == []
    sql = "SELECT id FROM app.outbound_messages WHERE ticket_id = :t"
    assert run(query(console.env, sql, t=console.ticket)) == []


# --- the last approval ----------------------------------------------------------------------------
@given("a pending supervisor approval for the credit note of a claim")
def _pending_credit_note(
    run: Any, console: Console, tmp_path: Path, signing_keys: SigningKeys
) -> None:
    run(_claim(console, tmp_path, signing_keys))


@when(parsers.parse('"{name}" approves it with a changed reply text'))
def _approves_with_a_text(run: Any, console: Console, name: str) -> None:
    body = {"decision": "approve", "revision": 1, "reply_text": CHANGED_BY_APPROVER}
    response = _post(run, console, name, f"{APPROVALS}/{console.approval}/decision", body)
    assert response.status_code == 200, response.text


@then("the reply of the ticket has the changed text")
def _reply_has_the_text(run: Any, console: Console) -> None:
    """What the approver wrote is stored with the decision, before the agent goes on."""
    current = [d for d in _drafts(run, console) if d["status"] != "superseded"]
    assert [d["body_text"] for d in current] == [f"{CHANGED_BY_APPROVER}\n\n--\n{SIGNATURES['en']}"]


@then("the agent writes no other reply for that message")
def _no_other_reply(run: Any, console: Console) -> None:
    """The agent goes on after the approval: it books the credit note and sends this text."""
    before = [d["id"] for d in _drafts(run, console)]
    assert console.world is not None
    assert console.env.enqueuer.resumes == [console.approval]

    async def resume() -> Any:
        assert console.world is not None
        worker = await console.world.worker("W2")  # no model: a call of one fails
        assert await worker.resume(console.approval) == "processed"
        return worker.deps.outbound

    port = run(resume())
    assert [c.name for c in console.world.mcp.write_calls] == ["issue_credit_note"]
    assert [d["id"] for d in _drafts(run, console)] == before
    assert [m.body_text for m in port.sent] == [f"{CHANGED_BY_APPROVER}\n\n--\n{SIGNATURES['en']}"]


@then(parsers.parse('the audit trail names "{name}" as the author of the change'))
def _author_of_the_change(run: Any, console: Console, name: str) -> None:
    event = _audit(run, console, "approval.decided")
    assert _is_actor(console, event, name) and event["payload"]["reply_edited"] is True


# --- an own reply ---------------------------------------------------------------------------------
@given(parsers.parse('a ticket without a proposed action that "{name}" has taken'))
def _taken_without_action(
    run: Any, console: Console, tmp_path: Path, signing_keys: SigningKeys, name: str
) -> None:
    _declined_and_taken(run, console, tmp_path, signing_keys, name)
    sql = "SELECT id FROM app.ticket_events WHERE ticket_id = :t AND type = 'sop.action_proposed'"
    assert run(query(console.env, sql, t=console.ticket)) == []


@given(parsers.parse('a ticket the agent declined to answer and that "{name}" has taken'))
@given(parsers.parse('a ticket that "{name}" has taken'))
def _taken(
    run: Any, console: Console, tmp_path: Path, signing_keys: SigningKeys, name: str
) -> None:
    _declined_and_taken(run, console, tmp_path, signing_keys, name)


def _writes(run: Any, console: Console, name: str, text: str) -> None:
    url = f"/v1/tickets/{console.ticket}"
    target = _get(run, console, name, f"{url}/reply-target").json()
    console.own = {
        "reply_id": str(uuid.uuid4()),
        "message_id": target["message_id"],
        "reply_text": text,
    }
    _post(run, console, name, f"{url}/replies", console.own)


@when(parsers.parse('"{name}" sends the reply "{text}" without confirming the amount'))
def _sends_unconfirmed(run: Any, console: Console, name: str, text: str) -> None:
    _writes(run, console, name, text)


@when(parsers.parse('"{name}" confirms the amount and sends the reply'))
def _confirms(run: Any, console: Console, name: str) -> None:
    """The amount the refusal offered for a confirmation, and the same reply again."""
    assert console.response is not None
    assert console.response.status_code == 422, console.response.text
    findings = console.response.json()["findings"]
    amounts = [f["confirmable"] for f in findings if f.get("confirmable")]
    body = {**console.own, "confirmed_amounts": amounts}
    response = _post(run, console, name, f"/v1/tickets/{console.ticket}/replies", body)
    assert response.status_code == 200, response.text
    _run_queued_jobs(run, console)


@then(parsers.parse('the audit trail names "{name}" and the amount "{amount}"'))
def _amount_in_the_audit(run: Any, console: Console, name: str, amount: str) -> None:
    event = _audit(run, console, "reply.written")
    assert _is_actor(console, event, name)
    (money,) = event["payload"]["confirmed_amounts"]
    units, cents = divmod(money["amount_minor"], 100)
    assert f"{money['currency']} {units}.{cents:02d}" == amount


@when(parsers.parse('"{name}" writes a reply and sends it twice'))
def _sends_twice(run: Any, console: Console, name: str) -> None:
    _writes(run, console, name, OWN)
    first = console.response
    _post(run, console, name, f"/v1/tickets/{console.ticket}/replies", console.own)
    for response in (first, console.response):
        assert response is not None and response.status_code == 200, response
    assert [str(d) for d in console.env.enqueuer.releases] == [console.own["reply_id"]] * 2
    _run_queued_jobs(run, console)


@then("the email does not say that an AI wrote it")
def _no_ai(console: Console) -> None:
    (mail,) = console.port.sent
    assert mail.body_text == f"{OWN}\n\n--\nHarborline Customer Support"


@then(parsers.parse('the audit trail names "{name}" as the author of the reply'))
def _author_of_the_reply(run: Any, console: Console, name: str) -> None:
    event = _audit(run, console, "reply.written")
    assert _is_actor(console, event, name)
    assert event["payload"]["draft_id"] == console.own["reply_id"]


# --- closing, and a new message -------------------------------------------------------------------
@when(parsers.parse('"{name}" closes the ticket with a reason'))
def _closes(run: Any, console: Console, name: str) -> None:
    body = {"reason": "other", "text": "Solved by phone."}
    response = _post(run, console, name, f"/v1/tickets/{console.ticket}/close", body)
    assert response.status_code == 200, response.text


@then(parsers.parse('the audit trail names "{name}" and the reason'))
def _reason_in_the_audit(run: Any, console: Console, name: str) -> None:
    event = _audit(run, console, "ticket.closed")
    assert _is_actor(console, event, name)
    assert event["payload"] == {"reason": "other", "text": "Solved by phone."}


@when("the buyer writes again on the ticket")
def _writes_again(run: Any, console: Console) -> None:
    """A question the agent could answer (autonomy L1), and the worker's job for it."""

    async def write() -> None:
        world = console.world
        assert world is not None
        ids = await world.durable.deliver_mail(in_reply_to=console.ids["rfc_message_id"])
        assert ids["ticket_id"] == console.ids["ticket_id"]
        world.messages.append(uuid.UUID(ids["message_id"]))
        model = SopScriptModel(responses=[], classification=classification_for("order_status"))
        worker = await world.worker("W2", model=model, outbound=console.port)
        assert await worker.inbound(ids["message_id"]) == "processed"

    run(write())


@then(parsers.parse('"{name}" finds the ticket in the list "Mine", marked as having a new message'))
def _in_mine(run: Any, console: Console, name: str) -> None:
    items = _get(run, console, name, "/v1/tickets?queue=mine").json()["items"]
    assert [(i["id"], i["new_message"]) for i in items] == [(str(console.ticket), True)]


@then("the agent sends no reply")
def _agent_sends_nothing(run: Any, console: Console) -> None:
    assert console.port.sent == []
    assert _drafts(run, console) == []
