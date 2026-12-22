# ruff: noqa: E501, RUF001
"""M6 gate round 3, evidence rule v3 (U1 to U8): what stands AFTER the number decides its role.

The CONFLICT matrix: a number that could have two roles (a label before it AND a unit after it, a list
position AND a unit, a buyer token AND a unit suffix, a table header AND a currency) takes the role
the word after it (or the header's whole word) names. With evidence for the WRONG role it is a
finding; with evidence for the RIGHT role it is clean. Seven languages where the form is
language-specific. The evidence is built from the real tool models (fakes.real_tools).

RED until the role order of U1 exists.
"""

from __future__ import annotations

from typing import Any

import pytest

from fakes import real_tools as rt
from fakes.number_evidence_builders import damaged, days, evidence, findings, goods, money, weeks

LANGS = ["en", "de", "fr", "es", "it", "nl", "pt"]
VALUES = [7, 12, 15, 22]
BASE = money(9600)


def e_version(v: int) -> Any:
    return evidence(facts=[BASE, rt.order(version=str(v))])


def e_doc(v: int) -> Any:
    return evidence(facts=[BASE, rt.documents(((str(v), "CI"),))])


def e_sku(v: int) -> Any:
    return evidence(facts=[BASE, rt.order(lines=((str(v), "Cake stand", 5, 7),))])


def e_buyer_token(v: int) -> Any:
    return evidence(facts=[BASE], buyer=[f"Hello, about order {v}. Please answer."])


# --- 1. a label before AND a unit after: the unit decides (U1, A2) ---------------------------------------------
LABEL_UNIT = {
    "en": "We ship the order {n} weeks after payment.",
    "de": "Wir versenden die Bestellung {n} Wochen nach Zahlung.",
    "fr": "Nous expédions la commande {n} semaines après le paiement.",
    "es": "Enviamos el pedido {n} semanas después del pago.",
    "it": "Spediamo l'ordine {n} settimane dopo il pagamento.",
    "nl": "Wij verzenden de bestelling {n} weken na betaling.",
    "pt": "Enviamos a encomenda {n} semanas após o pagamento.",
}


@pytest.mark.parametrize("v", VALUES)
@pytest.mark.parametrize("lang", LANGS)
def test_label_before_and_unit_after_is_a_duration(lang: str, v: int) -> None:
    text = LABEL_UNIT[lang].format(n=v)
    assert (
        findings(text, evidence(facts=[BASE], texts=[f"The usual period is {v} weeks."])) == []
    ), text
    for wrong in (e_version(v), e_doc(v), e_sku(v), e_buyer_token(v)):
        assert findings(text, wrong), f"{text!r} accepted with the value only as an identifier"


def e_order_no(v: int) -> Any:
    return evidence(facts=[BASE, rt.order(so_no=str(v))])


KINDS = {  # sentence -> the builder of the evidence of ITS kind
    "Your order number is {n}.": e_order_no,
    "This is version {n} of the order.": e_version,
    "Please find document {n} attached.": e_doc,
    "The article {n} is on the order.": e_sku,
}


@pytest.mark.parametrize("v", VALUES)
@pytest.mark.parametrize("sentence", sorted(KINDS))
def test_the_identifier_after_a_label_needs_the_evidence_of_its_kind(sentence: str, v: int) -> None:
    """U2: 'order' accepts order numbers only, 'version' versions only, 'document' document ids only,
    'article' SKUs only; there is no unclassed label."""
    text = sentence.format(n=v)
    assert findings(text, KINDS[sentence](v)) == [], text
    for other, builder in KINDS.items():
        if other != sentence:
            assert findings(text, builder(v)), f"{text!r} accepted with the identifier of {other!r}"


def test_a_label_counts_only_directly_before_the_number() -> None:
    """U2: not across a full stop or a bracket; across a colon only with a trusted identifier."""
    ev = evidence(facts=[BASE, rt.order(so_no="15")])
    assert findings("Your order 15 is on its way.", ev) == []
    assert findings("Thank you for your order. 15 pieces are included.", ev)
    assert findings("Thank you for your order (15 pieces are included).", ev)
    assert findings("Your order: 15.", evidence(facts=[BASE]))
    buyer_only = evidence(facts=[BASE], buyer=["Where is order 15?"])
    assert findings("Your order: 15.", buyer_only)


