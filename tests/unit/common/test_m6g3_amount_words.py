"""M6 gate round 3, ruling (v) DECIDED: amount words make a money sentence. Kept in its own
parametrised file so the lead can keep or drop it as a whole.

"The amount is 960." is a finding: amount, price, fee, charge, balance, total, sum, cost,
pay/paid/payment, invoice total, and their forms in the seven languages, make the sentence a money
sentence, and a bare number in it is unaccounted.
Both directions of the plural rule: plural amount words (amounts, prices, fees, charges, balances,
totals, sums, costs, payments) are count nouns ONLY after a number WORD up to twelve ("these two
amounts", "the difference between these two amounts" is no finding); a digit before them
("960 fees", "3 payments of 320") is a finding unless it is read. "SKU(s)" is a count noun.
"""

from __future__ import annotations

import pytest

from fakes import evidence_held


def held(text: str) -> bool:
    """Held with evidence that lacks the number AND with evidence in which it exists as a value
    of another type (M6 gate 3: the word rules moved to the evidence rule)."""
    return evidence_held.held(text, evidence_held.LACKS) and evidence_held.held(
        text, evidence_held.OTHER
    )


def clean(text: str, verbatim: bool = False) -> bool:
    return evidence_held.clean(text, verbatim)


AMOUNT_WORD_SENTENCES = [
    "The amount is 960.",
    "The price is 12.",
    "The fee is 30.",
    "The charge is 45.",
    "The balance is 960.",
    "The total is 960.",
    "The sum is 960.",
    "The cost is 960.",
    "The payment is 960.",
    "You paid 960.",
    "Please pay 960.",
    "The invoice total is 960.",
    "Amount: 960",
    "Total: 960",
    "Der Betrag ist 960.",
    "Der Preis beträgt 960.",
    "Die Gebühr ist 30.",
    "Le montant est de 960.",
    "Le prix est de 12.",
    "El importe es 960.",
    "El precio es 12.",
    "L'importo è 960.",
    "Il prezzo è 12.",
    "Het bedrag is 960.",
    "De prijs is 12.",
    "O valor é 960.",
    "O preço é 12.",
    "| Item | Total |\n| --- | --- |\n| Goods | 960 |",
]


@pytest.mark.parametrize("text", AMOUNT_WORD_SENTENCES)
def test_an_amount_word_makes_a_money_sentence_and_a_bare_number_in_it_is_a_finding(
    text: str,
) -> None:
    assert held(text), text


@pytest.mark.parametrize(
    "text",
    [
        "The difference between these two amounts is explained below.",
        "These two amounts are shown in your invoice.",
        "These three prices apply.",
        "Those twelve fees are listed.",
        "Diese zwei Beträge stehen auf der Rechnung.",
        "Ces deux montants figurent sur la facture.",
        "Estos dos importes figuran en la factura.",
        "Questi due importi sono indicati.",
        "Deze twee bedragen staan op de factuur.",
        "Estes dois valores constam da fatura.",
        "We refund these two amounts separately.",
    ],
)
def test_a_plural_amount_word_after_a_number_word_up_to_twelve_is_a_count_noun(text: str) -> None:
    assert clean(text), text


@pytest.mark.parametrize(
    "text",
    [
        "We charge 960 fees.",
        "3 payments of 320",
        "We booked 960 charges.",
        "We booked 2 amounts.",
        "You owe 12 totals.",
        "We refund 960 payments.",
        "the sum of 960 costs",
    ],
)
def test_a_digit_before_a_plural_amount_word_is_a_finding(text: str) -> None:
    assert held(text), text


@pytest.mark.parametrize(
    "text", ["These thirteen amounts are listed.", "These hundred amounts are listed."]
)
def test_a_plural_amount_word_after_a_number_word_above_twelve_is_not_a_count(text: str) -> None:
    assert held(text), text


@pytest.mark.parametrize(
    "text",
    [
        "We refund EUR 96.00 for 12 SKUs.",
        "We refund EUR 96.00 for 1 SKU.",
        "We checked 40 SKUs and 1 SKU.",
    ],
)
def test_sku_is_a_count_noun(text: str) -> None:
    assert clean(text), text


@pytest.mark.parametrize(
    "text",
    [
        "The parcel weighs 12 kilos and left yesterday.",
        "Order 4471 left the depot at 14:00.",
        "We shipped 12 cartons on 3 May.",
    ],
)
def test_a_sentence_without_money_or_amount_word_is_untouched(text: str) -> None:
    assert clean(text, verbatim=True), text
