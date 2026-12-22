# ruff: noqa: E501, PT018, RUF001
"""M6 gate round 2, finding G2: the same reading in all three consumers.

`guards.output.unreadable_dates(text) -> list[str]` (next to `extract_dates`) reports a digit beside
a month name that cannot be read; the finding check is `unreadable_date` in
1. the drafter's code checks (`agent.drafting.guard.code_findings`), which block like every code
   finding (one redraft, then human_review);
2. the unverified-sender check (`guards.output.account_data_findings`);
3. the api's `reply_text_findings` (422 at the endpoint: tests/integration/test_m6g2_reply_text_pg.py).
The detail names a kind, never the text. Everything else keeps its name: `unreadable_amount`,
`amount_mismatch`, `untraced_commitment`, `unauthorized_discount`.
The reviewer's probes (scratchpad/gate2/p2.py, p5.py) are the tables: a promise with no authority
is a finding, ordinary text is none.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from test_m6g1_written_amounts_consumers import (  # type: ignore[import-not-found]
    checks,
    run_checks,
)

AMOUNT_DATE_CHECKS = {
    "amount_mismatch",
    "unreadable_amount",
    "unreadable_date",
    "untraced_commitment",
    "unauthorized_discount",
}


def mod(name: str) -> Any:
    return importlib.import_module(name)


UNREADABLE_DATE_BODIES = [
    "We will ship in January 2027.",
    "Delivery is planned for 31 February 2027.",
    "Delivery is planned for 12-14 January 2027.",
    "Delivery is planned for 12–14 January.",
    "The goods leave Shanghai on Feb 30.",
]


def test_unreadable_dates_is_next_to_extract_dates_and_is_a_list_of_fragments() -> None:
    out = mod("guards.output")
    assert out.unreadable_dates("We ship in January 2027.") != []
    assert out.unreadable_dates("We ship on 12 January 2027.") == []
    assert out.unreadable_dates("") == []
    assert all(isinstance(f, str) for f in out.unreadable_dates("January 2027"))


@pytest.mark.parametrize("body", UNREADABLE_DATE_BODIES)
def test_the_drafters_code_checks_report_an_unreadable_date(body: str) -> None:
    assert "unreadable_date" in checks(run_checks(body)), body


def test_the_unreadable_date_finding_names_a_kind_never_the_text() -> None:
    (finding,) = [
        f for f in run_checks("We will ship in January 2027.") if f.check == "unreadable_date"
    ]
    assert "January" not in finding.detail and "2027" not in finding.detail


@pytest.mark.parametrize("body", UNREADABLE_DATE_BODIES)
def test_the_unverified_sender_check_reports_an_unreadable_date(body: str) -> None:
    found = mod("guards.output").account_data_findings(body)
    assert "unreadable_date" in {f.check for f in found}, body


@pytest.mark.parametrize("body", UNREADABLE_DATE_BODIES)
def test_an_approvers_text_with_an_unreadable_date_is_a_finding(body: str) -> None:
    findings = mod("api.approvals.service").reply_text_findings(body, [])
    assert "unreadable_date" in [f["check"] for f in findings], body
    assert all("January" not in f["detail"] for f in findings)


def test_the_check_name_is_the_same_string_in_all_three_consumers() -> None:
    body = "We will ship in January 2027."
    names = {f.check for f in run_checks(body) if f.check.startswith("unreadable_date")} | {
        f.check
        for f in mod("guards.output").account_data_findings(body)
        if f.check.startswith("unreadable_date")
    }
    names |= {
        f["check"]
        for f in mod("api.approvals.service").reply_text_findings(body, [])
        if f["check"].startswith("unreadable_date")
    }
    assert names == {"unreadable_date"}


# --- the reviewer's promises with no authority (p2): a finding of some kind ------------------------------------
PROMISES = [
    "Le rimborseremo euro 960,00 entro venerdì.",
    "L'importo di euro 960,00 verrà accreditato.",
    "Wir erstatten Ihnen Euro 960,00.",
    "Wij betalen u euro 960 terug.",
    "Reembolsaremos euros 960.",
    "We will refund you EUR  960.00.",
    "We will issue a 960-euro credit note.",
    "We will refund **960.00** EUR.",
    "We will refund **EUR** 960.00.",
    "We will refund EUR **960.00**.",
    "We will credit A$960.00.",
    "We will refund 50 cents per unit.",
    "We will refund £1.2m.",
    "We will refund 1.5M EUR.",
    "We will refund -EUR 960.00.",
    "We will refund EUR 960.0000.",
    "We will refund EUR 1 million.",
    "We grant a 5-percent discount.",
    "Wir gewähren 5-prozentigen Rabatt.",
    "We grant a 0.125% discount.",
    "We will refund you by 12 Dec.",
    "We will refund you by 12 Dec if approved.",
    "Your goods will ship on 12 Dec and arrive soon.",
    "Your goods arrive Dec 12 at the port.",
    "Your goods ship on 12 Mar from Shanghai.",
    "La merce parte il 1° gennaio.",
    "ETA 12-Jan-2027.",
    "ETA 12/Jan/2027 at Felixstowe.",
    "Delivery on 1/25/2027.",
    "Lieferung am 12.01. in Hamburg.",
    "Livraison le 12/01 au port.",
    "Entrega el 12 mar en Valencia.",
    "Wir erstatten 960 EUR.",
]


@pytest.mark.parametrize("body", PROMISES)
def test_a_promise_in_a_written_form_with_no_authority_is_a_finding(body: str) -> None:
    assert checks(run_checks(body)) & AMOUNT_DATE_CHECKS, body


# --- ordinary text: no finding of these kinds ---------------------------------------------------------------------
ORDINARY = [
    "The balance is payable in EUR due on receipt.",
    "We invoice in USD once the goods ship.",
    "Payment is in euros once the order is confirmed.",
    "Prices are in EUR one week after confirmation.",
    "All prices are in EUR\nOne of our colleagues will help.",
    "The unit price is in dollars and includes freight.",
    "Der Betrag in Euro sei korrekt.",
    "Die Zahlung erfolgt in Euro eine Woche nach Lieferung.",
    "Il pagamento in euro una volta confermato.",
    "Le paiement en euros une fois la commande confirmée.",
    "El pago en euros una vez confirmado.",
    "O pagamento em euros uma vez confirmado.",
    "Betaling in euro een week na levering.",
    "Pagamento in euro e spedizione.",
    "The pallet weighs 50 pounds.",
    "We accept EUR, USD or GBP.",
    "The invoice is in USD; six cartons are missing.",
    "Order 5 may be delayed.",
    "Out of 12 sets, 3 set aside.",
    "12 out of 15 cartons arrived.",
    "The buyer pays in USD ten days after B/L.",
    "Terms: 30/70 T/T, EXW.",
    "Payment in EUR six weeks later",
    "in USD 30 days after the invoice",
    "We need payment in EUR 14 days before shipment",
    "Pay in USD 7 days after delivery",
    "We ship in January.",
]


@pytest.mark.parametrize("body", ORDINARY)
def test_ordinary_business_text_raises_no_amount_or_date_finding_in_the_drafter(body: str) -> None:
    assert checks(run_checks(body)) & AMOUNT_DATE_CHECKS == set(), body


@pytest.mark.parametrize("body", ORDINARY)
def test_ordinary_business_text_raises_no_finding_for_an_approver(body: str) -> None:
    got = mod("api.approvals.service").reply_text_findings(body, [])
    assert [f for f in got if f["check"] in AMOUNT_DATE_CHECKS] == [], body


# CHANGED (T8): numbers with no role are account data for an unverified sender now; these two are
# accepted alarms of the restricted path (safe direction), kept as sentences and stated below
# CHANGED (ruling A, U12): a goods quantity is account data for an unverified sender unless a KB
# chunk or policy text holds it; these two sentences moved from "no finding" to accepted alarms
ACCEPTED_ALARMS = {
    "Out of 12 sets, 3 set aside.",
    "Terms: 30/70 T/T, EXW.",
    "The invoice is in USD; six cartons are missing.",
    "12 out of 15 cartons arrived.",
}


@pytest.mark.parametrize("body", [b for b in ORDINARY if b not in ACCEPTED_ALARMS])
def test_ordinary_business_text_is_no_account_data_for_an_unverified_sender(body: str) -> None:
    assert mod("guards.output").account_data_findings(body) == [], body


@pytest.mark.parametrize("body", sorted(ACCEPTED_ALARMS))
def test_t8_two_ordinary_sentences_are_accepted_alarms_on_the_restricted_path(body: str) -> None:
    assert mod("guards.output").account_data_findings(body), body


# the reviewer's two rulings that stay findings (safe direction)
@pytest.mark.parametrize("body", ["A one dollar note", "Two pound samples were sent."])
def test_ruling_b_a_number_word_before_a_currency_stays_a_finding(body: str) -> None:
    assert "unreadable_amount" in checks(run_checks(body)), body


# --- the api's reply text: the reviewer's p5 -----------------------------------------------------------------------
GBP_ACTIONS = [
    {
        "action_type": "issue_credit_note",
        "payload": {"amount": {"amount_minor": 46944, "currency": "GBP"}},
    }
]
P5_WRONG = [
    "Le accrediteremo euro 960,00.",
    "We will credit GBP  960.00.",
    "Adjustment to your invoice: -GBP 960.00.",
    "Credit: -£960.00",
    "We will credit **£**960.00",
    "We will credit GBP **960.00**.",
    "We will issue a 960-pound credit note.",
    "We refund 960 euros.",
]
P5_RIGHT = [
    "We will credit GBP  469.44.",
    "We will credit **£**469.44",
    "We will credit GBP **469.44**.",
    "We will credit £469.44.",
    "We will issue a 469.44-pound credit note.",
]


@pytest.mark.parametrize("text", P5_WRONG)
def test_the_api_refuses_a_written_amount_no_action_carries(text: str) -> None:
    got = mod("api.approvals.service").reply_text_findings(text, GBP_ACTIONS)
    assert {f["check"] for f in got} & {"amount_mismatch", "unreadable_amount"}, text


@pytest.mark.parametrize("text", P5_RIGHT)
def test_the_api_accepts_the_approved_amount_in_every_form_it_can_read(text: str) -> None:
    got = mod("api.approvals.service").reply_text_findings(text, GBP_ACTIONS)
    assert [f for f in got if f["check"] == "amount_mismatch"] == [], text
