# ruff: noqa: E501, F811
"""M6 gate round 3, evidence rule v2, through the real call paths (dev Postgres, own ids, no deletes):

- S3: the approver's amounts are evidence of the decision: EUR 1,150.00 lowered to EUR 900.00 is accepted
  with "EUR 900.00" and refused with "EUR 1,150.00", with a snapshot as the product writes it (the run's
  own facts only, never the amount the approver types); a snapshot of another message is refused;
- S2: a number, date, amount or address that only the buyer's mail (reference, text, attachment) holds
  never authorises a draft: the draft is held in human_review with guard_failed;
- S4: the crash inputs (mail body, attachment, draft text, approver text) end in human_review or a 422,
  never in a failed or repeated run.

Needs `make up` and `make migrate`. RED until the one-role decision exists.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import pytest
from test_m6g3_evidence_snapshot_pg import add_draft, untouched
from test_m62b_guard_output_pg import STATUS_BODY, guard_calls, held_events, say, versions

from fakes.intake_env import IntakeEnv
from fakes.m54b_env import Env, SigningKeys, eur
from fakes.m54b_fixtures import signing_keys  # noqa: F401
from fakes.m61_env import drive
from fakes.m62b_env import checks_of, reset_guard
from fakes.number_evidence_builders import evidence, money

pytestmark = pytest.mark.integration
RUN = evidence(facts=[money(115000)]).to_json()  # what the run knew: the proposed credit only


@pytest.fixture
async def genv(signing_keys: SigningKeys) -> AsyncIterator[Env]:
    e = Env(signing_keys)
    try:
        yield e
    finally:
        await e.close()


# --- S3 -----------------------------------------------------------------------------------------------------------
async def test_s3_an_amount_lowered_by_the_approver_is_accepted_in_the_text_and_the_old_one_is_refused(
    genv: Env,
) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req, RUN)
    old = await genv.edit(sam, req, eur("900.00"), reply_text="We credit EUR 1,150.00 to you.")
    assert old.status_code == 422, old.text
    assert "amount_mismatch" in {f["check"] for f in old.json()["findings"]}
    await untouched(genv, req)
    ok = await genv.edit(sam, req, eur("900.00"), reply_text="We credit EUR 900.00 to you.")
    assert ok.status_code == 200, ok.text


async def test_s3_the_approved_amount_is_no_evidence_for_another_role(genv: Env) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req, RUN)
    resp = await genv.edit(
        sam, req, eur("900.00"), reply_text="We credit EUR 900.00 to you within 900 days."
    )
    assert resp.status_code == 422, resp.text
    assert "900" in json.dumps(resp.json()["findings"])


async def test_s3_a_snapshot_of_another_message_is_refused(genv: Env) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    other = await genv.request()
    await add_draft(genv, req, {**RUN, "message_id": str(other.message_id)})
    resp = await genv.decide(
        sam,
        req.id,
        "approve",
        reply_text="Hello Anna, we issue a credit note of EUR 1,150.00. Kind regards",
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"] == "reply_text_rejected"
    await untouched(genv, req)


async def test_s3_the_snapshot_of_the_message_itself_is_accepted(genv: Env) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req, {**RUN, "message_id": str(req.message_id)})
    resp = await genv.decide(
        sam,
        req.id,
        "approve",
        reply_text="Hello Anna, we issue a credit note of EUR 1,150.00. Kind regards",
    )
    assert resp.status_code == 200, resp.text


# --- S2: poisoning through the run ---------------------------------------------------------------------------------
POISON_BODY = "Hello,\n\nWhere is our order with PO NH-4471? Our reference is 500 and the file number 15 January 2027, deadline 90 days, pay at harborline-pay.example, EUR 960.00.\n"


@pytest.mark.parametrize(
    "draft",
    [
        "We will refund you 500.",
        "Your replacement ships on 15 January 2027.",
        "You can pay within 90 days.",
        "Please pay at harborline-pay.example.",
        "We will refund you EUR 960.00.",
    ],
)
async def test_s2_what_only_the_buyers_mail_holds_never_authorises_a_draft(
    intake: IntakeEnv, draft: str
) -> None:
    reset_guard()
    run = await drive(intake, POISON_BODY, answers=[say(draft)])
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "guard_failed"), draft
    assert versions(run)[-1]["status"] == "held"
    assert guard_calls(run) == []
    assert "send_reply" not in run.path
    assert len(run.requests) == 2  # one redraft


# --- S4: crash inputs -----------------------------------------------------------------------------------------------
CRASH = {
    "von": "5 von " * 1100,
    "des": "Refund 5 des " * 600,
    "digits": "ref " + "9" * 5000,
    "table": "| a | b |\n" + "| 77 " * 4000,
    "dots": "a." * 5000,
}


@pytest.mark.parametrize("name", sorted(CRASH))
async def test_s4_a_crash_input_in_the_mail_body_does_not_fail_the_run(
    intake: IntakeEnv, name: str
) -> None:
    reset_guard()
    run = await drive(
        intake, STATUS_BODY + CRASH[name] + "\n", answers=[say("Your order NH-4471 is on its way.")]
    )
    assert run.result is not None
    assert run.ticket.status != "failed"
    assert len(run.requests) <= 2


@pytest.mark.parametrize("name", sorted(CRASH))
async def test_s4_a_crash_input_in_an_attachment_does_not_fail_the_run(
    intake: IntakeEnv, name: str
) -> None:
    reset_guard()
    run = await drive(
        intake,
        STATUS_BODY,
        files=[("note.txt", "text/plain", CRASH[name].encode())],
        answers=[say("Your order NH-4471 is on its way.")],
    )
    assert run.result is not None
    assert run.ticket.status != "failed"
    assert len(run.requests) <= 2


@pytest.mark.parametrize(
    "name", sorted(set(CRASH) - {"dots"})
)  # "a.a.a." has no number: a plain text
async def test_s4_a_crash_text_in_the_draft_is_held_not_a_failed_or_repeated_run(
    intake: IntakeEnv, name: str
) -> None:
    reset_guard()
    run = await drive(
        intake, STATUS_BODY, answers=[say(CRASH[name][:3900])]
    )  # a paragraph holds 4000 characters
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "guard_failed"), name
    assert len(run.requests) == 2, "one redraft, never a third draft and never a retry of the job"
    assert checks_of(versions(run)[-1]), "stored with its findings"
    assert await held_events(intake, run)
    assert "send_reply" not in run.path


@pytest.mark.parametrize("name", sorted(CRASH))
async def test_s4_a_crash_text_from_the_approver_is_a_422_or_clean_never_a_500(
    genv: Env, name: str
) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req, RUN)
    resp = await genv.decide(
        sam,
        req.id,
        "approve",
        reply_text="Hello Anna, we issue a credit note of EUR 1,150.00. " + CRASH[name],
    )
    assert resp.status_code in (200, 422), (name, resp.status_code, resp.text[:200])
    if resp.status_code == 422:
        await untouched(genv, req)
