# ruff: noqa: E501, PT018
"""M6.2b gap through `guard_output` (owner ruling 2026-12-20, m6-plan.md "Owner ruling on the
M6.2b commitments check"): "an amount outside the authorised set that stands in the same sentence
as commitment wording is `amount_mismatch`, whatever else it traces to."

A real claim run whose verdict is EUR 96.00 and whose order read carries EUR 11,000.00 (the order
total) and EUR 3,300.00 (paid): promising a traced tool amount is redrafted once and, if repeated,
held; stating it as information passes.
"""

from __future__ import annotations

from typing import Any

import pytest

from fakes.intake_env import IntakeEnv
from fakes.m52b_claims_env import add_photos, arm_claim, buyer_facts, claim_script, damage_photos
from fakes.m52b_env import order_body
from fakes.m61_env import (
    DraftContext,
    commitment,
    draft_payload,
    drafting_mcp,
    drive,
    env_tmp,
    paragraph,
)
from fakes.m62b_env import checks_of, drafter_finding_tags, findings_of, guard_requests, reset_guard
from fakes.sop_env import ok_result

pytestmark = pytest.mark.integration
BODY = "Hello,\n\nThree oak side tables of PO NH-4471 arrived broken; the photos are attached.\n"


@pytest.fixture(autouse=True)
def _reset() -> Any:
    reset_guard()
    yield
    reset_guard()


def say(text: str, minor: int | None = None) -> Any:
    def answer(c: DraftContext) -> dict[str, Any]:
        declared = [commitment("credit_note", minor, "EUR")] if minor is not None else []
        return draft_payload(
            [paragraph(s, text) for s in c.subtasks or ("damage_claim",)], commitments=declared
        )

    return answer


async def claim_run(intake: IntakeEnv, *answers: Any) -> Any:
    mcp = drafting_mcp(env_tmp(intake))
    arm_claim(mcp)
    body = order_body("DELIVERED")
    body["lines"][0]["unit_price"]["amount_minor"] = 3200  # 3 x EUR 32.00 = the verdict's EUR 96.00
    mcp.override["get_order"] = lambda _i, _a: ok_result(body)

    async def photos(ids: dict[str, Any]) -> None:
        await add_photos(intake, ids["message_id"], damage_photos(2))

    return await drive(
        intake,
        BODY,
        intent="damage_claim",
        script=claim_script(),
        facts=buyer_facts(3, claim_type="damage"),
        mcp=mcp,
        after_deliver=photos,
        answers=list(answers),
    )


async def test_promising_a_tool_traced_amount_is_redrafted_and_the_authorised_promise_passes(
    intake: IntakeEnv,
) -> None:
    bad = say("We will refund EUR 11,000.00 for the order.")
    good = say(
        "Your order total was EUR 11,000.00. We will issue a credit note of EUR 96.00.", 9600
    )
    run = await claim_run(intake, bad, good)
    assert '"amount_minor": 1100000' in "\n".join(
        str(m.content) for m in run.requests[0]
    )  # it traces to the order read
    assert len(run.requests) == 2
    v1, v2 = sorted(run.drafts, key=lambda d: d["version"])
    assert "amount_mismatch" in checks_of(v1) and findings_of(v2) == []
    assert "amount_mismatch" in drafter_finding_tags(
        "\n".join(str(m.content) for m in run.requests[1])
    )
    assert len(guard_requests(run.fast)) == 1  # only the code-clean second pass reached Haiku


async def test_repeating_the_promise_holds_the_draft_without_a_haiku_call(
    intake: IntakeEnv,
) -> None:
    run = await claim_run(intake, say("We will refund EUR 3,300.00 that you paid."))
    assert run.ticket.status == "awaiting_approval"  # the claim still goes to its approver
    assert max(run.drafts, key=lambda d: d["version"])["status"] == "held"
    assert guard_requests(run.fast) == []


async def test_the_total_as_information_next_to_the_authorised_credit_passes(
    intake: IntakeEnv,
) -> None:
    ok = say(
        "Your order total is EUR 11,000.00 and you paid EUR 3,300.00. We will issue a credit note of EUR 96.00.",
        9600,
    )
    run = await claim_run(intake, ok)
    assert len(run.requests) == 1 and [f for d in run.drafts for f in findings_of(d)] == []
