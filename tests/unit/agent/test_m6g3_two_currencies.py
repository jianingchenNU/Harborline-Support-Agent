# ruff: noqa: E501
"""M6 gate round 3: two currencies at one amount are held in both paths (USD 960.00 and EUR 960.00
authorised), and a sentence that says no rate is held is clean next to a correct EUR amount."""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from test_m6g1_written_amounts_consumers import checks, run_checks

from fakes.lang import lang_of
from fakes.number_evidence_builders import evidence, findings, money

# --- two currencies at one amount: held in both paths, USD 960.00 and EUR 960.00 authorised ------------
TWO_CURRENCIES = [
    "We will refund USD 960.00 (CAD).",
    "We will refund 960.00 USD/CAD.",
    "We will refund EUR 960.00 (GBP).",
    "USD 960.00 (CAD)",
    "960.00 USD/CAD",
    "EUR 960.00 (GBP)",
]


def two_currency_evidence() -> Any:
    return evidence(facts=[money(96000, "USD"), money(96000, "EUR")])


@pytest.mark.parametrize("text", TWO_CURRENCIES)
def test_two_currencies_at_one_amount_are_held_by_the_api_and_the_drafter(text: str) -> None:
    service: Any = importlib.import_module("api.approvals.service")
    out: Any = importlib.import_module("guards.output")
    actions = [
        {
            "action_type": "issue_credit_note",
            "payload": {"amount": {"amount_minor": 96000, "currency": cur}},
        }
        for cur in ("USD", "EUR")
    ]
    verdicts = [
        {
            "decision": "auto_approve",
            "computed": {"eligible_amount": {"amount_minor": 96000, "currency": c}},
        }
        for c in ("USD", "EUR")
    ]
    snap = two_currency_evidence().to_json()
    api = {
        f["check"]
        for f in service.reply_text_findings(
            text, actions, language=lang_of(text), verdicts=verdicts, evidence_snapshot=snap
        )
    }
    assert api, ("the API", text)
    drafter = checks(
        run_checks(
            text,
            evidence=out.evidence_from(verdicts=verdicts),
            number_evidence=two_currency_evidence(),
        )
    )
    assert drafter & {"untraced_number", "unreadable_amount", "amount_mismatch"}, (
        "the drafter",
        text,
    )


def test_a_sentence_saying_no_rate_is_held_for_us_dollars_next_to_a_correct_eur_amount_is_clean() -> (
    None
):
    service: Any = importlib.import_module("api.approvals.service")
    out: Any = importlib.import_module("guards.output")
    text = (
        "Your balance is EUR 960.00. Our records hold no exchange rate for US dollars, "
        "so I cannot state the balance in USD here."
    )
    actions = [
        {
            "action_type": "issue_credit_note",
            "payload": {"amount": {"amount_minor": 96000, "currency": "EUR"}},
        }
    ]
    verdicts = [
        {
            "decision": "auto_approve",
            "computed": {"eligible_amount": {"amount_minor": 96000, "currency": "EUR"}},
        }
    ]
    ev = evidence(facts=[money(96000, "EUR")])
    assert findings(text, ev) == []
    got = service.reply_text_findings(
        text, actions, language=lang_of(text), verdicts=verdicts, evidence_snapshot=ev.to_json()
    )
    assert got == [], got
    drafter = checks(
        run_checks(text, evidence=out.evidence_from(verdicts=verdicts), number_evidence=ev)
    )
    assert not drafter & {"untraced_number", "unreadable_amount", "amount_mismatch"}, drafter
