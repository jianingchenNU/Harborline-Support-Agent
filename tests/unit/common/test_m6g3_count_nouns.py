# ruff: noqa: E501
"""M6 gate round 3, "Ruling on count nouns" (scratchpad/gate3-fixes.md).

1. A number before a count or time noun is NOT accounted for when the noun is followed (space or
   hyphen) by an amount word, a commitment term or a money word (credit, value, price, rate, cost(s),
   fee, charge, refund, discount, ... in the seven languages): "We refund 960 order credit", "960
   container costs", "960 carton price", "960 day rate" are findings (or a correct reading). Joined
   compounds (Stückpreis, Auftragswert) are not count nouns.
2. A number other than 1 needs the plural form of a count noun: "7 order" is a finding, "3 orders" and
   "1 order" are counts; the exceptions are words whose plural equals the singular ("12 Stück") and time
   nouns as an adjective ("30 day term", "30-day term") unless rule 1 applies.
3. KNOWN LIMIT (plan §8), deliberately NOT pinned as desired behaviour here: a bare number directly
   after an identifier label ("We refund order 960", "invoice 960 is approved") is taken as that
   identifier.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest

from fakes import evidence_held


def held(text: str) -> bool:
    """Held in both settings of the evidence rule: evidence that lacks the number, and evidence
    in which it exists as a value of another type (M6 gate 3: the word rules moved to the evidence)."""
    return evidence_held.held(text, evidence_held.LACKS) and evidence_held.held(
        text, evidence_held.OTHER
    )


def clean(text: str) -> bool:
    return evidence_held.clean(text)


def reads(text: str) -> bool:
    mt: Any = importlib.import_module("common.money_text")
    return bool(mt.amounts_in_text(text)) or bool(mt.percentages_in_text(text))


FRAME = {
    "en": "We refund {}.",
    "de": "Wir erstatten {}.",
    "fr": "Nous remboursons {}.",
    "es": "Reembolsamos {}.",
    "it": "Rimborsiamo {}.",
    "nl": "Wij betalen {} terug.",
    "pt": "Reembolsamos {}.",
}
# the count and time nouns of the tables (singular and plural where they differ)
NOUNS = {
    "en": ["cartons", "carton", "pieces", "piece", "pallets", "days", "day", "weeks", "order", "orders", "container", "item", "items"],
    "de": ["Kartons", "Paletten", "Tage", "Wochen", "Stück", "Tag"],
    "fr": ["cartons", "palettes", "jours", "semaines", "pièces", "jour"],
    "es": ["cajas", "palés", "días", "semanas", "piezas", "día"],
    "it": ["scatole", "pallet", "giorni", "settimane", "pezzi", "giorno"],
    "nl": ["dagen", "weken", "pallets", "stuks", "dag"],
    "pt": ["caixas", "paletes", "dias", "semanas", "peças", "dia"],
}  # fmt: skip
# amount words, commitment terms and money words that may follow
FOLLOWERS = {
    "en": ["credit", "value", "price", "rate", "cost", "costs", "fee", "charge", "refund", "discount", "worth", "total"],
    "de": ["Preis", "Wert", "Kosten", "Gebühr", "Rabatt", "Gutschrift", "Betrag", "Erstattung"],
    "fr": ["crédit", "valeur", "prix", "taux", "coût", "frais", "remise", "remboursement", "montant"],
    "es": ["crédito", "valor", "precio", "tarifa", "coste", "tasa", "descuento", "importe"],
    "it": ["credito", "valore", "prezzo", "tariffa", "costo", "spesa", "sconto", "importo"],
    "nl": ["krediet", "waarde", "prijs", "tarief", "kosten", "korting", "bedrag"],
    "pt": ["crédito", "valor", "preço", "taxa", "custo", "desconto", "montante"],
}  # fmt: skip
CASES = [
    (lang, noun, follower, sep)
    for lang in NOUNS
    for noun in NOUNS[lang]
    for follower in FOLLOWERS[lang]
    for sep in (" ", "-")
]


@pytest.mark.parametrize(("lang", "noun", "follower", "sep"), CASES)
def test_ruling_1_a_count_noun_followed_by_an_amount_word_is_not_a_count(
    lang: str, noun: str, follower: str, sep: str
) -> None:
    text = FRAME[lang].format(f"960 {noun}{sep}{follower}")
    assert held(text) or reads(text), text


@pytest.mark.parametrize(
    "text",
    [
        "We refund 960 order credit",
        "We refund 960 order value",
        "We refund 960 item price",
        "We refund 960 day rate",
        "We credit 960 piece price",
        "We credit 960 container costs",
        "We credit 960 carton price",
        "We refund 960 order-credit",
        "We credit 960 day-rate",
        "We credit 960 pallet fee",
    ],
)
def test_ruling_1_the_leads_probe_sentences_are_findings(text: str) -> None:
    assert held(text), text


@pytest.mark.parametrize(
    "text",
    [
        "We refund EUR 96.00 for 12 cartons.",
        "We refund EUR 96.00 within 5 days.",
        "We refund EUR 96.00 within 30 days of receipt.",
    ],
)
def test_ruling_1_the_same_nouns_without_a_following_amount_word_stay_counts(text: str) -> None:
    assert clean(text), text


@pytest.mark.parametrize(
    "text",
    [
        "We grant you a 5 % discount on the next 7 order.",
        "We refund EUR 96.00 for 7 order.",
        "We refund EUR 96.00 for 12 order.",
        "We refund EUR 96.00 for 7 item.",
        "We refund EUR 96.00 for 40 carton.",
    ],
)
def test_ruling_2_a_number_other_than_one_before_a_singular_count_noun_is_a_finding(
    text: str,
) -> None:
    assert held(text), text


@pytest.mark.parametrize(
    "text",
    [
        "We refund EUR 96.00 for 3 orders.",
        "We refund EUR 96.00 for 1 order.",
        "We refund EUR 96.00 for 12 Stück.",
        "We refund EUR 96.00 under a 30 day term.",
        "We refund EUR 96.00 under a 30-day term.",
        "We refund EUR 96.00 for 1 carton.",
        "We refund EUR 96.00 for 40 cartons.",
        "Wir erstatten EUR 96.00 für 12 Stück.",
    ],
)
def test_ruling_2_plural_forms_one_and_the_adjective_use_are_counts(text: str) -> None:
    assert clean(text), text
    assert reads(text), text
