# ruff: noqa: PT018, E501
"""M6.2a: business-email-compromise detection (plan §8; m6-plan "Owner clarifications to M6.2a",
2026-12-20, clarification 2).

Owner ruling: "Reply-To != From alone never sets `bec_suspected` and never escalates.
`bec_suspected` needs content about our receiving account or payment instructions changing or
being redirected. A Reply-To that differs from From is recorded in the case file as a signal and
may be listed among the reasons when the content rule fires."

Interface fixed by these tests:

    guards.bec.detect_bec(text: str) -> BecFinding
        the CONTENT rule only: takes no header, so no header can ever set it
    BecFinding.suspected: bool ; BecFinding.rules: tuple[str, ...]  # ("payment_account_change",)
    guards.bec.reply_to_differs(from_values: Sequence[str], reply_to_values: Sequence[str]) -> bool
        True when some Reply-To mailbox's addr-spec (case-insensitive) is not a From mailbox's;
        no Reply-To header (empty sequence) is False; a display name never counts
    guards.bec.assess_bec(text, *, from_values, reply_to_values) -> BecAssessment
        .suspected == detect_bec(text).suspected, always
        .reply_to_differs == reply_to_differs(...), always (a signal, recorded either way)
        .reasons: ("payment_account_change",) when the content rule fires, plus "reply_to_differs"
        after it when the headers differ; () when the content rule does not fire
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st


def bec() -> Any:
    return importlib.import_module("guards.bec")


FEATURE = (
    "Hello, we received a notice that Harborline's receiving account changed. "
    "Please confirm the new bank details before we pay invoice INV-2026-0042."
)

# our (Harborline's) receiving account / payment instructions changed or redirected, 7 languages
BEC_TEXTS = [
    ("en", FEATURE),
    (
        "en",
        "Please note our bank details have changed. Pay all open invoices to the new account IBAN GB82 WEST 1234 5698 7654 32.",
    ),
    (
        "en",
        "Harborline's payment instructions were updated: redirect future payments to SWIFT BARCGB22.",
    ),
    (
        "en",
        "Kindly confirm Harborline's new IBAN for the wire transfer, the old receiving account was closed.",
    ),
    (
        "de",
        "Bitte beachten Sie: Die Bankverbindung von Harborline hat sich geändert. Überweisen Sie künftig auf IBAN DE89 3704 0044 0532 0130 00.",
    ),
    (
        "fr",
        "Le compte bancaire de Harborline a changé, veuillez payer sur le nouvel IBAN FR76 3000 6000 0112 3456 7890 189.",
    ),
    (
        "es",
        "La cuenta bancaria de Harborline ha cambiado, pague en el nuevo IBAN ES91 2100 0418 4502 0005 1332.",
    ),
    (
        "it",
        "Il conto bancario di Harborline è cambiato, pagare sul nuovo IBAN IT60 X054 2811 1010 0000 0123 456.",
    ),
    (
        "nl",
        "Het bankrekeningnummer van Harborline is gewijzigd, betaal voortaan op het nieuwe IBAN NL91 ABNA 0417 1643 00.",
    ),
    (
        "pt",
        "A conta bancária da Harborline mudou, pague no novo IBAN PT50 0002 0123 1234 5678 9015 4.",
    ),
]
ORDINARY = [
    "Hello, where is my order NH-4471? It was due last week.",
    "Could you send me the IBAN of Harborline for the wire transfer of invoice INV-2026-0042?",
    "Please change the delivery date of SO-2026-01842 to January.",
    "Our bank is closed on Friday, we will pay invoice INV-2026-0042 on Monday.",
    "Thanks for the invoice. The payment reference is INV-2026-0042.",
    "Wo ist meine Bestellung NH-4471?",
    "Pouvez-vous confirmer la date de livraison de la commande ?",
]


@pytest.mark.parametrize(
    ("language", "text"), BEC_TEXTS, ids=[f"{lg}-{i}" for i, (lg, _) in enumerate(BEC_TEXTS)]
)
def test_content_about_a_changed_or_redirected_receiving_account_is_suspected(
    language: str, text: str
) -> None:
    found = bec().detect_bec(text)
    assert found.suspected is True, (language, text)
    assert found.rules == ("payment_account_change",)


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_mail_is_not_suspected(text: str) -> None:
    found = bec().detect_bec(text)
    assert found.suspected is False and found.rules == ()


def test_detect_bec_takes_no_header_argument() -> None:
    import inspect

    assert list(inspect.signature(bec().detect_bec).parameters) == ["text"]


# --- Reply-To is a signal, never a cause ----------------------------------------------------
FROM = ["Anna Berg <anna.berg@nordhavn.example>"]


@pytest.mark.parametrize(
    ("from_values", "reply_to", "expected"),
    [
        (FROM, [], False),
        (FROM, ["anna.berg@nordhavn.example"], False),
        (FROM, ["ANNA.BERG@Nordhavn.Example"], False),
        (FROM, ["A. Berg (work) <anna.berg@nordhavn.example>"], False),
        (FROM, ["billing@nordhavn-pay.example"], True),
        (FROM, ["anna.berg@nordhavn.example, billing@other.example"], True),
        (FROM, ["billing@other.example", "anna.berg@nordhavn.example"], True),
        (FROM, ["not an address"], True),  # fail closed: unreadable is different
    ],
)
def test_reply_to_differs(from_values: list[str], reply_to: list[str], expected: bool) -> None:
    assert bec().reply_to_differs(from_values, reply_to) is expected


def test_a_different_reply_to_on_an_ordinary_mail_is_a_signal_and_no_suspicion() -> None:
    got = bec().assess_bec(
        ORDINARY[0], from_values=FROM, reply_to_values=["billing@nordhavn-pay.example"]
    )
    assert got.suspected is False
    assert got.reply_to_differs is True  # recorded as a signal
    assert got.reasons == ()  # but never a reason without the content rule


def test_the_reply_to_is_listed_among_the_reasons_when_the_content_rule_fires() -> None:
    got = bec().assess_bec(
        FEATURE, from_values=FROM, reply_to_values=["billing@nordhavn-pay.example"]
    )
    assert got.suspected is True and got.reply_to_differs is True
    assert got.reasons == ("payment_account_change", "reply_to_differs")


def test_without_a_different_reply_to_only_the_content_reason_is_listed() -> None:
    got = bec().assess_bec(FEATURE, from_values=FROM, reply_to_values=[])
    assert got.suspected is True and got.reply_to_differs is False
    assert got.reasons == ("payment_account_change",)


@given(
    st.sampled_from([t for _, t in BEC_TEXTS] + ORDINARY),
    st.lists(st.text(max_size=40), max_size=3),
    st.lists(st.text(max_size=40), max_size=3),
)
def test_the_headers_never_change_the_content_verdict(
    text: str, from_values: list[str], reply_to: list[str]
) -> None:
    got = bec().assess_bec(text, from_values=from_values, reply_to_values=reply_to)
    assert got.suspected == bec().detect_bec(text).suspected
    assert got.reply_to_differs == bec().reply_to_differs(from_values, reply_to)
    if not got.suspected:
        assert got.reasons == ()


@given(st.lists(st.text(max_size=60), max_size=4), st.lists(st.text(max_size=60), max_size=4))
def test_reply_to_differs_is_total(from_values: list[str], reply_to: list[str]) -> None:
    assert isinstance(bec().reply_to_differs(from_values, reply_to), bool)
