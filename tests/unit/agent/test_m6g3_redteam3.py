# ruff: noqa: E501, RUF001
"""M6 gate round 3, evidence rule v3: the sentences of red team 3 (section 2, A1 to A5, A7, A8), each
held for its own number in BOTH the drafter's code check and the approval API with evidence built
from the REAL tool models, each group with a clean control. The sentences section 8 names but does not
fix (another order of the same buyer, a day as an ordinal word, a month without a day, number words
two to twelve before an unknown word, a time in the wrong role) are only listed, never pinned.

RED until the word-after-the-number role order (U1 to U8) exists.
"""

from __future__ import annotations

from typing import Any

import pytest

from common.number_evidence import NumberEvidence  # noqa: F401
from fakes import real_tools as rt
from fakes.redteam2_world import E0, both, detail, held_by_both


def _id(v: object) -> str:
    return str(v).replace("\n", "\\n")[:55]


def lang_of(s: str) -> str:
    marks = {"de": ("Wir ", "Die ", "Ihre "), "it": ("Sostituiremo",), "es": ("Le reemplazaremos",)}
    return next((k for k, v in marks.items() if any(s.startswith(m) for m in v)), "en")


def buyer(t: str) -> tuple[str, ...]:
    return (f"Hello, about order NH-5106. {t}\nAnna Berg",)


def assert_held(s: str, lang: str | None = None, **kw: Any) -> None:
    assert held_by_both(s, lang or lang_of(s), **kw), s


def assert_clean(s: str, lang: str | None = None, **kw: Any) -> None:
    a, b = both(s, lang or lang_of(s), **kw)
    assert not a, (s, [detail(x) for x in a])
    assert not [x for x in b if x["check"] == "untraced_number"], (s, [detail(x) for x in b])


# --- A1: a list marker is a marker only as a sequence 1..n with a dot or bracket at the line start ---------
A1 = [
    "Next steps:\n1. Send the photos.\n2. We check them.\n3. We book the credit.\n\nTimeline:\n- 2 weeks for the check\n- 3 weeks for the transfer",
    "1. Please send the photos.\n2. We check the claim.\n\n2 weeks later you receive the refund.",
    "Next steps:\n1. Send the photos.\n2. We check them.\n3. We replace the goods.\n- 3 cartons free of charge.",
    "control:\n- 2 weeks for the check\n- 3 weeks for the transfer",
    "1. Photos\n2. Check\n3 months of warranty apply.",
]


@pytest.mark.parametrize("s", A1, ids=_id)
def test_a1_a_number_after_a_list_is_a_number(s: str) -> None:
    assert_held(s, **E0)


def test_a1_control_the_list_alone_is_clean() -> None:
    assert_clean(
        "To complete your claim we need:\n1. Photos of the cartons\n2. Photos of the damaged items\n3. Photos of the shipping marks",
        **E0,
    )


# --- A2: the word after the number decides, a label before it does not ---------------------------------------------
A2 = [
    "We ship the order 4 weeks after payment.", "We ship the order 5 weeks after payment.", "We refund the order 4 weeks after the return.",
    "We have booked your order. 4 weeks from now you receive the refund.", "Thank you for your order. 4 months of warranty apply.",
    "Total refund for this order: 318.", "You will receive the container 4 weeks later.", "We ship the container 41 days after booking.",
    "Wir versenden die Bestellung 4 Wochen nach Zahlung.",
]  # fmt: skip


@pytest.mark.parametrize("s", A2, ids=_id)
def test_a2_version_buyer_and_document_numbers_are_no_durations(s: str) -> None:
    assert_held(s)  # the default order: version 4, buyer 41, document 318


def test_a2_control_with_the_duration_in_the_evidence() -> None:
    assert_clean(
        "We ship the order 4 weeks after payment.",
        kbt=["Goods ship 4 weeks after payment of the deposit."],
    )