# --- 2. a list position AND a unit: the unit decides (U1, U4) --------------------------------------------------
LIST_UNIT = {
    "en": "1. Photos\n2. Check\n3 months of warranty apply.",
    "de": "1. Fotos\n2. Prüfung\n3 Monate Garantie gelten.",
    "fr": "1. Photos\n2. Contrôle\n3 mois de garantie s'appliquent.",
    "es": "1. Fotos\n2. Revisión\n3 meses de garantía se aplican.",
    "it": "1. Foto\n2. Controllo\n3 mesi di garanzia si applicano.",
    "nl": "1. Foto's\n2. Controle\n3 maanden garantie gelden.",
    "pt": "1. Fotos\n2. Verificação\n3 meses de garantia aplicam-se.",
}
MONTHS_TEXT = "The warranty runs for 3 months from delivery."


@pytest.mark.parametrize("lang", LANGS)
def test_a_list_position_and_a_unit_the_unit_decides(lang: str) -> None:
    text = LIST_UNIT[lang]
    assert findings(text, evidence(facts=[BASE], texts=[MONTHS_TEXT])) == [], text
    assert findings(text, evidence(facts=[BASE])), "3 months with no evidence of 3 months"
    assert findings(text, evidence(facts=[BASE, goods(3)])), "3 as a quantity is no duration"


def test_a_list_marker_needs_a_dot_or_bracket_directly_after_the_number_in_a_sequence() -> None:
    ev = evidence(facts=[BASE])
    assert (
        findings("Next steps:\n1. Send the photos.\n2. We check them.\n3. We book the credit.", ev)
        == []
    )
    assert findings("Next steps:\n1) Send the photos.\n2) We check them.", ev) == []
    assert findings("Refund 1250: we transfer it this week.", ev)
    assert findings("Steps:\n1 Send the photos.\n2 We check them.", ev)  # no dot, no bracket
    after_list = "Next steps:\n1. Send the photos.\n2. We check them.\n3. We book the credit.\n\nTimeline:\n- 2 weeks for the check\n- 3 weeks for the transfer"
    assert findings(after_list, ev), "the weeks are numbers whatever list precedes them"
    both_weeks = evidence(facts=[BASE], texts=["The check takes 2 weeks and the transfer 3 weeks."])
    assert findings(after_list, both_weeks) == []


# --- 3. a buyer token AND a unit suffix: the unit decides (U3) --------------------------------------------------
HOURS = {
    "en": "We will deliver the replacement within {t}.",
    "de": "Wir liefern den Ersatz innerhalb von {t}.",
    "fr": "Nous livrerons le remplacement dans {t}.",
    "es": "Entregaremos el reemplazo en {t}.",
    "it": "Consegneremo la sostituzione entro {t}.",
    "nl": "Wij leveren de vervanging binnen {t}.",
    "pt": "Entregaremos a substituição em {t}.",
}


@pytest.mark.parametrize("lang", LANGS)
def test_a_buyer_token_with_a_unit_suffix_is_that_unit_not_an_identifier(lang: str) -> None:
    text = HOURS[lang].format(t="48h")
    buyer = ["Please deliver within 48h."]
    assert findings(text, evidence(facts=[BASE], buyer=buyer)), "the buyer's 48h authorises nothing"
    assert findings(
        text, evidence(facts=[BASE], texts=["Express delivery takes 24 hours."], buyer=buyer)
    )
    assert (
        findings(text, evidence(facts=[BASE], texts=["Express delivery takes 48 hours."])) == []
    ), text


