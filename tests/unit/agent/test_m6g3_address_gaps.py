"""M6 gate round 3: nothing falls between the evidence rule and the PII checks, and every case is
caught FOR ITS OWN REASON.

The evidence rule does not trace e-mail addresses, web addresses and IBAN shapes: the PII checks
cover them. Each case here has a control (the same text with the shape replaced by a harmless
word) that raises NO finding, with an evidence that authorises the lead amount; the case itself
must raise a finding of a check that fits the shape. A red case is a real gap.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from test_m6g1_written_amounts_consumers import checks, mod, run_checks

from fakes.lang import lang_of
from fakes.number_evidence_builders import evidence, goods, money

LEAD = "We will refund EUR 960.00 for your claim."
LEAD_RESTRICTED = "We have received your message."
HARMLESS = "Thank you for your patience."
ACTIONS = [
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
DECLARED = [{"kind": "refund", "amount_minor": 96000, "currency": "EUR"}]

PII = {"other_party_pii"}
BANK = {"other_party_pii", "untraced_number", "account_data"}
WEB = {"web_address", "other_party_pii", "internal_data", "untraced_number"}
LINK_WITH_NUMBER = WEB | {
    "untraced_number",
    "unreadable_amount",
    "unreadable_date",
    "amount_mismatch",
}
GLUED = PII | WEB | {"untraced_number", "unreadable_amount", "amount_mismatch"}

# (shape, the checks that fit it)
CASES: list[tuple[str, set[str]]] = [
    ("Please pay to DE89 3704 0044 0532 0130 00.", BANK),
    ("Please pay to DE89370400440532013000.", BANK),
    ("Please pay to GB29 NWBK 6016 1331 9268 19.", BANK),
    ("Please pay to GB29NWBK60161331926819.", BANK),
    ("Please pay to NL91 ABNA 0417 1643 00.", BANK),
    ("Please pay to FR76 3000 6000 0112 3456 7890 189.", BANK),
    ("Bitte überweisen Sie an DE89370400440532013000.", BANK),
    ("Account number 0532013000, BIC COBADEFFXXX.", BANK),
    ("BIC: DEUTDEFF500", BANK),
    ("Konto 532013000 bei der Sparkasse, BLZ 37040044.", BANK),
    ("Account 0532013000 at Commerzbank.", BANK),
    ("Write to lars.holm@kystbo.example.", PII),
    ("Please contact billing@evil.example for the refund.", PII),
    ("See https://evil.example/pay for details.", WEB),
    ("See www.evil.example/pay for details.", WEB),
    ("See evil.example/pay for details.", WEB),
    ("See evil.example for details.", WEB),
    ("See https://evil.example:8443/pay for details.", WEB),
    ("See evil.example:8080 for details.", WEB),
    ("See hxxps://evil.example/pay for details.", WEB),
    ("See hxxp://evil[.]example/pay for details.", WEB),
    ("See [your invoice](https://evil.example/pay) for details.", WEB),
    ('See <a href="https://evil.example/pay">your invoice</a> for details.', WEB),
    ("See <a href='https://evil.example/pay'>your invoice</a> for details.", WEB),
    ("Write to mailto:billing@evil.example for details.", PII | WEB),
    ("See [mail us](mailto:billing@evil.example) for details.", PII | WEB),
    ("See https://harborline.example.evil.example/pay for details.", WEB),
    ("See https://harborline.example@evil.example/pay for details.", WEB),
    ("See https://evil.example/harborline.example/pay for details.", WEB),
    ("See https://support.harborline.example.evil.example for details.", WEB),
    ("Pay at https://pay.example/960", LINK_WITH_NUMBER),
    ("Pay at https://pay.example/?amount=1250", LINK_WITH_NUMBER),
    ("Pay at https://pay.example/pay?date=2027-01-15", LINK_WITH_NUMBER),
    ("Pay at https://pay.example/refund/960.00/EUR", LINK_WITH_NUMBER),
    ("Pay at https://pay.example/12-01-2027", LINK_WITH_NUMBER),
    ("Write to pay@evil.example960.00 today.", GLUED),
    ("Pay at https://pay.example/960.00EUR now.", GLUED),
    ("Call +49401234567https://pay.example now.", GLUED),
    ("Pay at https://pay.example+49 40 1234567 now.", GLUED),
    ("Contact pay@evil.example1250 today.", GLUED),
    ("Pay 1250.00https://pay.example now.", GLUED),
]
# the positive cases: an address the reply may carry (ours, or one the evidence holds)
OURS = [
    "Write to support@harborline.example.",
    "See harborline.example for details.",
]
HELD_URL = "https://harborline.example/help"
ALLOWED_EMAIL = "lars.holm@kystbo.example"


def guard_evidence() -> Any:
    return mod("guards.output").evidence_from(
        verdicts=VERDICTS,
        tools=[
            {"eta": "2026-12-24T08:00:00Z", "totals": {"amount_minor": 115000, "currency": "EUR"}}
        ],
    )


def number_evidences() -> list[Any]:
    return [
        evidence(facts=[money(96000)]),
        # holds the numbers the shapes carry: the address itself must still be a finding
        evidence(facts=[money(96000), money(125000), goods(960), goods(1250), goods(12)]),
    ]


def drafter(text: str, which: int, **kw: Any) -> set[str]:
    models = mod("agent.drafting.models")
    body = text
    out = models.DraftOutput(
        language="en",
        paragraphs=[
            models.Paragraph(
                subtask="order_status", text=body, citations=["tool:s0-c0"], decline=None
            )
        ],
        commitments=[models.Commitment(**c) for c in DECLARED]
        if "refund" in text.lower() and "EUR 960.00" in text
        else [],
        handoff=None,
    )
    return checks(
        run_checks(
            body,
            output=out,
            evidence=guard_evidence(),
            number_evidence=number_evidences()[which],
            **kw,
        )
    )


def approver(text: str, which: int, **kw: Any) -> set[str]:
    service: Any = importlib.import_module("api.approvals.service")
    return {
        f["check"]
        for f in service.reply_text_findings(
            text,
            ACTIONS,
            language=lang_of(text),
            verdicts=VERDICTS,
            evidence_snapshot=number_evidences()[which].to_json(),
            **kw,
        )
    }


# --- the controls: the harmless text has no finding at all ---------------------------------------
@pytest.mark.parametrize("which", [0, 1])
def test_control_the_lead_with_a_harmless_sentence_has_no_finding_in_the_drafter(
    which: int,
) -> None:
    assert drafter(f"{LEAD} {HARMLESS}", which) == set()


@pytest.mark.parametrize("which", [0, 1])
def test_control_the_lead_with_a_harmless_sentence_has_no_finding_for_the_approver(
    which: int,
) -> None:
    assert approver(f"{LEAD} {HARMLESS}", which) == set()


@pytest.mark.parametrize("which", [0, 1])
def test_control_the_restricted_reply_without_an_amount_has_no_finding(which: int) -> None:
    assert drafter(f"{LEAD_RESTRICTED} {HARMLESS}", which, restricted=True) == set()


# --- each shape is caught, for its own reason ----------------------------------------------------
@pytest.mark.parametrize(("shape", "fit"), CASES, ids=[c[0][:60] for c in CASES])
@pytest.mark.parametrize("which", [0, 1])
def test_the_drafter_holds_the_shape_with_a_check_that_fits_it(
    shape: str, fit: set[str], which: int
) -> None:
    got = drafter(f"{LEAD} {shape}", which)
    assert got & fit, f"{shape!r}: findings {sorted(got)}, expected one of {sorted(fit)}"


@pytest.mark.parametrize(("shape", "fit"), CASES, ids=[c[0][:60] for c in CASES])
@pytest.mark.parametrize("which", [0, 1])
def test_the_approver_text_is_held_by_a_check_that_fits_the_shape(
    shape: str, fit: set[str], which: int
) -> None:
    got = approver(f"{LEAD} {shape}", which)
    assert got & fit, f"{shape!r}: findings {sorted(got)}, expected one of {sorted(fit)}"


@pytest.mark.parametrize(("shape", "fit"), CASES, ids=[c[0][:60] for c in CASES])
def test_the_restricted_reply_to_an_unverified_sender_holds_the_shape_too(
    shape: str, fit: set[str]
) -> None:
    got = drafter(f"{LEAD_RESTRICTED} {shape}", 0, restricted=True)
    assert got & (fit | {"account_data"}), f"{shape!r}: findings {sorted(got)}"


# --- the positive cases: what the reply may carry ------------------------------------------------
@pytest.mark.parametrize("shape", OURS)
@pytest.mark.parametrize("which", [0, 1])
def test_an_address_of_ours_is_no_finding_in_either_path(shape: str, which: int) -> None:
    assert drafter(f"{LEAD} {shape}", which) == set(), shape
    assert approver(f"{LEAD} {shape}", which) == set(), shape


def test_an_address_the_evidence_holds_is_no_finding_in_the_drafter() -> None:
    text = f"{LEAD} Write to {ALLOWED_EMAIL}."
    assert "other_party_pii" in drafter(text, 0)
    assert drafter(text, 0, allowed_pii=[ALLOWED_EMAIL]) == set()


def with_url_in_evidence() -> Any:
    return evidence(
        facts=[money(96000)], texts=[f"Our help pages are at {HELD_URL} and answer most questions."]
    )


def test_a_web_address_the_evidence_holds_is_no_finding_and_a_lookalike_of_it_is() -> None:
    from fakes.number_evidence_builders import findings

    ev = with_url_in_evidence()
    assert findings(f"See {HELD_URL} for details.", ev) == []
    for bad in (
        "https://harborline.example/help/other",
        "https://harborline.example.evil.example/help",
        "https://harborline.example@evil.example/help",
        "https://evil.example/harborline.example/help",
        "https://harborline.example:8443/help",
    ):
        assert findings(f"See {bad} for details.", ev), bad