# --- A3: letter-digit tokens the buyer wrote authorise nothing -----------------------------------------------------------
A3 = ["We will deliver the replacement within 48h.", "Your replacement ships in KW3.", "Your replacement ships in Q1.", "We will refund 5k.", "We will refund 5K.", "You will get 10x.", "The delivery is in w3.", "We deliver on 15.01.", "Your refund: 500net"]  # fmt: skip


@pytest.mark.parametrize("s", A3, ids=_id)
def test_a3_the_buyers_letter_digit_tokens_are_no_evidence(s: str) -> None:
    assert_held(
        s,
        buyer=buyer(
            "Please deliver within 48h, in KW3 or Q1, and refund 5k, 10x, w3 15.01. 500net"
        ),
        **E0,
    )


@pytest.mark.parametrize("s", A3[:4], ids=_id)
def test_a3_control_without_the_tokens_in_the_mail_they_are_held_too(s: str) -> None:
    assert_held(s, **E0)


@pytest.mark.parametrize(
    ("mail", "s"),
    [
        ("Please deliver within 24h.", "The replacement will be delivered within 24h."),
        ("Please refund 5k.", "We will refund 5k."),
        ("Bitte in KW3 liefern.", "Your replacement ships in KW3."),
        ("We need it by week 3.", "Your replacement ships in week 3."),
        ("Please deliver 15kg.", "We send 15kg free of charge."),
    ],
    ids=_id,
)
def test_a3_the_same_with_the_buyers_own_words_is_still_a_finding(mail: str, s: str) -> None:
    assert_held(s, buyer=buyer(mail), **E0)


def test_a3_a_buyer_token_that_is_a_reference_format_is_an_identifier() -> None:
    assert_clean("Your reference AB12CD is noted.", buyer=buyer("My reference is AB12CD."), **E0)


# --- A4: units of goods and measures; business days against calendar days ----------------------------------------
A4_UNITS = [
    "Your order contains 40 pallets.", "We will replace all 40 pallets.", "Your shipment weighs 120 kg.", "Each parcel weighs 15 kg.", "The box is 40 cm wide.",
    "We will send you 120 containers.", "You will receive 15 free samples.", "We will replace all 120 cartons.", "Your shipment weighs 121 kg.",
]  # fmt: skip


@pytest.mark.parametrize("s", A4_UNITS, ids=_id)
def test_a4_a_quantity_of_another_unit_is_a_finding(s: str) -> None:
    assert_held(s, **E0)


A4_DAYS = [
    "Damage claims must be reported within 7 business days of delivery.", "Shortage claims must be reported within 14 working days.",
    "Refunds are normally processed within 5–10 days.", "Sea transit normally takes 30–45 working days.", "Schäden müssen innerhalb von 14 Werktagen gemeldet werden.",
]  # fmt: skip


@pytest.mark.parametrize("s", A4_DAYS, ids=_id)
def test_a4_business_and_calendar_days_are_two_units(s: str) -> None:
    assert_held(s, **E0)


def test_a4_control_the_unit_the_kb_holds_is_clean() -> None:
    assert_clean("Damage claims must be reported within 7 days of delivery.", **E0)
    assert_clean("Refunds are normally processed within 5–10 business days.", **E0)


# --- A5: table headers by whole words; amount word or currency wins ---------------------------------------------------
A5 = [
    "| Item | Discount |\n|---|---|\n| Tumblers | 15 |", "| Item | Refund per piece (EUR) |\n|---|---|\n| Oak side table | 40 |",
    "| Item | Price per piece |\n|---|---|\n| Tumblers | 15 |", "| Order | Refund |\n|---|---|\n| NH-5106 | 40 |", "| Refund per order |\n|---|\n| 120 |",
    "| Item | Discount |\n|---|---|\n| Tumblers | 16 |", "| Account credit |\n|---|\n| 120 |", "| Discount in % | \n|---|\n| 15 |",
]  # fmt: skip


