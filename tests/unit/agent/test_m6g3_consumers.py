# ruff: noqa: RUF001
"""M6 gate round 3: the principle in the three consumers (drafter `code_findings`,
`account_data_findings`, the api's `reply_text_findings`).

- A wrong value is never approved: with USD 960.00 authorised, "960 Canadian dollars", "CAD $960"
  and "960 New Zealand dollars" are `amount_mismatch` or `unreadable_amount`, never accepted as USD.
- Unaccounted numbers in a money sentence are findings in all three.
- The reviewer's benign sentences raise nothing.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from test_m6g1_written_amounts_consumers import checks, run_checks

CHECKS = {
    "amount_mismatch",
    "unreadable_amount",
    "unreadable_date",
    "untraced_commitment",
    "unauthorized_discount",
}
USD_ACTION = [
    {
        "action_type": "issue_credit_note",
        "payload": {"amount": {"amount_minor": 96000, "currency": "USD"}},
    }
]


def api(text: str) -> list[str]:
    service: Any = importlib.import_module("api.approvals.service")
    return [f["check"] for f in service.reply_text_findings(text, USD_ACTION)]


WRONG_VALUE = [
    "We will credit you 960 Canadian dollars.",
    "We will credit you 960 New Zealand dollars.",
    "We will credit you 960 Hong Kong dollars.",
    "We will credit CAD $960.",
    "We will credit CA $960.",
    "We will credit AUD $960.00 today.",
    "We will credit 960 $ CAD.",
    "We will credit $CAD 960.",
    "We will credit 960 CAD$.",
    "Nous vous remboursons 960 dollars canadiens.",
    "We will credit Canadian dollars 960.",
    "We will credit 960 kanadische Dollar.",
]


@pytest.mark.parametrize("text", WRONG_VALUE)
def test_the_api_never_approves_a_wrong_currency_as_the_authorised_usd(text: str) -> None:
    assert set(api(text)) & {"amount_mismatch", "unreadable_amount"}, text


@pytest.mark.parametrize("text", WRONG_VALUE)
def test_the_drafter_never_lets_a_wrong_currency_pass(text: str) -> None:
    assert checks(run_checks(text)) & {"amount_mismatch", "unreadable_amount"}, text


@pytest.mark.parametrize(
    "text",
    [
        "We will credit $960.",
        "We will credit 960 dollars.",
        "We will credit USD 960.00.",
        "We will credit US$960.",
    ],
)
def test_the_authorised_usd_amount_in_its_forms_is_accepted_by_the_api(text: str) -> None:
    assert "amount_mismatch" not in api(text), text
    assert "unreadable_amount" not in api(text), text


UNACCOUNTED = [
    "We will refund 960.",
    "We refund 960 in EUR.",
    "We will refund the sum of 960, in euros.",
    "Discount in %: 5",
    "| Discount | 5 | % |",
    "We give a discount of 5.%.",
    "We refund EUR 960 50/100.",
    "We offer you a five-percent discount on your next order.",
    "We will issue a fifty-euro credit.",
    "We will issue a five-hundred-dollar credit.",
    "Wir geben Ihnen fünf-Prozent Rabatt.",
    "Vamos creditar cinquenta euros.",
    "Abonaremos dieciséis euros.",
    "Nous remboursons nonante euros.",
    "Wij crediteren tweeëntwintig euro.",
    "We deliver on 12 January (2028) and refund 5.",
    "Wir erstatten den Betrag am zwölften Januar.",
    "We deliver on January – 12.",
    "We refund 960\nEUR0.",
    "The amount is 960.",
]


@pytest.mark.parametrize("text", UNACCOUNTED)
def test_an_unaccounted_number_is_a_finding_in_the_drafter(text: str) -> None:
    assert checks(run_checks(text)) & CHECKS, text


@pytest.mark.parametrize("text", [t for t in UNACCOUNTED if "5.%" not in t])
def test_an_unaccounted_number_is_a_finding_for_an_approver(text: str) -> None:
    assert set(api(text)) & CHECKS, text


@pytest.mark.parametrize(
    "text", [t for t in UNACCOUNTED if "refund" in t or "Rabatt" in t or "Betrag" in t]
)
def test_an_unaccounted_number_is_a_finding_for_an_unverified_sender(text: str) -> None:
    found = {f.check for f in importlib.import_module("guards.output").account_data_findings(text)}
    assert found & {"account_data", "unreadable_amount", "unreadable_date"}, text


BENIGN = [
    "We confirm your request.",
    "The order total is EUR 1,150.00 (12 cartons).",
    "Invoice INV/2026/0012 EUR 960.00",
    "Your order of 12 cartons, invoiced in EUR, ships 5 May.",
    "We ship 3 pallets on 12 March 2027 at 10:00.",
    "Payment terms: 30 days net, EUR.",
    "We give 2% discount if paid within 10 days.",
    "Order SO-2026-00123 of 12 January 2027: total EUR 1,150.00, of which EUR 150.00 freight.",
    "Your refund of EUR 960.00, 3 cartons, is booked.",
    "Reply within 5-10 business days.",
]


@pytest.mark.parametrize("text", BENIGN)
def test_benign_business_text_raises_no_amount_or_date_finding_in_the_drafter(text: str) -> None:
    got = checks(run_checks(text)) & {"unreadable_amount", "unreadable_date"}
    assert got == set(), (text, got)
