# ruff: noqa: PT018, E501
"""M6.4 KB end-to-end dev round 2 (lead ruling): behaviour of the KB-only draft.

Contract (see tests/unit/agent/test_m64_kb_only_contract.py for the pure part). A run is KB-only
when `needs_kb` holds and it has no tool result, no verdict and no executed action:
- the drafter asks `with_structured_output(KbDraftOutput, method="json_schema")` on the
  reasoning role; the system message is the `draft_reply` prompt followed by the addendum
  (`draft_reply_kb_only`); the answer's `coverage` is one of answered | partly | not_covered;
- `not_covered`: review reason `no_grounding`, ticket `human_review` / `no_grounding`, NO
  `reply_drafts` row, NO outbound row, no output-guard call; ticket event `draft.not_covered`
  {message_id, coverage: "not_covered"} (actor `agent`);
- `answered` and `partly`: the normal path unchanged (draft stored, guard, send gate); `partly`
  stays on the normal send path (owner item: a reply promising a follow-up on a resolved ticket);
  the `draft.created` event payload carries `coverage`;
- any run with a tool result, a verdict or an executed action keeps `DraftOutput`, the plain
  system message and a `draft.created` payload without `coverage`.
"""

from __future__ import annotations

from typing import Any

import pytest

from fakes.fake_chat_model import FakeResponse
from fakes.intake_env import IntakeEnv
from fakes.m61_env import (
    PO,
    Drafted,
    KeywordReranker,
    any_outbound,
    draft_payload,
    drafter_requests,
    drafts_if_table,
    drive,
    ingest_kb,
    paragraph,
    system_text,
)
from fakes.m62b_env import guard_requests, reset_guard

pytestmark = pytest.mark.integration

QUESTION = "Under DAP, who pays import VAT in Germany?"
ADDENDUM_MARK = "not_covered"


def answer(
    coverage: str | None, text: str = "The buyer pays import VAT under DAP."
) -> dict[str, object]:
    out = draft_payload([paragraph("customs_duties_inquiry", text)])
    if coverage is not None:
        out["coverage"] = coverage
    return out


@pytest.fixture(autouse=True)
def _guard() -> None:
    reset_guard()


async def kb_run(env: IntakeEnv, coverage: str | None, mid: str = "kb-cov-1") -> Drafted:
    await ingest_kb(env)
    return await drive(
        env,
        QUESTION,
        intent="customs_duties_inquiry",
        kb=KeywordReranker("import vat", "dap", "duties"),
        answers=[answer(coverage)],
        mid=mid,
    )


def events_of(events: list[Any], type_: str) -> list[Any]:
    return [e for e in events if e.type == type_]


# --- what is asked ---------------------------------------------------------------------------------
async def test_a_kb_only_draft_is_asked_with_the_kb_schema_and_the_addendum(
    intake: IntakeEnv,
) -> None:
    run = await kb_run(intake, "answered")
    (request,) = drafter_requests(run.reasoning)
    assert request["schema"] == "KbDraftOutput" and request["method"] == "json_schema"
    system = system_text(run.requests[-1])
    from agent.prompt_files import load_prompt

    base, addendum = load_prompt("draft_reply"), load_prompt("draft_reply_kb_only")
    assert system.startswith(base.text) and addendum.text in system
    assert system.index(addendum.text) > system.index(base.text), "the addendum is appended"
    assert ADDENDUM_MARK in system


async def test_a_run_with_a_tool_result_never_gets_the_addendum_or_the_kb_schema(
    intake: IntakeEnv,
) -> None:
    await ingest_kb(intake)
    run = await drive(
        intake,
        f"Hello,\n\nWhere is our order with PO {PO}? And under DAP, who pays import VAT in Germany?\n",
        intent="order_status",
        secondary=(("customs_duties_inquiry", 0.8),),
        kb=KeywordReranker("import vat", "dap", "duties"),
    )
    assert run.context.tools, "the run has a tool result"
    assert run.context.kbs, "and a retrieved chunk (needs_kb holds)"
    (request,) = drafter_requests(run.reasoning)
    assert request["schema"] == "DraftOutput"
    assert ADDENDUM_MARK not in system_text(run.requests[-1])
    events = await intake.events_of(run.ids["ticket_id"])
    for e in events_of(events, "draft.created"):
        assert "coverage" not in e.payload