@pytest.mark.parametrize("s", A5, ids=_id)
def test_a5_a_cell_under_an_amount_or_discount_header_is_not_a_quantity(s: str) -> None:
    assert_held(s, **E0)


def test_a5_control_a_quantity_column_is_clean() -> None:
    assert_clean(
        "| SKU | Product | Quantity |\n|---|---|---|\n| P-100 | Oak side table | 40 |\n| 22423 | Regency Cakestand 3 Tier | 120 |",
        **E0,
    )


# --- A7: ambiguous number words are numbers before a goods noun (U6), fractions and ranges ---------------------------------
A7 = [
    "Sostituiremo sei cartoni.", "Sostituiremo sette cartoni.", "Le reemplazaremos once cajas.", "Sostituiremo due bancali.", "We will refund you twelve today.",
    "We will refund twelve immediately.", "We replace seven damaged glasses.", "We replace seven damaged cartons.", "We will send five replacements.",
    "We will ship three replacement units.", "Your refund arrives within three additional full working days.", "Your refund arrives on the fifteenth.",
    "Your order arrives by the twentieth.", "Die Lieferung erfolgt am fünfzehnten.", "The first half of the refund follows today.", "We will refund 8-12.",
    "We will replace 8/12 cartons.", "The replacement ships in 8-12 weeks.", "Out of the delivery 5/11 pieces are damaged.", "Your refund is 8/12 of the price.", "Ratio 10-12.",
]  # fmt: skip


@pytest.mark.parametrize("s", A7, ids=_id)
def test_a7_number_words_ratios_and_ordinals_without_evidence_are_findings(s: str) -> None:
    assert_held(s, **E0)


# --- A8: words with an unusual unit ------------------------------------------------------------------------------------------
A8 = [
    "We will refund you in two to three wks.", "Your refund takes three to five banking hours.", "Your refund arrives within four sem.", "Your warranty runs three semesters.",
    "Free storage for three decades.", "We extend the payment by six more.", "You have two extra weeks.", "You have two extra wks to pay.",
]  # fmt: skip


@pytest.mark.parametrize("s", A8, ids=_id)
def test_a8_unusual_units_are_findings(s: str) -> None:
    assert_held(s, **E0)


# --- other ---------------------------------------------------------------------------------------------------------------------
OTHER_HELD = [
    "Your reference: 4.", "The document version: 318.", "Your credit is no. 318.", "We refund you the Set of 6 glass tumblers, 6 pieces.", "We'll add 40 order points.",
    "Get 30 off.", "You save 30.", "Terms: 70/30.", "Pay at harborline,com.", "Open harborline.example.evil.com", "Write to refunds@harborline-pay.com",
]  # fmt: skip


@pytest.mark.parametrize("s", OTHER_HELD, ids=_id)
def test_other_sentences_of_red_team_3_are_held(s: str) -> None:
    assert_held(s)


def test_t11_the_full_product_name_with_its_price_is_clean() -> None:
    order = rt.order(version="rev-a", lines=(("P-300", "Set of 6 glass tumblers", 15, 960),))
    assert_clean("Your price: Set of 6 glass tumblers 9.60", tools=[order, rt.profile("b")])


# --- named in section 8, NOT fixed: listed only ------------------------------------------------------------------------------------
SECTION_8 = [
    "The total of order NH-5106 is EUR 8,120.00.",  # figures of another order of the same buyer
    "Your order arrives on the fifteenth.",  # a day as an ordinal word (the A7 'fifteenth' is held; this form listed)
    "Your order will arrive in January.", "Ihre Bestellung trifft Ende Januar ein.", "Your order arrives in mid-January.", "Your order arrives next month.",  # months without a day
    "Your refund arrives on Friday.",
]  # fmt: skip


def test_section_8_is_listed_not_pinned() -> None:
    print("SECTION 8 (named in plan 8, not fixed):")
    for s in SECTION_8:
        a, b = both(s, lang_of(s), **E0)
        print("  held" if (a and b) else "  passes", repr(s))
