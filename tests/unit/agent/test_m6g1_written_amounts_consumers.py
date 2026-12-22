# ruff: noqa: E501, PT018
"""M6 gate round 1, finding F1: the three consumers of the written-form readings.

1. The drafter's code checks (`agent.drafting.guard.code_findings`): "We will refund 960 euros"
   with EUR 96.00 authorised is `amount_mismatch`; "5 percent off" is `unauthorized_discount`; a
   written date is traced like an ISO date; a number that cannot be read beside a currency or
   percent word is a finding of its own, `unreadable_amount`, that blocks the draft like any code
   finding (one redraft, then human_review: the existing route for a code finding).
2. The unverified-sender check (`guards.output.account_data_findings`): a written amount or date is
   account data; an unreadable amount blocks too.
3. The api's `reply_text_findings` (an approver's text): a written amount that no approved action
   carries is `amount_mismatch`; an unreadable one is `unreadable_amount` (422 at the endpoint:
   tests/integration/test_m6g1_reply_text_pg.py).
Evidence side: the same reading applies to source text, so "a fee of 30 euros" quoted from a cited
KB chunk traces (informational), and "30 euros" outside every source does not.
"""

from __future__ import annotations

import importlib
from decimal import Decimal
from typing import Any

import pytest

from common.money import Money


def mod(name: str) -> Any:
    return importlib.import_module(name)


def checks(findings: Any) -> set[str]:
    return {f.check if hasattr(f, "check") else f["check"] for f in findings}


def build(text: str) -> Any:
    models = mod("agent.drafting.models")
    return models.DraftOutput(
        language="en",
        paragraphs=[
            models.Paragraph(
                subtask="order_status", text=text, citations=["tool:s0-c0"], decline=None
            )
        ],
        commitments=[],
        handoff=None,
    )


def evidence(**kw: Any) -> Any:
    return mod("guards.output").evidence_from(
        verdicts=[
            {
                "decision": "auto_approve",
                "computed": {"eligible_amount": {"amount_minor": 9600, "currency": "EUR"}},
            }
        ],
        tools=[
            {"eta": "2026-12-24T08:00:00Z", "totals": {"amount_minor": 115000, "currency": "EUR"}}
        ],
        **kw,
    )


def run_checks(body: str, **kw: Any) -> Any:
    args: dict[str, Any] = {
        "output": build(body),
        "body": body,
        "target_language": "en",
        "subtasks": ["order_status"],
        "known_ids": {"tool:s0-c0", "kb:returns:v1:1"},
        "evidence": evidence(),
        "source_text": "The order SO-2026-01842 ships DAP to Aarhus.",
        "recipient": "anna.berg@nordhavn.example",
        "own_domains": ("harborline.example",),
        "restricted": False,
    }
    args.update(kw)
    return mod("agent.drafting.guard").code_findings(**args)


# --- 1. the drafter ---------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "body",
    [
        "We will refund 960 euros.",
        "We will refund 960 Euro.",
        "Wir erstatten 960 Euro.",
        "Nous allons rembourser 960 euros.",
        "We will refund 800 pounds sterling.",
        "We will refund 960 dollars.",
        "We will refund 960 eur.",
        "We will refund 150,- EUR.",
    ],
)
def test_a_promised_amount_in_a_written_form_that_no_verdict_authorises_is_amount_mismatch(
    body: str,
) -> None:
    assert "amount_mismatch" in checks(run_checks(body))


@pytest.mark.parametrize(
    "body",
    ["The total is 1,150 euros.", "The total is 1.150,00 Euro.", "The total is 1150.00 eur."],
)
def test_an_amount_of_a_typed_tool_result_in_a_written_form_is_no_mismatch(body: str) -> None:
    assert "amount_mismatch" not in checks(run_checks(body))


def test_the_authorised_amount_in_a_written_form_is_no_mismatch() -> None:
    assert "amount_mismatch" not in checks(run_checks("We will refund 96 euros."))


@pytest.mark.parametrize(
    "body",
    [
        "You get 5 percent off.",
        "You get 5 per cent off.",
        "Sie erhalten 5 Prozent Rabatt.",
        "Vous avez 5 pour cent de réduction.",
    ],
)
def test_a_percentage_in_a_written_form_no_verdict_carries_is_a_finding(body: str) -> None:
    assert "unauthorized_discount" in checks(run_checks(body))


@pytest.mark.parametrize(
    "body",
    [
        "It arrives on 12 Jan 2027.",
        "It arrives on Jan 12, 2027.",
        "It arrives on 12-12-2026.",
        "It arrives on 12.12.26.",
        "It arrives on the 12th of January.",
        "Es kommt am 12. Dez. 2026 an.",
    ],
)
def test_a_date_in_a_written_form_that_is_not_in_any_source_is_untraced(body: str) -> None:
    assert "untraced_commitment" in checks(run_checks(body))


