# ruff: noqa: F811, F401, PT018
"""M6.5: an executed action is a citable fact, end to end (the demo's second defect).

Claim, approval, credit note executed, the final draft cites `executed:issue_credit_note`. A guard
fake holds ("grounding") when the executed block is not in what the guard was shown and passes
when it is: the reply is sent and the ticket is resolved. With nothing executed (a plain status
mail) the same citation is unknown: repair, then a code finding, as before, and no executed block
reaches the drafter or the guard.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

import pytest
from test_m65_handoff_pending_approval_pg import (  # type: ignore[import-not-found]
    approve_and_resume,
    assert_parked_untouched,
    handoff_effects,
    outbound,
    pending_draft,
    start,
    world,
)

from fakes.intake_env import IntakeEnv
from fakes.m54b_fixtures import signing_keys
from fakes.m61_env import DraftContext, commitment, draft_payload, drive, paragraph
from fakes.m62b_env import GuardContext, guard_requests, hold, passing, reset_guard, script_guard

pytestmark = pytest.mark.integration
EXECUTED = "executed:issue_credit_note"


@pytest.fixture(autouse=True)
def _guard() -> Any:
    reset_guard()
    yield
    reset_guard()


def cited_final(ctx: DraftContext) -> dict[str, Any]:
    block = ctx.text.split("[executed:", 1)[1] if ctx.executed else ""
    found = re.search(r"amount_minor\W+(\d+)", block)
    minor = int(found.group(1)) if found else None
    shown = f"EUR {minor // 100:,}.{minor % 100:02d}" if minor is not None else "EUR ?"
    return draft_payload(
        [
            paragraph(
                s, f"We have issued a credit note of {shown} for the damaged goods.", EXECUTED
            )
            for s in ctx.subtasks or ("damage_claim",)
        ],
        commitments=[commitment("credit_note", minor, "EUR")] if minor is not None else [],
    )


def holds_without_the_block(seen: GuardContext) -> dict[str, Any]:
    """What the real guard does with a cited fact it was not shown: it cannot ground the claim."""
    claimed = "We have issued a credit note" in seen.text
    if claimed and "[executed:issue_credit_note]" not in seen.text:
        return hold("grounding", "We have issued a credit note", "no evidence for the claim")
    return passing()


async def test_a_reply_citing_the_executed_action_is_grounded_sent_and_resolved(world: Any) -> None:
    script_guard(holds_without_the_block)
    ids, _w, got = await start(world, pending_draft(None))
    approval_id = await assert_parked_untouched(world, ids, got)
    result, resumer = await approve_and_resume(world, approval_id, cited_final)
    assert result == "processed", result
    ticket = await world.durable.ticket(str(ids["ticket_id"]))
    assert (ticket.status, ticket.status_reason) == (
        "resolved",
        None,
    ) or ticket.status == "resolved", (
        ticket.status,
        ticket.status_reason,
    )
    assert await outbound(world, ids["ticket_id"]) == 1, "the reply is sent"
    shown = [
        m
        for req in guard_requests(resumer.model)
        for m in req
        if m.type == "human" and "[executed:issue_credit_note]" in str(m.content)
    ]
    assert shown, "the guard was given the executed action"
    for message in shown:
        lines = str(message.content).splitlines()
        assert "[executed:issue_credit_note]" in lines
        assert (
            '"action_type": "issue_credit_note"'
            in lines[lines.index("[executed:issue_credit_note]") + 1]
        )
    drafter = [
        str(m.content) for req in _drafter_requests(resumer) for m in req if m.type == "human"
    ]
    assert drafter and all(EXECUTED.replace("executed:", "[executed:") + "]" in d for d in drafter)


def _drafter_requests(worker: Any) -> list[Any]:
    from fakes.m61_env import draft_requests

    return draft_requests(worker.model)


async def test_the_executed_amount_the_drafter_got_is_the_amount_the_guard_is_shown(
    world: Any,
) -> None:
    ids, _w, got = await start(world, pending_draft(None))
    approval_id = await assert_parked_untouched(world, ids, got)
    _result, resumer = await approve_and_resume(world, approval_id, cited_final)
    texts = [
        str(m.content) for req in guard_requests(resumer.model) for m in req if m.type == "human"
    ]
    block = re.compile(r"\[executed:issue_credit_note\]\n(\{.*\})")
    drafter_json = {
        g
        for d in (
            str(m.content) for req in _drafter_requests(resumer) for m in req if m.type == "human"
        )
        for g in block.findall(d)
    }
    guard_json = {g for t in texts for g in block.findall(t)}
    assert drafter_json and guard_json <= drafter_json


async def test_with_nothing_executed_the_same_citation_is_unknown_and_no_executed_block_exists(
    intake: IntakeEnv,
) -> None:
    script_guard(passing())
    bad = draft_payload([paragraph("order_status", "Your order is in production.", EXECUTED)])
    good = draft_payload([paragraph("order_status", "Your order is in production.")])
    from fakes.m61_env import PO, human_text

    run = await drive(intake, f"Hello,\n\nWhere is order {PO}?\n", answers=[bad, good])
    assert len(run.requests) == 2, "the unknown id is repaired once, as for any unknown id"
    assert EXECUTED in human_text(run.requests[1]), (
        "the repair names the id that is not in the context"
    )
    for request in run.requests:
        assert "[executed:" not in human_text(request)
    for request in guard_requests(run.fast):
        assert "[executed:" not in human_text(request)
