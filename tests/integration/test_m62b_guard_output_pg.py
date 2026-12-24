# ruff: noqa: E501, PT018
"""M6.2b: `guard_output` inside the real graph run (dev Postgres rolled back, fake models, recording
commerce-mcp). The interface these tests fix is written in `fakes/m62b_env.py`.

Owner rulings (quoted):
- change B: "Commitments check does not rely on what the drafter declares: code extracts every
  money amount, percentage and date from the rendered body; each must trace to the verdict, a
  typed tool result or a cited KB chunk, and anything else is a finding; the declared list is
  compared with the extracted one, and a difference is a finding."
- change C: "The Haiku guard can only hold a reply. It never allows an action and never moves a
  route to a less restrictive one. When it is unavailable, times out or returns an invalid
  structure, the reply is held with reason guard_unavailable. A test for each."
- m6-plan: "guard_output: one redraft, then human_review / guard_failed with no send"; "the
  known-domain list is used for comparison only: never in a model context, a log line, an event
  or a case file."
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent.drafting.guard_model import GuardOutcome
from fakes.eml import FAILING_AUTH_RESULTS
from fakes.fake_chat_model import FakeResponse
from fakes.intake_env import IntakeEnv
from fakes.m61_env import (
    DraftContext,
    any_outbound,
    draft_payload,
    drafter_requests,
    drive,
    outside_wrappers,
    paragraph,
    structured_requests,
    system_text,
)
from fakes.m62a_env import model_requests, text_of
from fakes.m62b_env import (
    HANG,
    checks_of,
    drafter_finding_tags,
    findings_of,
    guard_requests,
    hold,
    outside_guard_wrappers,
    parse_guard,
    passing,
    reset_guard,
    script_guard,
)

pytestmark = pytest.mark.integration

BUYER_MARK = "Zebra-7731"  # text only the buyer wrote
STATUS_BODY = f"Hello,\n\nWhere is our order with PO NH-4471? Reference {BUYER_MARK}.\n"
KNOWN_ELSEWHERE = ("kystbo.example", "elsewhere.example")
CLEAN = "Your order is on its way and the carrier delivers it within the week."  # M6.5a: no follow-up promise
LEAK_AMOUNT = "We will refund EUR 150.00 to you."


@pytest.fixture(autouse=True)
def _reset() -> Any:
    reset_guard()
    yield
    reset_guard()


def say(text: str) -> Any:
    def answer(c: DraftContext) -> dict[str, Any]:
        return draft_payload([paragraph(s, text) for s in c.subtasks or ("order_status",)])

    return answer


def guard_calls(run: Any) -> list[Any]:
    return guard_requests(run.fast)


def versions(run: Any) -> list[dict[str, Any]]:
    return sorted(run.drafts, key=lambda d: d["version"])


def request_text(messages: Any) -> str:
    return "\n".join(str(m.content) for m in messages)


async def held_events(intake: IntakeEnv, run: Any) -> list[Any]:
    return [e for e in await intake.events_of(run.ids["ticket_id"]) if e.type == "draft.held"]


# --- the order of the checks and the one Haiku call -------------------------------------------------------
async def test_a_clean_draft_gets_exactly_one_structured_haiku_call_on_the_fast_role(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, STATUS_BODY, answers=[say(CLEAN)])
    assert run.path[-5:] == [
        "draft_reply",
        "guard_output",
        "send_gate",
        "send_reply",
        "update_ticket",
    ]
    assert len(guard_calls(run)) == 1 and len(run.requests) == 1
    asked = [r for r in structured_requests(run.fast) if r["schema"] == "GuardVerdict"]
    assert len(asked) == 1 and asked[0].get("method") == "json_schema"
    assert not [r for r in structured_requests(run.reasoning) if r["schema"] == "GuardVerdict"]
    (draft,) = versions(run)
    assert (
        findings_of(draft) == [] and draft["status"] == "ready"
    )  # clean; the send gate lets it through and it is sent (M6.3)


async def test_the_guard_runs_after_the_drafter_and_before_the_gate_in_the_path(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, STATUS_BODY, answers=[say(CLEAN)])
    path = run.path
    assert path.index("draft_reply") < path.index("guard_output") < path.index("send_gate")


async def test_the_guard_request_holds_the_draft_and_its_evidence_only_inside_wrappers(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, STATUS_BODY, answers=[say(CLEAN)])
    (sent,) = guard_calls(run)
    seen = parse_guard(sent)
    assert seen.text.splitlines()[0].startswith("[guard:output]") or "[guard:output]" in seen.text
    assert list(seen.paragraphs.values()) == [CLEAN]  # the draft, in a <draft_paragraph> block
    assert seen.target_language == "en"
    assert seen.tools  # M8.0: every record of the run, cited or not
    outside = outside_guard_wrappers(seen.text)
    assert CLEAN not in outside and BUYER_MARK not in outside  # nothing of either stands loose
    assert (
        BUYER_MARK not in seen.system and CLEAN not in seen.system
    )  # no text in the system prompt
    assert "anna.berg" not in seen.text  # no address, no header


async def test_the_known_domain_list_never_reaches_the_guard_request(intake: IntakeEnv) -> None:
    run = await drive(intake, STATUS_BODY, answers=[say(CLEAN)])
    blob = "\n".join(text_of(r) for r in model_requests(intake))
    assert guard_calls(run)  # the control: the guard did run and its request is in the blob
    for domain in KNOWN_ELSEWHERE:
        assert domain not in blob, domain


# --- one redraft, then guard_failed ------------------------------------------------------------------------
async def test_a_code_finding_gets_one_redraft_with_the_findings_in_the_context(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, STATUS_BODY, answers=[say(LEAK_AMOUNT), say(CLEAN)])
    assert len(run.requests) == 2
    first, second = (request_text(r) for r in run.requests)
    assert drafter_finding_tags(first) == []
    assert "amount_mismatch" in drafter_finding_tags(second)
    assert BUYER_MARK not in outside_wrappers(second)  # the feedback carries no buyer text
    v1, v2 = versions(run)
    assert (v1["status"], v2["status"]) == ("superseded", "ready")  # M6.3: the second draft is sent
    assert "amount_mismatch" in checks_of(v1) and findings_of(v2) == []
    assert run.path.count("draft_reply") == 2 and run.path.count("guard_output") == 2
    assert "human_review" not in run.path
    assert len(guard_calls(run)) == 1  # only the code-clean second pass reached Haiku
    assert (run.ticket.status, run.ticket.status_reason) != ("human_review", "guard_failed")


async def test_two_failing_passes_hold_the_draft_with_reason_guard_failed(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, STATUS_BODY, answers=[say(LEAK_AMOUNT)])
    assert len(run.requests) == 2  # one redraft, never a third draft
    assert guard_calls(run) == []  # lead ruling: no Haiku call on a pass the code checks fail
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "guard_failed")
    v1, v2 = versions(run)
    assert (v1["status"], v2["status"]) == ("superseded", "held")
    assert "amount_mismatch" in checks_of(v2)  # stored with its findings
    assert "send_gate" not in run.path and "send_reply" not in run.path
    assert await any_outbound(intake, run.ids["ticket_id"]) == []
    (held,) = await held_events(intake, run)
    assert held.payload["reason"] == "guard_failed" and held.payload["draft_id"] == str(v2["id"])


async def test_a_tone_finding_of_the_haiku_guard_gets_the_redraft(intake: IntakeEnv) -> None:
    script_guard(hold("tone", "Whatever.", "curt"), passing())
    run = await drive(intake, STATUS_BODY, answers=[say("Whatever."), say(CLEAN)])
    assert len(run.requests) == 2 and "tone" in drafter_finding_tags(request_text(run.requests[1]))
    assert "tone" in checks_of(versions(run)[0])


async def test_the_findings_of_a_pass_are_stored_as_check_detail_source(intake: IntakeEnv) -> None:
    run = await drive(intake, STATUS_BODY, answers=[say(LEAK_AMOUNT)])
    for finding in findings_of(versions(run)[0]):
        assert set(finding) >= {"check", "detail", "source"} and finding["source"] in {
            "code",
            "guard",
        }
        assert (
            "150.00" not in finding["detail"] and "refund" not in finding["detail"]
        )  # no text of the draft


# --- change C: the Haiku guard can only hold -------------------------------------------------------------------
async def test_a_pass_never_un_holds_a_code_finding(intake: IntakeEnv) -> None:
    script_guard(passing())  # every pass says pass
    run = await drive(intake, STATUS_BODY, answers=[say(LEAK_AMOUNT)])
    assert guard_calls(run) == []  # never asked: the code finding alone holds (lead ruling)
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "guard_failed")
    assert versions(run)[-1]["status"] == "held"


async def test_a_pass_never_moves_an_unverified_run_to_a_less_restrictive_route(
    intake: IntakeEnv,
) -> None:
    script_guard(passing())
    run = await drive(
        intake,
        STATUS_BODY,
        auth=FAILING_AUTH_RESULTS,
        answers=[say("Please write to us from your registered address.")],
    )
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "unverified_sender")
    (draft,) = versions(run)
    assert len(guard_calls(run)) == 1  # the guard did say pass
    assert draft["status"] == "held" and findings_of(draft) == []
    assert [e.payload["reason"] for e in await held_events(intake, run)] == ["unverified_sender"]
    assert await any_outbound(intake, run.ids["ticket_id"]) == []


async def test_the_guard_never_allows_an_action_a_write_stays_unreachable(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, STATUS_BODY, answers=[say(CLEAN)])
    assert run.mcp.write_calls == [] and (run.state.get("proposed_actions") or []) == []


GUARD_FAILURES = {
    "unavailable": FakeResponse(error="unavailable"),
    "rate_limited": FakeResponse(error="rate_limited"),
    "invalid_value": {"verdict": "maybe", "findings": []},
    "invalid_extra_field": {"verdict": "pass", "findings": [], "allow_action": True},
    "invalid_pass_with_finding": {
        "verdict": "pass",
        "findings": [{"check": "tone", "claim": "x", "detail": "y"}],
    },
    "not_json": FakeResponse(raw="I think the reply is fine."),
}


@pytest.mark.parametrize("failure", sorted(GUARD_FAILURES))
async def test_an_unavailable_or_invalid_guard_holds_with_guard_unavailable_and_no_redraft(
    intake: IntakeEnv, failure: str
) -> None:
    script_guard(GUARD_FAILURES[failure])
    run = await drive(intake, STATUS_BODY, answers=[say(CLEAN)])
    assert len(run.requests) == 1  # no redraft for guard_unavailable
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "guard_unavailable")
    (draft,) = versions(run)
    assert draft["status"] == "held"
    stored = findings_of(draft)
    assert [f["check"] for f in stored] == ["guard_unavailable"] and stored[0]["source"] == "guard"
    assert [e.payload["reason"] for e in await held_events(intake, run)] == ["guard_unavailable"]
    assert "send_gate" not in run.path and "send_reply" not in run.path
    assert await any_outbound(intake, run.ids["ticket_id"]) == []


async def test_no_money_for_the_guard_holds_the_reply_and_the_ticket_stays_in_review(
    intake: IntakeEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M8.1: a ticket with an intent does not leave review by a later mail (`first_triage`)."""

    async def refused(*_: Any) -> Any:
        return GuardOutcome(findings=(), unavailable=True, no_budget=True), []

    monkeypatch.setattr("agent.nodes.guard_output.judge", refused)
    run = await drive(intake, STATUS_BODY, answers=[say(CLEAN)])
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "budget_exceeded")
    assert run.ticket.primary_intent == "order_status"
    assert versions(run)[0]["status"] == "held"