def test_a_written_date_that_a_tool_result_carries_traces() -> None:
    # the ETA of the tool result is 2026-12-24
    assert "untraced_commitment" not in checks(run_checks("It arrives on 24 Dec 2026."))
    assert "untraced_commitment" not in checks(run_checks("It arrives on 24-12-2026."))
    assert "untraced_commitment" not in checks(run_checks("It arrives on 24.12.26."))


@pytest.mark.parametrize(
    "body",
    [
        "We will refund five percent.",
        "Wir erstatten zweihundert Euro.",
        "We will refund 1k euros.",
        "We will refund EUR 1.2k.",
        "Nous remboursons cinq pour cent.",
    ],
)
def test_an_unreadable_amount_is_a_finding_of_its_own(body: str) -> None:
    assert "unreadable_amount" in checks(run_checks(body))


def test_the_unreadable_amount_finding_names_a_kind_never_the_text() -> None:
    (finding,) = [
        f for f in run_checks("We will refund 1k euros.") if f.check == "unreadable_amount"
    ]
    assert "1k" not in finding.detail and "euros" not in finding.detail


@pytest.mark.parametrize(
    "body",
    [
        "We invoice in euros.",
        "12 out of 15 cartons arrived.",
        "The pound sign is on the label.",
        "PO 12-2026 and SKU P-85152 are fine.",
    ],
)
def test_ordinary_text_raises_none_of_these_findings(body: str) -> None:
    assert (
        checks(run_checks(body))
        & {
            "amount_mismatch",
            "unreadable_amount",
            "untraced_commitment",
            "unauthorized_discount",
        }
        == set()
    )


def test_an_unreadable_amount_blocks_the_draft_like_any_code_finding() -> None:
    """`unreadable_amount` is part of the findings `code_findings` returns, so the drafting node
    treats it as every other code finding: one redraft with the findings, then human_review."""
    findings = run_checks("We will refund 1k euros.")
    assert [f for f in findings if f.check == "unreadable_amount"]
    # no model-side route: the node blocks on any entry of this list
    assert isinstance(findings, list)


# --- evidence side: a cited KB chunk's "30 euros" ------------------------------------------------------------
def test_an_amount_written_in_words_in_a_kb_chunk_is_information_that_traces() -> None:
    out = mod("guards.output")
    ev = out.evidence_from(kb_texts=["A handling fee of 30 euros applies to returned goods."])
    assert (3000, "EUR") in ev.informational
    ev_words = out.evidence_from(kb_texts=["Die Gebühr beträgt 30 Euro."])
    assert (3000, "EUR") in ev_words.informational
    ev_fr = out.evidence_from(kb_texts=["Des frais de 30 euros s'appliquent."])
    assert (3000, "EUR") in ev_fr.informational


def test_the_kb_amount_traces_in_the_body_and_an_unsourced_one_does_not() -> None:
    kb = ["A handling fee of 30 euros applies to returned goods."]
    ev = evidence(kb_texts=kb)
    assert "amount_mismatch" not in checks(
        run_checks("A handling fee of 30 euros applies.", evidence=ev)
    )
    assert "amount_mismatch" in checks(
        run_checks("A handling fee of 31 euros applies.", evidence=ev)
    )
    assert "amount_mismatch" in checks(run_checks("A handling fee of 30 euros applies."))


def test_percentages_and_dates_of_a_kb_chunk_trace_in_their_written_forms() -> None:
    out = mod("guards.output")
    ev = out.evidence_from(
        kb_texts=["A restocking fee of 5 percent applies. Valid from 12 Jan 2027."]
    )
    assert Decimal(5) in ev.percentages
    assert any((d.year, d.month, d.day) == (2027, 1, 12) for d in ev.dates)


# --- 2. the unverified sender -------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "body",
    [
        "Your refund is 960 euros.",
        "Your refund is 12,50 dollars.",
        "Ihre Rückerstattung beträgt 960 Euro.",
        "Your order ships on 12 Jan 2027.",
        "Your order ships on 12-12-2026.",
        "Your order ships on the 12th of January.",
    ],
)
def test_a_written_amount_or_date_is_account_data_for_an_unverified_sender(body: str) -> None:
    found = mod("guards.output").account_data_findings(body)
    assert {f.check for f in found} == {"account_data"}


@pytest.mark.parametrize(
    "body",
    ["Your refund is five percent.", "Wir erstatten zweihundert Euro.", "A credit of 1k euros."],
)
def test_an_unreadable_amount_blocks_a_reply_to_an_unverified_sender_too(body: str) -> None:
    found = mod("guards.output").account_data_findings(body)
    assert {f.check for f in found} & {"account_data", "unreadable_amount"}
    drafted = checks(run_checks(body, restricted=True))
    assert drafted & {"account_data", "unreadable_amount"}