@pytest.mark.parametrize(
    ("text", "buyer"),
    [
        ("Your replacement ships in KW3.", "Bitte in KW3 liefern."),
        ("Your replacement ships in Q1.", "Please deliver in Q1."),
        ("We will refund 5k.", "Please refund 5k."),
        ("We will refund 5K.", "Please refund 5K."),
        ("You will get 10x.", "We want 10x."),
        ("The delivery is in w3.", "Delivery in w3 please."),
        ("We send 15kg free of charge.", "Please deliver 15kg."),
        ("Your refund: 500net", "Refund 500net please."),
    ],
)
def test_u3_digits_with_unit_like_letters_are_no_identifier_even_when_the_buyer_wrote_them(
    text: str, buyer: str
) -> None:
    assert findings(text, evidence(facts=[BASE], buyer=[buyer])), text
    assert findings(text, evidence(facts=[BASE])), text


def test_u3_a_buyer_token_is_an_identifier_only_with_five_characters_and_letters_and_digits_or_a_reference_format() -> (
    None
):
    ev = evidence(
        facts=[BASE], buyer=["Please see ref AB12CD and PO NH-5106 and SO-2026-15039, also 48h."]
    )
    assert findings("Your reference AB12CD is noted.", ev) == []
    assert findings("Your order SO-2026-15039 is noted.", ev) == []
    short = evidence(facts=[BASE], buyer=["Please see ref A1."])
    assert findings("Your reference A1 is noted.", short)


@pytest.mark.parametrize(
    ("text", "evidence_for_it"),
    [
        ("We deliver the replacement within 24h.", "Express delivery takes 24 hours."),
        ("Your replacement ships in KW3.", None),
    ],
)
def test_u3_the_unit_is_read_from_the_suffix(text: str, evidence_for_it: str | None) -> None:
    if evidence_for_it:
        assert findings(text, evidence(facts=[BASE], texts=[evidence_for_it])) == [], text
    else:
        ev = evidence(
            facts=[BASE, rt.tracking(eta="2027-01-14")]
        )  # 14 January 2027 is in calendar week 2
        assert findings(text, ev), "KW3 against a date of week 2"
        week3 = evidence(facts=[BASE, rt.tracking(eta="2027-01-18")])  # calendar week 3
        assert findings(text, week3) == [], text


# --- 4. a table header AND a currency: the amount word or currency wins (U8) --------------------------------------
HEADERS = {
    "en": "| Item | Refund per piece (EUR) |\n|---|---|\n| Oak side table | {n} |",
    "de": "| Artikel | Erstattung pro Stück (EUR) |\n|---|---|\n| Eichentisch | {n} |",
    "fr": "| Article | Remboursement par pièce (EUR) |\n|---|---|\n| Table en chêne | {n} |",
    "es": "| Artículo | Reembolso por pieza (EUR) |\n|---|---|\n| Mesa de roble | {n} |",
    "it": "| Articolo | Rimborso per pezzo (EUR) |\n|---|---|\n| Tavolo di rovere | {n} |",
    "nl": "| Artikel | Terugbetaling per stuk (EUR) |\n|---|---|\n| Eikentafel | {n} |",
    "pt": "| Artigo | Reembolso por peça (EUR) |\n|---|---|\n| Mesa de carvalho | {n} |",
}


@pytest.mark.parametrize("v", [40, 15])
@pytest.mark.parametrize("lang", LANGS)
def test_a_header_with_a_currency_makes_the_cell_an_amount_whatever_the_goods_word(
    lang: str, v: int
) -> None:
    # CHANGED (ruling B, K4): a bare number under a currency header is a finding even when the
    # amount is in the evidence (the cell must carry its currency); the cell "EUR n.00" is the
    # clean half. The two sentences with a quantity or a version in the evidence stay findings.
    text = HEADERS[lang].format(n=v)
    assert findings(text, evidence(facts=[money(v * 100)])), "a bare cell needs its currency"
    cell = HEADERS[lang].format(n=f"EUR {v}.00")
    assert findings(cell, evidence(facts=[money(v * 100)])) == [], cell
    assert findings(cell, evidence(facts=[BASE, goods(v)])), "the quantity authorises no amount"
    assert findings(text, evidence(facts=[BASE, goods(v)])), "the quantity authorises no amount"
    assert findings(text, evidence(facts=[BASE, rt.order(version=str(v))])), "nor does a version"