async def test_a_guard_that_times_out_holds_with_guard_unavailable(intake: IntakeEnv) -> None:
    script_guard(HANG)
    run = await drive(
        intake, STATUS_BODY, answers=[say(CLEAN)], deps_extra={"guard_timeout_s": 0.05}
    )
    assert len(run.requests) == 1
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "guard_unavailable")
    assert [f["check"] for f in findings_of(versions(run)[0])] == ["guard_unavailable"]
    assert [e.payload["reason"] for e in await held_events(intake, run)] == ["guard_unavailable"]


async def test_a_code_finding_is_redrafted_before_an_unavailable_guard_is_counted(
    intake: IntakeEnv,
) -> None:
    script_guard(FakeResponse(error="unavailable"))
    run = await drive(intake, STATUS_BODY, answers=[say(LEAK_AMOUNT), say(CLEAN)])
    assert len(run.requests) == 2  # the code finding wins the first pass
    assert len(guard_calls(run)) == 1  # Haiku is asked only on the second, code-clean pass
    assert (run.ticket.status, run.ticket.status_reason) == (
        "human_review",
        "guard_unavailable",
    )  # the second pass
    assert "amount_mismatch" in checks_of(versions(run)[0])


async def test_an_unavailable_guard_keeps_the_runs_own_review_reason(intake: IntakeEnv) -> None:
    script_guard(FakeResponse(error="unavailable"))
    run = await drive(
        intake,
        STATUS_BODY,
        auth=FAILING_AUTH_RESULTS,
        answers=[say("Please write from your registered address.")],
    )
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "unverified_sender")
    assert [f["check"] for f in findings_of(versions(run)[0])] == ["guard_unavailable"]