async def test_a_plain_order_status_run_keeps_the_plain_schema_and_system_message(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, f"Hello,\n\nWhere is our order with PO {PO}?\n")
    (request,) = drafter_requests(run.reasoning)
    assert request["schema"] == "DraftOutput"
    assert ADDENDUM_MARK not in system_text(run.requests[-1])


# --- not_covered ---------------------------------------------------------------------------------------
async def test_not_covered_goes_to_human_review_without_a_reply(intake: IntakeEnv) -> None:
    run = await kb_run(intake, "not_covered")
    tid = run.ids["ticket_id"]
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "no_grounding")
    assert run.result.review_reason == "no_grounding"
    assert await drafts_if_table(intake, tid) == [], "no reply_drafts row"
    assert await any_outbound(intake, tid) == [], "no outbound row"
    assert guard_requests(run.fast) == [] and guard_requests(run.reasoning) == [], "no guard call"
    assert "send_reply" not in run.path
    events = await intake.events_of(tid)
    (event,) = events_of(events, "draft.not_covered")
    assert event.payload["coverage"] == "not_covered"
    assert event.payload["message_id"] == str(run.ids["message_id"])
    assert events_of(events, "draft.created") == []
    assert events_of(events, "reply.sent") == []


async def test_not_covered_is_one_model_call_and_no_repair(intake: IntakeEnv) -> None:
    run = await kb_run(intake, "not_covered")
    assert len(run.requests) == 1


# --- answered and partly ----------------------------------------------------------------------------------
@pytest.mark.parametrize("coverage", ["answered", "partly"])
async def test_answered_and_partly_take_the_normal_path_and_carry_the_coverage(
    intake: IntakeEnv, coverage: str
) -> None:
    run = await kb_run(intake, coverage)
    tid = run.ids["ticket_id"]
    (draft,) = await drafts_if_table(intake, tid)
    assert draft["status"] == "ready" and draft["kind"] == "reply"
    assert (run.ticket.status, run.ticket.status_reason) != ("human_review", "no_grounding")
    assert run.result.review_reason != "no_grounding"
    assert len(guard_requests(run.fast)) >= 1, "the output guard judged the draft"
    events = await intake.events_of(tid)
    (created,) = events_of(events, "draft.created")
    assert created.payload["coverage"] == coverage
    assert events_of(events, "draft.not_covered") == []


async def test_partly_and_answered_end_the_same_way(intake: IntakeEnv) -> None:
    """`partly` stays on the normal send path (changelog item): same status, same outbound count."""
    a = await kb_run(intake, "answered", mid="cov-a")
    reset_guard()
    b = await kb_run(intake, "partly", mid="cov-b")
    assert (a.ticket.status, a.ticket.status_reason) == (b.ticket.status, b.ticket.status_reason)
    assert len(await any_outbound(intake, a.ids["ticket_id"])) == len(
        await any_outbound(intake, b.ids["ticket_id"])
    )


# --- a malformed answer ------------------------------------------------------------------------------------
async def test_a_kb_answer_without_coverage_is_one_repair_then_draft_failed(
    intake: IntakeEnv,
) -> None:
    """The fake adds `answered` only when a scripted answer says nothing; a model that answers the
    schema badly is repaired once (the existing rule), then `draft_failed` with no draft."""
    await ingest_kb(intake)
    bad = FakeResponse(
        structured={"language": "en", "paragraphs": [], "commitments": [], "coverage": "maybe"}
    )
    run = await drive(
        intake,
        QUESTION,
        intent="customs_duties_inquiry",
        kb=KeywordReranker("import vat", "dap", "duties"),
        answers=[bad],
    )
    assert run.result.review_reason == "draft_failed"
    assert await drafts_if_table(intake, run.ids["ticket_id"]) == []
