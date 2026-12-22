# ruff: noqa: E501, F811
"""M6 gate round 3, U9: the crash inputs of red team 3 (c3.py) while the evidence is BUILT, in the mail
and in the approver path (dev Postgres, own ids, no deletes). The run does not fail: the draft is held
with guard_failed in human_review, or the API answers 422 or 200; never a failed or repeated run.

Needs `make up` and `make migrate`. RED until the evidence builder is guarded."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from test_m6g3_evidence_snapshot_pg import CLEAN, add_draft, untouched
from test_m62b_guard_output_pg import STATUS_BODY, say, versions

from fakes.intake_env import IntakeEnv
from fakes.m54b_env import Env, SigningKeys
from fakes.m54b_fixtures import signing_keys  # noqa: F401
from fakes.m61_env import drive
from fakes.m62b_env import reset_guard
from fakes.number_evidence_builders import evidence, money

pytestmark = pytest.mark.integration
N = "9" * 4301
C3 = {
    "range end": "Please send 5 to " + N + " cartons",
    "partitive": "3 of the " + N + " cartons",
    "week": "week " + N,
    "dm": "12-" + N,
    "label": "order " + N,
    "ordinal": N + "th",
    "word range": "five to " + N + " cartons",
    "pct": N + " %",
    "eur": "EUR " + N,
    "wordchain": "twenty-" * 3000,
    "range chain": "5 to " * 5000,
    "nul": "\x00 5 cartons",
}


@pytest.fixture
async def genv(signing_keys: SigningKeys) -> AsyncIterator[Env]:
    e = Env(signing_keys)
    try:
        yield e
    finally:
        await e.close()


@pytest.mark.parametrize("name", sorted(C3))
async def test_u9_a_crash_input_in_the_mail_does_not_fail_the_run(
    intake: IntakeEnv, name: str
) -> None:
    reset_guard()
    run = await drive(
        intake, STATUS_BODY + C3[name] + "\n", answers=[say("Your order NH-4471 is on its way.")]
    )
    assert run.result is not None
    assert run.ticket.status != "failed", (name, run.ticket.status_reason)
    assert run.ticket.status_reason not in ("draft_failed", "job_failed"), name
    assert len(run.requests) <= 2, "never a repeated run"


@pytest.mark.parametrize("name", sorted(C3))
async def test_u9_a_crash_input_in_the_mail_with_a_number_in_the_draft_is_held_not_failed(
    intake: IntakeEnv, name: str
) -> None:
    reset_guard()
    run = await drive(
        intake,
        STATUS_BODY + C3[name] + "\n",
        answers=[say("We will refund EUR 5.00.")],  # I1: an in-scope number without a source
    )
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "guard_failed"), name
    assert versions(run)[-1]["status"] == "held"
    assert "send_reply" not in run.path


@pytest.mark.parametrize("name", sorted(C3))
async def test_u9_a_crash_input_in_the_approver_text_is_a_422_or_clean(
    genv: Env, name: str
) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req, evidence(facts=[money(115000)]).to_json())
    resp = await genv.decide(sam, req.id, "approve", reply_text=CLEAN + " " + C3[name])
    assert resp.status_code in (200, 422), (name, resp.status_code, resp.text[:200])
    if resp.status_code == 422:
        await untouched(genv, req)
