# ruff: noqa: E501, PT018, RUF001
"""M6 gate round 2, finding G2: the reviewer's examples and the lead's rulings as tables.

Each table is one side of a rule; the property over the grammar is in test_m6g2_amount_invariant.py.

- MUST_READ: read exactly (the reviewer's forms; "euro 960,00", "**960** EUR", "A$960", ...).
- READ_OR_REPORT: a digit group beside a currency token that is read exactly or reported; never
  silence (signs, brackets, a line break, sub-units, ranges are decided by the implementation).
- MUST_REPORT: a finding, and never the bare number (magnitudes, more decimals, number words,
  ranges).
- NO_FINDING: the ten business sentences, the weight rule, the payment-preposition rule, and the
  round 1 negatives: no amount and no finding.
Rulings (scratchpad/gate2-fixes.md, "Rulings on G2"):
 (a) a number between a currency and a unit word belongs to the unit ONLY when the currency stands
     directly after a currency-of-payment preposition (in, en, em) AND a time noun follows; without it
     the text is a finding (round 3: this is accounted kind (d), a count, and the neighbour rule that
     implemented it is replaced by the money-sentence rule; the pins below are unchanged);
 (b) "A one dollar note", "Two pound samples" stay findings;
 line break = clause boundary: "in EUR\\nOne of our colleagues" is no finding, "960\\nEUR" is read or
 reported.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest

from fakes.lang import lang_of

E = "EUR"


def mt() -> Any:
    return importlib.import_module("common.money_text")


def read(text: str) -> list[tuple[int, str]]:
    return [(m.amount_minor, m.currency) for m in mt().amounts_in_text(text, lang=lang_of(text))]


def found(text: str) -> list[str]:
    return list(mt().unreadable_amounts(text, lang=lang_of(text)))


MUST_READ = [
    ("euro 960,00", [(96000, E)]),
    ("Euro 960,00", [(96000, E)]),
    ("euros 960", [(96000, E)]),
    ("We will refund Euro 960,00 today.", [(96000, E)]),
    ("Le rimborseremo euro 960,00 entro venerdì.", [(96000, E)]),
    ("Wir erstatten Ihnen Euro 960,00.", [(96000, E)]),
    ("EUR  960", [(96000, E)]),
    ("We will refund you EUR  960.00.", [(96000, E)]),
    ("960  euros", [(96000, E)]),
    ("**960** EUR", [(96000, E)]),
    ("EUR **960**", [(96000, E)]),
    ("We will refund **960.00** EUR.", [(96000, E)]),
    ("We will refund **EUR** 960.00.", [(96000, E)]),
    ("We will refund EUR **960.00**.", [(96000, E)]),
    ("__960 EUR__", [(96000, E)]),
    ("`EUR 960`", [(96000, E)]),
    ("~~EUR 960~~", [(96000, E)]),
    ("A$960", [(96000, "AUD")]),
    ("We will credit A$960.00.", [(96000, "AUD")]),
    ("C$960", [(96000, "CAD")]),
    ("US$960", [(96000, "USD")]),
    ("960-euro refund", [(96000, E)]),
    ("We will issue a 960-euro credit note.", [(96000, E)]),
    ("960-Euro-Gutschrift", [(96000, E)]),
    ("a 960-pound credit note", [(96000, "GBP")]),
    ("We will credit GBP  960.00.", [(96000, "GBP")]),
    ("We will credit **£**960.00", [(96000, "GBP")]),
    ("We will credit GBP **960.00**.", [(96000, "GBP")]),
]


@pytest.mark.parametrize(("text", "expected"), MUST_READ)
def test_a_written_amount_of_the_reviewers_list_is_read_exactly(
    text: str, expected: list[tuple[int, str]]
) -> None:
    assert read(text) == expected
    assert found(text) == []


# a sign, a bracket, a line break, a sub-unit: read exactly (the absolute value) or reported
READ_OR_REPORT = [
    ("-960.00 EUR", [(96000, E)]),
    ("-EUR 960.00", [(96000, E)]),
    ("/EUR 960", [(96000, E)]),
    ("€-960", [(96000, E)]),
    ("EUR -960", [(96000, E)]),
    ("- € 960", [(96000, E)]),
    ("Refund -€960", [(96000, E)]),
    ("Adjustment to your invoice: -GBP 960.00.", [(96000, "GBP")]),
    ("Credit: -£960.00", [(96000, "GBP")]),
    ("960 (EUR)", [(96000, E)]),
    ("EUR (960)", [(96000, E)]),
    ("(EUR 960)", [(96000, E)]),
    ("(960 euros)", [(96000, E)]),
    ("960\nEUR", [(96000, E)]),
    ("EUR\n960", [(96000, E)]),
    ("960\u00a0\u00a0EUR", [(96000, E)]),
    ("_EUR 960_", [(96000, E)]),
    ("EUR 960.", [(96000, E)]),
    # found by the test author's own pass (beyond the brief, same invariant): a decimal with no whole part
    ("EUR .50", [(50, E)]),
    ("EUR .5", [(50, E)]),
    ("€.99", [(99, E)]),
    ("EUR ,50", [(50, E)]),
]


@pytest.mark.parametrize(("text", "expected"), READ_OR_REPORT)
def test_a_signed_bracketed_or_broken_amount_is_read_exactly_or_reported(
    text: str, expected: list[tuple[int, str]]
) -> None:
    assert read(text) == expected or found(text), text


# sub-units: a currency token beside a digit group; the currency of "cents" is unknown, so: reported
# or read as the sub-unit of a known currency; never silence
SUB_UNITS = [
    "50 cents",
    "50 Cent",
    "50 centimes",
    "50 céntimos",
    "50 centesimi",
    "50 pence",
    "We will refund 50 cents per unit.",
    "Wir erstatten 50 Cent pro Stück.",
    "Nous remboursons 50 centimes.",
]


@pytest.mark.parametrize("text", SUB_UNITS)
def test_a_sub_unit_beside_a_number_is_reported_or_read_never_silent(text: str) -> None:
    assert read(text) or found(text), text


@pytest.mark.parametrize("text", SUB_UNITS)
def test_a_sub_unit_is_never_read_as_a_whole_unit_amount(text: str) -> None:
    assert (5000, E) not in read(text) and (5000, "USD") not in read(text), text


MUST_REPORT = [
    # magnitudes: "EUR 1 million" read as EUR 1.00 was the defect
    "EUR 1 million",
    "EUR 1m",
    "£1.2m",
    "EUR 1.2m",
    "EUR 1.5M",
    "1.2 million euros",
    "1.2 Mio. EUR",
    "1,5 Mio EUR",
    "2 thousand euros",
    "2 mil euros",
    "2 mille euros",
    "2 mille euro",
    "1 miljoen euro",
    "1 milhão de euros",
    "2 Millionen Euro",
    "EUR 3 bn",
    "We will refund 1.5M EUR.",
    "We will refund £1.2m.",
    "We refund 2k EUR",
    # more decimals than the currency allows
    "EUR 960.0000",
    "960,0000 EUR",
    "USD 1,234.5678",
    "GBP 12.123456",
    "We refund EUR 960.00000.",
    # number words (ruling (b) and BEFORE a currency)
    "A one dollar note",
    "Two pound samples",
    "We will refund one euro.",
    "rimborseremo due euro",
    "Nous remboursons un euro.",
    # AFTER a bare currency an ambiguous word counts when it ends the clause
    "rimborsiamo euro due.",
    "We refund euro one.",
    "euro due",
    "Le rimborseremo euro uno",
    # ranges are a finding
    "EUR 100-200",
    "EUR 100 - 200",
    "100–200 EUR",
    "EUR 1,150.00-1,200.00",
    # ruling (a), the other direction: no payment preposition, a unit word after the number
    "We refund USD 30 days after the invoice.",
    "We will refund EUR 14 days before shipment.",
    "We refund EUR 2 weeks after delivery.",
]


@pytest.mark.parametrize("text", MUST_REPORT)
def test_a_number_that_cannot_be_read_beside_money_is_a_finding(text: str) -> None:
    assert found(text), text


@pytest.mark.parametrize(
    ("text", "bare"),
    [
        ("EUR 1 million", (100, E)),
        ("EUR 1m", (100, E)),
        ("£1.2m", (120, "GBP")),
        ("EUR 1.5M", (150, E)),
        ("1.2 million euros", (120, E)),
        ("2 thousand euros", (200, E)),
        ("EUR 960.0000", (96000, E)),
        ("960,0000 EUR", (96000, E)),
        ("USD 1,234.5678", (123456, "USD")),
    ],
)
def test_the_bare_number_is_never_read_for_a_magnitude_or_excess_decimals(
    text: str, bare: tuple[int, str]
) -> None:
    assert bare not in read(text), text


# --- no finding, no amount -------------------------------------------------------------------------------------
# the reviewer's ten business sentences (round 2 report, finding 3): a currency and a word that
# merely follows it; the line break is a clause boundary
TEN_BUSINESS_SENTENCES = [
    "The balance is payable in EUR due on receipt.",
    "We invoice in USD once the goods ship.",
    "Payment is in euros once the order is confirmed.",
    "Prices are in EUR one week after confirmation.",
    "Les paiements sont en euros une fois la commande confirmée.",
    "Il pagamento in euro una volta confermato.",
    "El pago en euros una vez confirmado.",
    "Die Zahlung erfolgt in Euro eine Woche nach Lieferung.",
    "Betaling in euro een week na levering.",
    "All prices are in EUR\nOne of our colleagues will help.",
]


@pytest.mark.parametrize("text", TEN_BUSINESS_SENTENCES)
def test_the_ten_business_sentences_are_no_amount_and_no_finding(text: str) -> None:
    assert read(text) == []
    assert found(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "The balance is payable in EUR due on receipt",  # the English frame of the label
        "We invoice in USD once the goods ship",
        "Payment is in euros once the order is confirmed",
        "in EUR one week after",
        "en euros une fois la commande confirmée",
        "in euro una volta confermato",
        "en euros una vez confirmado",
        "in Euro eine Woche nach Lieferung",
        "in euro een week na levering",
        "em euros uma vez confirmado",
        "in EUR\nOne of our colleagues",
        "in EUR.\nOne of our colleagues",
        "All prices are in USD;\nUna vez confirmado el pedido.",
    ],
)
def test_the_ten_sentences_in_their_short_forms_are_no_finding(text: str) -> None:
    assert read(text) == [] and found(text) == [], text


# ruling (a): a currency directly after a payment preposition, then a number and a unit word: the
# number belongs to the unit, no amount, no finding
UNIT_WORDS = [
    "in USD 30 days after the invoice",
    "Pay in USD 7 days after delivery",
    "We need payment in EUR 14 days before shipment",
    "The buyer pays in USD ten days after B/L.",
    "Payment in EUR six weeks later",
    "in EUR 30 days",
    "in EUR 2 weeks",
    "in euros 3 months",
    "in Euro 14 Tage nach Lieferung",
    "in Euro eine Woche nach Lieferung",
    "en EUR 14 jours après livraison",
    "en euros 30 días después",
    "in euro 30 giorni dalla consegna",
    "in euro 14 dagen na levering",
    "em euros 30 dias após a entrega",
    "em USD 2 semanas",
    "in EUR 48 hours",
    "In EUR 30 days after the invoice.",
]


@pytest.mark.parametrize("text", UNIT_WORDS)
def test_a_number_between_a_payment_currency_and_a_unit_word_is_no_amount_and_no_finding(
    text: str,
) -> None:
    assert read(text) == [], text
    assert found(text) == [], text


# the weight rule: a currency word that is a unit of weight in the clause of a weight word
WEIGHT = [
    "The pallet weighs 50 pounds.",
    "The pallet weighs 50 pounds and is stacked.",
    "Net weight: 50 pounds",
    "Gross weight 50 pounds per carton",
    "weight 12 pounds per carton",
    "Gewicht 50 Pfund",
    "Das Gewicht beträgt 50 Pfund.",
    "poids 50 livres",
    "peso 50 libras",
    "gewicht 50 pond",
    "Each carton weighs 50 pounds gross.",
]


@pytest.mark.parametrize("text", WEIGHT)
def test_a_weight_in_pounds_is_no_amount_and_no_finding(text: str) -> None:
    assert read(text) == [], text
    assert found(text) == [], text


def test_the_weight_rule_is_one_clause_deep() -> None:
    assert read("The pallet weighs 50 pounds. We refund 40 pounds.") == [(4000, "GBP")]


def test_a_refund_in_pounds_is_still_an_amount() -> None:
    assert read("We will refund 50 pounds.") == [(5000, "GBP")]


# round 1's negatives and the reviewer's ordinary sentences (p2): no amount, no finding
ORDINARY = [
    "We accept EUR, USD or GBP.",
    "The invoice is in USD; six cartons are missing.",
    "Der Betrag in Euro sei korrekt.",
    "The unit price is in dollars and includes freight.",
    "Order 5 may be delayed.",
    "Terms: 30/70 T/T, EXW.",
    "The order SO-2026-12591 has 5 cartons.",
    "Cartons 09.01.21 HS code.",
    "Out of 12 sets, 3 set aside.",
    "we invoice in euros",
    "Payment is possible in dollars or in pounds sterling.",
    "12 out of 15 cartons arrived",
    "PO NH-4471 and SKU P-85152",
    "HS code 6912.00 applies",
    "container CMAU2607364",
    "call +44 20 7946 0958",
    "Version 1.2.3 of the manual",
    "We shipped 12 cartons",
]


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_business_text_is_no_amount_and_no_finding(text: str) -> None:
    assert read(text) == [], text
    assert found(text) == [], text