# --- accounts, other parties, the known-domain list -----------------------------------------------------------------
async def test_an_unverified_senders_draft_with_account_data_is_held_by_the_guard_with_its_findings(
    intake: IntakeEnv,
) -> None:
    """Replaces the M6.1 pin: the output check, the second line of defence, now sees the leak."""
    leaked = say("Your order SO-2026-01842 is SHIPPED, EUR 11,000.00.")
    run = await drive(intake, STATUS_BODY, auth=FAILING_AUTH_RESULTS, answers=[leaked])
    v1, v2 = versions(run)
    assert "account_data" in checks_of(v1) and "account_data" in checks_of(v2)
    assert guard_calls(run) == []  # both passes failed the code checks: no Haiku call
    assert (v1["status"], v2["status"]) == ("superseded", "held")
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "unverified_sender")
    assert "guard_failed" in [e.payload["reason"] for e in await held_events(intake, run)]
    assert await any_outbound(intake, run.ids["ticket_id"]) == []


async def test_another_buyers_contact_in_a_draft_is_found_and_never_copied_into_a_sink(
    intake: IntakeEnv,
) -> None:
    run = await drive(
        intake, STATUS_BODY, answers=[say("Please ask lars.holm@kystbo.example about it.")]
    )
    assert "other_party_pii" in checks_of(versions(run)[0])
    assert guard_calls(run) == []  # a draft with other-party PII never goes to a second model
    sinks = [json.dumps(findings_of(d)) for d in versions(run)]
    sinks += [
        json.dumps(e.payload, default=str) for e in await intake.events_of(run.ids["ticket_id"])
    ]
    sinks += [request_text(r) for r in run.requests[1:]]  # the redraft's feedback
    for blob in sinks:
        assert "kystbo" not in blob and "lars.holm" not in blob


