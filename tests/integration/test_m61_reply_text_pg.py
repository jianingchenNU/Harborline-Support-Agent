# ruff: noqa: PT018
# ruff: noqa: PT018, F811, F401
"""M6.1 change F: an approver edits the reply text at the decision API.

Owner ruling (change F, verbatim): "Approver-edited reply text: the code checks block (422 with
the findings; nothing stored as approved); the Haiku check on a human's text is advisory (stored
and shown, not blocking); the decision event records that the text was edited and by whom."
The advisory Haiku check is the output guard of M6.2b; it is not part of this task.

Pinned here (fakes/m61_env.py has the whole list):
- the approval detail GET returns `draft_reply` (the latest non-superseded draft of the request's
  message, or null) and `photos`;
- `reply_text` on approve/edit: code checks; a failure is 422 `reply_text_rejected` with
  `findings` = [{check, detail}], nothing changed: `amount_mismatch` for a money amount that no
  APPROVED action carries (after an edit, the old amount is such an amount) and `empty_reply` for
  a blank text;
- a clean text is stored as the next draft version (status `approved`, author `user:<id>`,
  `edited_by` the user), the previous version becomes `superseded`; the `approval.decided` event
  has `reply_edited: true`; reject/takeover with a text stay 422 `edit_not_allowed`.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest

from fakes.m54b_env import Env, Req, SigningKeys, eur
from fakes.m54b_fixtures import env, signing_keys
from fakes.number_evidence_builders import stamped

pytestmark = pytest.mark.integration


def run_evidence() -> dict[str, Any]:
    """The snapshot of these drafts: the run proposed EUR 1,150.00, no approver amount (S3)."""
    from fakes.number_evidence_builders import evidence, goods, money

    return evidence(facts=[*(money(m) for m in (115000,)), goods(2)]).to_json()


CLEAN = "Hello Anna, we issue a credit note of EUR 1,150.00 for the damaged goods. Kind regards"
EDITED_CLEAN = "Hello Anna, we credit EUR 900.00 because two cartons were repairable."


async def add_draft(
    env: Env,
    req: Req,
    *,
    version: int = 1,
    body: str = "Dear buyer, ...",
    snapshot: dict[str, Any] | None = None,
    language: str = "en",
) -> Any:
    async with env.owner.begin() as c:
        from sqlalchemy import text

        await c.execute(
            text(
                "INSERT INTO app.reply_drafts (id, ticket_id, message_id, version, kind, language,"
                " subject, body_text, paragraphs, citations, commitments, status, author,"
                " evidence_snapshot)"
                " VALUES (gen_random_uuid(), :t, :m, :v, 'reply', :lang, '[HL-#1] Re: x', :b,"
                " CAST(:p AS jsonb), '[]'::jsonb, '[]'::jsonb, 'ready', 'agent',"
                " CAST(:snap AS jsonb))"
            ),
            {
                "t": req.ticket_id,
                "m": req.message_id,
                "v": version,
                "lang": language,
                "b": body,
                "p": json.dumps([{"subtask": "damage_claim", "text": body, "citations": []}]),
                "snap": json.dumps(
                    stamped(run_evidence() if snapshot is None else snapshot, req.message_id)
                ),  # a draft carries the evidence of its run, stamped with its message id
            },
        )


async def drafts(env: Env, req: Req) -> list[dict[str, Any]]:
    from sqlalchemy import text

    async with env.owner.connect() as c:
        rows = (
            (
                await c.execute(
                    text("SELECT * FROM app.reply_drafts WHERE message_id = :m ORDER BY version"),
                    {"m": req.message_id},
                )
            )
            .mappings()
            .all()
        )
    return [dict(r) for r in rows]


async def untouched(env: Env, req: Req) -> None:
    row = await env.row(req.id)
    assert (row["status"], row["revision"]) == ("awaiting_approval", 1)
    assert row["approved_actions"] is None
    assert await env.decisions(req.id) == []
    assert await env.events(req.ticket_id, "approval.decided") == []
    assert [d["version"] for d in await drafts(env, req)] == [1]
    assert (await drafts(env, req))[0]["status"] == "ready"  # nothing stored as approved
    assert env.enqueuer.resumes == []


async def test_the_approval_detail_shows_the_draft_reply_and_the_photos(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    none = (await env.call(sam, "GET", f"/v1/approvals/{req.id}")).json()
    assert none["draft_reply"] is None and none["photos"] == []
    await add_draft(env, req, body="Dear buyer, a decision is pending.")
    detail = (await env.call(sam, "GET", f"/v1/approvals/{req.id}")).json()
    draft = detail["draft_reply"]
    assert draft["version"] == 1 and draft["kind"] == "reply" and draft["language"] == "en"
    assert draft["body_text"] == "Dear buyer, a decision is pending."
    assert draft["subject"] == "[HL-#1] Re: x" and draft["status"] == "ready"
    assert detail["verdicts"][-1]["rule_ids"]  # the rule ids and the proposed actions stay
    assert detail["proposed_actions"]


async def test_a_clean_reply_text_is_stored_as_the_approved_version_by_the_approver(
    env: Env,
) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req)
    resp = await env.decide(sam, req.id, "approve", reply_text=CLEAN)
    assert resp.status_code == 200, resp.text
    first, second = await drafts(env, req)
    assert (first["version"], first["status"]) == (1, "superseded")
    assert (second["version"], second["status"], second["kind"]) == (2, "approved", "reply")
    assert second["author"] == f"user:{sam.id}" and str(second["edited_by"]) == str(sam.id)
    assert second["body_text"] == CLEAN
    (event,) = await env.events(req.ticket_id, "approval.decided")
    assert event["payload"]["reply_edited"] is True
    assert str(event["payload"]["user_id"]) == str(sam.id)  # and by whom


async def test_an_approval_without_reply_text_does_not_say_it_edited_the_reply(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req)
    assert (await env.decide(sam, req.id, "approve")).status_code == 200
    (event,) = await env.events(req.ticket_id, "approval.decided")
    assert not event["payload"].get("reply_edited")
    assert [d["version"] for d in await drafts(env, req)] == [1]


async def test_a_text_with_an_amount_nobody_approved_is_refused_with_findings(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req)
    resp = await env.decide(sam, req.id, "approve", reply_text="We refund EUR 1,500.00 to you.")
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["error"] == "reply_text_rejected"
    assert [f["check"] for f in body["findings"]] == [
        "amount_mismatch"
    ]  # A7: one number, one finding
    assert "1,500.00" in body["findings"][0]["detail"] or "150000" in body["findings"][0]["detail"]
    await untouched(env, req)


async def test_a_blank_reply_text_is_refused(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req)
    resp = await env.decide(sam, req.id, "approve", reply_text="   \n ")
    assert resp.status_code == 422 and resp.json()["error"] == "reply_text_rejected"
    assert [f["check"] for f in resp.json()["findings"]] == ["empty_reply"]
    await untouched(env, req)


async def test_after_an_edit_the_superseded_amount_in_the_reply_text_is_refused(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req)
    resp = await env.edit(sam, req, eur("900.00"), reply_text="We credit EUR 1,150.00 to you.")
    assert resp.status_code == 422 and resp.json()["error"] == "reply_text_rejected"
    assert resp.json()["findings"][0]["check"] == "amount_mismatch"
    await untouched(env, req)  # the edit itself was not applied either: one transaction


async def test_an_edit_with_a_text_that_states_the_edited_amount_is_accepted(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req)
    resp = await env.edit(sam, req, eur("900.00"), reply_text=EDITED_CLEAN)
    assert resp.status_code == 200, resp.text
    second = (await drafts(env, req))[-1]
    assert (second["status"], second["body_text"]) == ("approved", EDITED_CLEAN)
    (event,) = await env.events(req.ticket_id, "approval.decided")
    assert event["payload"]["reply_edited"] is True and event["payload"]["amount_to"]


async def test_reject_and_takeover_with_a_reply_text_stay_refused(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req)
    for decision in ("reject", "takeover"):
        resp = await env.decide(sam, req.id, decision, reply_text="Dear buyer")
        assert resp.status_code == 422 and resp.json()["error"] == "edit_not_allowed", decision
    await untouched(env, req)


async def test_the_code_checks_apply_before_any_key_is_counted_on_a_two_key_request(
    env: Env,
) -> None:
    from fakes.m54b_env import Spec, claim_facts

    fei = await env.user(["finance"])
    req = await env.request(Spec.refund_2400())
    await add_draft(env, req)
    resp = await env.decide(fei, req.id, "approve", reply_text="We refund EUR 9,999.00 now.")
    assert resp.status_code == 422 and resp.json()["error"] == "reply_text_rejected"
    assert await env.decisions(req.id) == []  # no key was given
