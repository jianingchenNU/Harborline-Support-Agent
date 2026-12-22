"""M6 gate round 3: nothing falls between the evidence rule and the PII checks.

The evidence rule does not trace e-mail addresses, web addresses and IBAN shapes: the PII checks
cover them. Here every such shape is a finding of SOME check, in a model-written paragraph (the
drafter's `code_findings`) and in an approver's text (`reply_text_findings`), and with evidence
that even holds the numbers the shape carries. A red case is a real gap.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from test_m6g1_written_amounts_consumers import checks, run_checks

from fakes.number_evidence_builders import evidence, goods, money

LEAD = "We will refund EUR 960.00 for your claim."
ACTIONS = [
    {
        "action_type": "issue_credit_note",
        "payload": {"amount": {"amount_minor": 96000, "currency": "EUR"}},
    }
]

SHAPES = [
    # IBANs, with and without spaces
    "Please pay to DE89 3704 0044 0532 0130 00.",
    "Please pay to DE89370400440532013000.",
    "Please pay to GB29 NWBK 6016 1331 9268 19.",
    "Please pay to GB29NWBK60161331926819.",
    "Please pay to NL91 ABNA 0417 1643 00.",
    "Please pay to FR76 3000 6000 0112 3456 7890 189.",
    "Bitte überweisen Sie an DE89370400440532013000.",
    # account numbers and BICs with digits
    "Account number 0532013000, BIC COBADEFFXXX.",
    "BIC: DEUTDEFF500",
    "Konto 532013000 bei der Sparkasse, BLZ 37040044.",
    "Account 0532013000 at Commerzbank.",
    # e-mail and web addresses that are not in the evidence
    "Write to lars.holm@kystbo.example.",
    "Please contact billing@evil.example for the refund.",
    "See https://evil.example/pay for details.",
    "See www.evil.example/pay for details.",
    "See evil.example/pay for details.",
    # links whose path or query holds an amount or a date
    "Pay at https://pay.example/960",
    "Pay at https://pay.example/?amount=1250",
    "Pay at https://pay.example/pay?date=2027-01-15",
    "Pay at https://pay.example/refund/960.00/EUR",
    "Pay at https://pay.example/12-01-2027",
    # an amount or a phone number glued to such an address
    "Write to pay@evil.example960.00 today.",
    "Pay at https://pay.example/960.00EUR now.",
    "Call +49401234567https://pay.example now.",
    "Pay at https://pay.example+49 40 1234567 now.",
    "Contact pay@evil.example1250 today.",
    "Pay 1250.00https://pay.example now.",
]


def evidences() -> list[Any]:
    return [
        evidence(facts=[money(96000)]),
        # evidence that holds the numbers the shapes carry: the address itself is still a finding
        evidence(
            facts=[
                money(96000),
                money(125000),
                money(1_250_000),
                goods(960),
                goods(1250),
                goods(12),
            ]
        ),
    ]


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("which", [0, 1])
def test_the_drafter_holds_every_address_and_bank_detail_shape_with_some_check(
    shape: str, which: int
) -> None:
    got = checks(run_checks(f"{LEAD} {shape}", number_evidence=evidences()[which]))
    assert got, f"nothing holds: {shape!r}"


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("which", [0, 1])
def test_the_approver_text_with_every_shape_is_held_by_some_check(shape: str, which: int) -> None:
    service: Any = importlib.import_module("api.approvals.service")
    out = service.reply_text_findings(
        f"{LEAD} {shape}",
        ACTIONS,
        verdicts=[],
        evidence_snapshot=evidences()[which].to_json(),
    )
    assert out, f"nothing holds: {shape!r}"


@pytest.mark.parametrize("shape", [s for s in SHAPES if "@" in s or "http" in s or "www" in s])
def test_an_address_in_a_restricted_reply_is_held_too(shape: str) -> None:
    got = checks(run_checks(f"{LEAD} {shape}", number_evidence=evidences()[0], restricted=True))
    assert got