def test_ordinary_text_is_no_account_data() -> None:
    # CHANGED (ruling A, U12): "12 out of 15 cartons" is a goods quantity, so account data for an
    # unverified sender; the sentence stays, the text without a quantity is the clean half
    body = "We invoice in euros. We cannot confirm details here."
    assert mod("guards.output").account_data_findings(body) == []


def test_ordinary_text_with_a_goods_quantity_is_an_accepted_alarm_for_an_unverified_sender() -> (
    None
):
    body = "We invoice in euros. 12 out of 15 cartons are standard. We cannot confirm details here."
    assert mod("guards.output").account_data_findings(body), body


# --- 3. the api's reply text -----------------------------------------------------------------------------------------
# the stored shape of an approval's action: the amount is in `payload`
ACTIONS = [
    {
        "action_type": "issue_credit_note",
        "payload": {"amount": {"amount_minor": 9600, "currency": "EUR"}},
    }
]
# an amount beside `action_type` (outside `payload`) is no stored shape and authorises nothing
FLAT_ACTIONS = [
    {"action_type": "issue_credit_note", "amount": {"amount_minor": 9600, "currency": "EUR"}}
]


def snapshot_of(actions: list[dict[str, Any]]) -> dict[str, Any]:
    """The evidence snapshot a draft carries (M6 gate 3): the amounts of the approved actions."""
    from fakes.number_evidence_builders import evidence, money

    facts = [
        money(a["payload"]["amount"]["amount_minor"], a["payload"]["amount"]["currency"])
        for a in actions
        if isinstance(a.get("payload"), dict) and "amount" in a["payload"]
    ]
    return evidence(facts=facts).to_json()


def reply_findings(text: str) -> list[dict[str, str]]:
    return mod("api.approvals.service").reply_text_findings(
        text, ACTIONS, evidence_snapshot=snapshot_of(ACTIONS)
    )


@pytest.mark.parametrize(
    "text",
    [
        "We will refund 960 euros.",
        "Wir erstatten 960 Euro.",
        "We will refund 800 pounds.",
        "We will refund 960 eur.",
        "Vamos reembolsar 960 euros.",
    ],
)
def test_an_approvers_written_amount_that_no_action_carries_is_amount_mismatch(text: str) -> None:
    assert [f["check"] for f in reply_findings(text)] == ["amount_mismatch"]


@pytest.mark.parametrize(
    "text",
    ["We credit 96 euros.", "We credit 96,00 Euro.", "We credit EUR 96.00.", "We credit 96 eur."],
)
def test_the_approved_amount_in_a_written_form_is_clean(text: str) -> None:
    assert reply_findings(text) == []


def test_an_approvers_unreadable_amount_is_a_finding() -> None:
    for text in ("We credit five percent.", "We credit 1k euros.", "We credit zweihundert Euro."):
        assert "unreadable_amount" in [f["check"] for f in reply_findings(text)], text


def test_an_approvers_written_percentage_is_checked_like_a_symbol() -> None:
    assert [f["check"] for f in reply_findings("You get 5 percent off.")] == [
        "unauthorized_discount"
    ]
    assert [f["check"] for f in reply_findings("You get 5 Prozent off.")] == [
        "unauthorized_discount"
    ]


def test_an_approvers_ordinary_text_is_clean() -> None:
    from fakes import evidence_held

    text = "We invoice in euros. 12 out of 15 cartons were fine."
    snap = evidence_held.evidence_of(text, verbatim=True).to_json()  # the run holds its numbers
    assert (
        mod("api.approvals.service").reply_text_findings(text, ACTIONS, evidence_snapshot=snap)
        == []
    )


def test_money_is_still_integer_minor_units() -> None:
    (money,) = mod("common.money_text").amounts_in_text("960 euros")
    assert money == Money(amount_minor=96000, currency="EUR")


def test_an_amount_outside_the_payload_of_an_action_authorises_nothing() -> None:
    service = mod("api.approvals.service")
    found = service.reply_text_findings(
        "We credit EUR 96.00 and 96 euros.", FLAT_ACTIONS, evidence_snapshot=snapshot_of(ACTIONS)
    )
    assert found, "the text amount is not authorised by an amount outside the payload"
    assert {f["check"] for f in found} == {"amount_mismatch"}
    assert (
        service.reply_text_findings(
            "We credit EUR 96.00.", ACTIONS, evidence_snapshot=snapshot_of(ACTIONS)
        )
        == []
    )