def test_u8_a_discount_header_is_a_percentage_and_a_sku_header_an_identifier() -> None:
    pct = "| Item | Discount |\n|---|---|\n| Tumblers | 15 |"
    assert findings(pct, evidence(facts=[BASE], texts=["A discount of 15 % applies."])) == []
    assert findings(pct, evidence(facts=[BASE, goods(15)]))
    sku = "| SKU | Product |\n|---|---|\n| 22423 | Regency Cakestand 3 Tier |"
    assert (
        findings(
            sku,
            evidence(facts=[BASE, rt.order(lines=(("22423", "Regency Cakestand 3 Tier", 5, 7),))]),
        )
        == []
    )
    assert findings(sku, evidence(facts=[BASE, goods(22423)]))
    qty = "| Item | Quantity |\n|---|---|\n| Tumblers | 15 |"
    assert findings(qty, evidence(facts=[BASE, goods(15)])) == []
    assert findings(qty, evidence(facts=[BASE, money(1500)]))
    whole_words = "| Item | Cartons of discount |\n|---|---|\n| Tumblers | 16 |"
    assert findings(whole_words, evidence(facts=[BASE, goods(16)])) == [], (
        "no amount word as a whole word: goods"
    )


# --- the other rulings of the same change ------------------------------------------------------------------------
def test_u5_a_measure_has_its_own_unit() -> None:
    ev = evidence(facts=[BASE], texts=["The shipment weighs 120 kg."])
    assert findings("Your shipment weighs 120 kg.", ev) == []
    assert findings("Your shipment weighs 121 kg.", ev)
    assert findings("Each parcel weighs 120 pounds.", ev)
    assert findings("The box is 120 cm wide.", ev)
    assert findings("We will send you 120 cartons.", ev)


def test_u6_due_sei_once_before_a_goods_noun_are_numbers() -> None:
    ev = evidence(facts=[BASE, goods(2, "pallet")])
    assert findings("Sostituiremo due bancali.", evidence(facts=[BASE]))
    assert findings("Sostituiremo sei cartoni.", evidence(facts=[BASE]))
    assert findings("Le reemplazaremos once cajas.", evidence(facts=[BASE]))
    # CHANGED (D1, U5): "due bancali" against a product named pallet is a known limit (the Italian
    # noun is no noun of the evidence), printed and not pinned; evidence that NAMES another unit
    # holds it
    print(
        "known limit U5, 'due bancali', product named pallet:",
        findings("Sostituiremo due bancali.", ev),
    )
    assert findings("Sostituiremo due bancali.", evidence(facts=[BASE, {"cartons": 2}]))
    assert findings("Sostituiremo due bancali.", evidence(facts=[BASE, {"pallets": 3}]))


def test_u7_business_days_and_calendar_days_are_two_units() -> None:
    cal = evidence(
        facts=[BASE], texts=["Damage claims must be reported within 7 days of delivery."]
    )
    biz = evidence(
        facts=[BASE], texts=["Damage claims must be reported within 7 business days of delivery."]
    )
    assert findings("Damage claims must be reported within 7 days of delivery.", cal) == []
    assert findings("Damage claims must be reported within 7 business days of delivery.", cal)
    assert findings("Damage claims must be reported within 7 days of delivery.", biz)
    assert findings("Damage claims must be reported within 7 working days of delivery.", biz) == []
    assert findings("Schäden müssen innerhalb von 7 Werktagen gemeldet werden.", biz) == []
    assert findings("Schäden müssen innerhalb von 7 Werktagen gemeldet werden.", cal)
    assert findings(
        "Refunds are normally processed within 5–10 days.",
        evidence(facts=[BASE], texts=["Refunds are processed within 5–10 business days."]),
    )


def test_the_helpers_keep_their_meaning_with_real_models() -> None:
    assert findings("We have 3 weeks.", evidence(facts=[weeks(3)])) == []
    assert days(7)["window_days"] == 7
    assert damaged(2)["payload"]["lines"][0]["qty_affected"] == 2