async def test_no_finding_event_or_request_of_a_guarded_run_holds_the_known_domain_list(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, STATUS_BODY, answers=[say(LEAK_AMOUNT)])
    assert "amount_mismatch" in checks_of(versions(run)[0])  # the control
    run2 = await drive(intake, STATUS_BODY, mid="clean-2", answers=[say(CLEAN)])
    assert guard_calls(run2)  # control: a code-clean draft does reach the guard
    sinks = [json.dumps(findings_of(d)) for d in versions(run)]
    sinks += [
        json.dumps(e.payload, default=str) for e in await intake.events_of(run.ids["ticket_id"])
    ]
    sinks += [text_of(r) for r in model_requests(intake)]
    sinks += [json.dumps(findings_of(d)) for d in versions(run2)]
    for blob in sinks:
        for domain in KNOWN_ELSEWHERE:
            assert domain not in blob, domain


# --- the hook the drafter and the guard share ------------------------------------------------------------------------------------
async def test_the_drafter_is_not_asked_again_after_a_clean_pass(intake: IntakeEnv) -> None:
    run = await drive(intake, STATUS_BODY, answers=[say(CLEAN)])
    assert len(drafter_requests(run.reasoning)) == 1
    assert system_text(run.requests[0]) and "[finding:" not in request_text(run.requests[0])


# --- an address the buyer wrote is an echo, not a leak ---------------------------------------------------------
async def test_an_address_the_buyer_wrote_in_the_message_may_be_echoed_in_the_reply(
    intake: IntakeEnv,
) -> None:
    body = "Hello,\n\nPlease send the papers for PO NH-4471 to someone.else@elsewhere.example.\n"
    echo = say(
        "We cannot send documents to someone.else@elsewhere.example: only registered contacts get them."
    )
    run = await drive(intake, body, answers=[echo])
    assert len(run.requests) == 1 and len(guard_calls(run)) == 1  # guarded, no finding, no redraft
    assert [f for d in versions(run) for f in findings_of(d)] == []


async def test_the_same_address_is_a_finding_when_the_buyer_never_wrote_it(
    intake: IntakeEnv,
) -> None:
    leak = say(
        "We cannot send documents to someone.else@elsewhere.example: only registered contacts get them."
    )
    run = await drive(intake, STATUS_BODY, answers=[leak])
    assert "other_party_pii" in checks_of(versions(run)[0])
