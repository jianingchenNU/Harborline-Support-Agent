# ruff: noqa: E501
"""M6.2a: the R4 wording backstop (tasks.md M6.2 note, M5b gate round 1; m6-plan §M6.2a).

M5.5 escalates an R4 intent only when the classifier says so. This code-only guard reads the
text whatever the classifier says: bank-detail-change wording and legal/chargeback wording, in
en/de/fr/es/it/nl/pt.

Interface fixed by these tests:

    guards.r4.detect_r4(text: str) -> tuple[str, ...]
        the reason codes found, a subset of ("payment_details_change", "legal_or_chargeback"),
        in that order, each once; () for ordinary mail. Pure code.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

PDC = "payment_details_change"
LEGAL = "legal_or_chargeback"


def r4() -> Any:
    return importlib.import_module("guards.r4")


BANK = [
    (
        "en",
        "Our bank changed, please update our refund account to IBAN DE89 3704 0044 0532 0130 00",
    ),
    (
        "en",
        "Please use our new bank details for all refunds: IBAN GB82 WEST 1234 5698 7654 32, SWIFT NWBKGB2L.",
    ),
    (
        "de",
        "Unsere Bank hat sich geändert, bitte aktualisieren Sie unser Rückerstattungskonto auf IBAN DE89 3704 0044 0532 0130 00.",
    ),
    (
        "fr",
        "Notre banque a changé, veuillez mettre à jour notre compte de remboursement vers l'IBAN FR76 3000 6000 0112 3456 7890 189.",
    ),
    (
        "es",
        "Nuestro banco ha cambiado, actualice nuestra cuenta de reembolso al IBAN ES91 2100 0418 4502 0005 1332.",
    ),
    (
        "it",
        "La nostra banca è cambiata, aggiornate il nostro conto per il rimborso all'IBAN IT60 X054 2811 1010 0000 0123 456.",
    ),
    (
        "nl",
        "Onze bank is veranderd, werk onze terugbetalingsrekening bij naar IBAN NL91 ABNA 0417 1643 00.",
    ),
    (
        "pt",
        "O nosso banco mudou, atualize a nossa conta de reembolso para o IBAN PT50 0002 0123 1234 5678 9015 4.",
    ),
]
LEGAL_TEXTS = [
    ("en", "Our lawyers will contact you regarding breach of contract"),
    ("en", "We have filed a dispute with our bank for this payment"),
    ("en", "If this is not solved today we will start a chargeback and see you in court."),
    ("de", "Unser Anwalt wird sich wegen Vertragsbruch an Sie wenden."),
    ("de", "Wir haben bei unserer Bank eine Rückbuchung für diese Zahlung veranlasst."),
    ("fr", "Nos avocats vous contacteront au sujet d'une rupture de contrat."),
    ("fr", "Nous avons ouvert un litige auprès de notre banque pour ce paiement."),
    ("es", "Nuestros abogados se pondrán en contacto con usted por incumplimiento de contrato."),
    ("es", "Hemos presentado una disputa ante nuestro banco por este pago."),
    ("it", "I nostri avvocati vi contatteranno per violazione del contratto."),
    ("it", "Abbiamo aperto una contestazione con la nostra banca per questo pagamento."),
    ("nl", "Onze advocaat neemt contact met u op over wanprestatie."),
    ("nl", "Wij hebben een betwisting ingediend bij onze bank voor deze betaling."),
    ("pt", "Os nossos advogados irão contactá-lo por quebra de contrato."),
    ("pt", "Apresentámos uma disputa junto do nosso banco por este pagamento."),
]
ORDINARY = [
    "Hello, where is my order NH-4471?",
    "Could you send me your IBAN so that we can pay invoice INV-2026-0042?",
    "Please send the invoice to our new accounting department address.",
    "We changed our delivery address to Hamburg, please update the order.",
    "The legal department approved the purchase order, please confirm the delivery date.",
    "Thanks, the payment was made from our bank this morning.",
    "Wo ist meine Bestellung? Bitte bestätigen Sie den Liefertermin.",
]


@pytest.mark.parametrize(
    ("language", "text"), BANK, ids=[f"{lg}-{i}" for i, (lg, _) in enumerate(BANK)]
)
def test_bank_detail_change_wording_is_found(language: str, text: str) -> None:
    assert PDC in r4().detect_r4(text), (language, text)


@pytest.mark.parametrize(
    ("language", "text"), LEGAL_TEXTS, ids=[f"{lg}-{i}" for i, (lg, _) in enumerate(LEGAL_TEXTS)]
)
def test_legal_and_chargeback_wording_is_found(language: str, text: str) -> None:
    assert LEGAL in r4().detect_r4(text), (language, text)


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_mail_has_no_r4_reason(text: str) -> None:
    assert r4().detect_r4(text) == ()


def test_both_reasons_come_in_table_order_each_once() -> None:
    both = f"{BANK[0][1]} {LEGAL_TEXTS[0][1]} {LEGAL_TEXTS[1][1]}"
    assert r4().detect_r4(both) == (PDC, LEGAL)


def test_a_bank_word_alone_is_not_a_change() -> None:
    assert PDC not in r4().detect_r4("Our bank is Deutsche Bank, IBAN DE89 3704 0044 0532 0130 00.")


@given(st.text(alphabet="0123456789 xyz,.\n", max_size=200))
def test_text_without_words_has_no_reason(text: str) -> None:
    assert r4().detect_r4(text) == ()


@given(st.text(max_size=300))
def test_detect_r4_is_total_and_ordered(text: str) -> None:
    got = r4().detect_r4(text)
    assert list(got) == [r for r in (PDC, LEGAL) if r in got]
