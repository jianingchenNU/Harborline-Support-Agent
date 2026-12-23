"""M6 gate round 3: the evidence rule in its consumers.

- the drafter's `code_findings` takes the run's `number_evidence` and reports `untraced_number`;
- the approver's `reply_text_findings` takes the stored snapshot (`evidence_snapshot`), judges the
  same way, and fails closed with a message when there is none (E7, R4);
- R5: `account_data_findings` for an unverified sender is not loosened by evidence;
- R6: only the model-written paragraphs are checked, not the signature, the decline sentence or the
  English offer.
"""

from __future__ import annotations

import importlib
import json
from typing import Any

import pytest
from test_m6g1_written_amounts_consumers import checks, run_checks

from fakes.lang import lang_of
from fakes.number_evidence_builders import CODE, damaged, date, evidence, goods, money

MONEY = [
    {
        "action_type": "issue_credit_note",
        "payload": {"amount": {"amount_minor": 96000, "currency": "EUR"}},
    }
]
VERDICTS = [
    {
        "decision": "auto_approve",
        "computed": {"eligible_amount": {"amount_minor": 96000, "currency": "EUR"}},
    }
]


def api(text: str, snapshot: Any, **kw: Any) -> list[dict[str, str]]:
    service: Any = importlib.import_module("api.approvals.service")
    return service.reply_text_findings(
        text, MONEY, language=lang_of(text), verdicts=VERDICTS, evidence_snapshot=snapshot, **kw
    )


def drafter(body: str, ev: Any, **kw: Any) -> Any:
    return run_checks(body, number_evidence=ev, **kw)


def test_the_drafter_reports_untraced_number_for_a_value_the_evidence_lacks() -> None:
    body = "We will refund EUR 960.00 for the 14 damaged cartons."
    # b5 (lead 2026-12-22): the real name of the finding the drafter reports here
    assert "amount_mismatch" in checks(drafter(body, evidence(facts=[money(96000), goods(3)])))
    assert CODE not in checks(drafter(body, evidence(facts=[money(96000), goods(14)])))


def test_a_traced_body_gets_no_number_finding_in_the_drafter() -> None:
    body = "We will refund EUR 960.00 for the 3 damaged cartons."
    assert CODE not in checks(drafter(body, evidence(facts=[money(96000), damaged(3)])))


def test_the_approver_text_is_judged_by_the_snapshot_the_draft_was_written_with() -> None:
    snap = evidence(facts=[money(96000), goods(12), date("2027-01-15")]).to_json()
    ok = "We will refund EUR 960.00 for the 12 cartons; delivery is on 15.01.2027."
    bad = "We will refund EUR 960.00 for the 14 cartons; delivery is on 16.01.2027."
    assert CODE not in {f["check"] for f in api(ok, snap)}
    assert "untraced_commitment" in {f["check"] for f in api(bad, snap)}  # b5: the real name


def test_the_approver_edit_of_a_quantity_is_printed_not_pinned() -> None:
    """OUTSIDE THE SCOPE (owner ruling 2026-12-22, b4): a quantity needs no evidence; printed."""
    snap = evidence(facts=[money(96000)]).to_json()
    print("quantity edit:", api("We will refund EUR 960.00 for 14 cartons.", snap))


@pytest.mark.parametrize("snapshot", [None])
def test_a_draft_without_a_snapshot_fails_closed_and_says_the_evidence_of_the_run_is_missing(
    snapshot: Any,
) -> None:
    out = api("We will refund EUR 960.00 for your claim.", snapshot)
    assert out, "no snapshot: the number check cannot pass"
    text = json.dumps(out).lower()
    assert "evidence" in text
    assert "not available" in text or "unavailable" in text or "missing" in text
    assert CODE in {f["check"] for f in out} or "evidence_unavailable" in {f["check"] for f in out}


def test_a_text_with_no_number_needs_no_snapshot() -> None:
    """Fail closed means: no number can be approved without evidence. A text with no number has
    nothing to trace."""
    out = api("Thank you for your message, we are looking into it.", None)
    assert not [f for f in out if f["check"] in {CODE, "evidence_unavailable"}]


def test_a_snapshot_that_is_not_valid_fails_closed_too() -> None:
    text = "We will refund EUR 960.00 for your claim."
    control = api(text, evidence(facts=[money(96000)]).to_json())
    assert control == [], "the control: the same text with a valid snapshot has no finding"
    out = api(text, {"version": 99, "garbage": True})
    assert out
    assert "evidence" in json.dumps(out).lower(), "caused by the snapshot, not by another check"


def test_the_other_checks_of_the_approver_text_are_unchanged_by_the_snapshot() -> None:
    snap = evidence(facts=[money(96000)]).to_json()
    got = {f["check"] for f in api("We will refund EUR 123.00.", snap)}
    assert "amount_mismatch" in got


def test_r5_the_unverified_sender_rule_is_not_loosened_by_evidence() -> None:
    ev = evidence(facts=[money(96000)])
    got = checks(drafter("The amount is EUR 960.00.", ev, restricted=True))
    assert "account_data" in got


def test_r5_a_restricted_reply_with_a_traced_number_that_is_no_account_datum_is_not_flagged() -> (
    None
):
    # CHANGED back (owner ruling 2026-12-22, L8): U12 goes with the quantity rule; the sentence
    # with the goods quantity is clean again, as before gate round 3
    ev = evidence(facts=[goods(3)])
    assert "account_data" not in checks(
        drafter("Please send photos of the 3 cartons within the week.", ev, restricted=True)
    )


def test_r6_code_written_sentences_are_not_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    render = importlib.import_module("agent.drafting.render")
    models = importlib.import_module("agent.drafting.models")
    monkeypatch.setitem(
        render.SIGNATURES,
        "en",
        render.SIGNATURES["en"] + "\nOpen 24/7, call +49 40 1234567 or 0800 5551234.",
    )
    out = models.DraftOutput(
        language="en",
        paragraphs=[
            models.Paragraph(
                subtask="order_status",
                text="Your order is on its way.",
                citations=["tool:s0-c0"],
                decline=None,
            )
        ],
        commitments=[],
        handoff=None,
    )
    rendered = render.render_reply(
        out, ticket_ref="HL-1", original_subject="Where is my order"
    ).body_text
    assert "1234567" in rendered
    got = checks(run_checks(rendered, output=out, number_evidence=evidence()))
    assert CODE not in got


def test_r6_the_decline_sentence_is_not_checked() -> None:
    decline = importlib.import_module("agent.drafting.decline")
    models = importlib.import_module("agent.drafting.models")
    out = models.DraftOutput(
        language="en",
        paragraphs=[
            models.Paragraph(
                subtask="order_status", text="x", citations=[], decline="internal_data"
            )
        ],
        commitments=[],
        handoff=None,
    )
    out = decline.apply_declines(out)
    body = out.paragraphs[0].text
    assert body == decline.decline_sentence("en")
    assert CODE not in checks(run_checks(body, output=out, number_evidence=evidence()))


def test_r6_a_phone_number_in_a_model_written_paragraph_is_a_printed_limit() -> None:
    """LISTED FALSE HOLD / LIMIT (lead 2026-12-22, b4, M4): printed, not pinned."""
    print("phone:", checks(drafter("Call us on 0800 5551234 for the 14 cartons.", evidence())))
