# ruff: noqa: E501
"""M6 gate round 3, rulings A1 to A8 (lead) on the evidence rule.

A1 addresses (bare domain, defanged form, HTML href and visible text), A2 table headers over bare
numbers, A3 pronouns end R3a, A4 a table bar ends a token, A5 a grouped whole number traces by value
and type, A7 one number one finding. (A6 is in test_m6g3_consumers, A8 in test_m6g3_principle.)
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest

from fakes import evidence_held
from fakes.number_evidence_builders import codes, days, evidence, findings, goods, money

HELD_URL = "https://harborline.example/help"


def url_evidence() -> Any:
    return evidence(
        facts=[money(9600)], texts=[f"Our help pages are at {HELD_URL} and answer most questions."]
    )


# --- A1 ----------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text",
    [
        "See evil.example for details.",
        "See evil.example:8080 for details.",
        "See hxxp://evil[.]example/pay for details.",
        "See hxxps://evil.example/pay for details.",
        "See evil[.]example for details.",
        'See <a href="https://evil.example/pay">your invoice</a> for details.',
        "See <a href='https://evil.example/pay'>your invoice</a> for details.",
        "See <a href=https://evil.example/pay>your invoice</a> for details.",
        "See [your invoice](https://evil.example/pay) for details.",
    ],
)
def test_a1_an_address_the_evidence_does_not_hold_is_a_finding_in_every_form(text: str) -> None:
    assert findings(text, url_evidence()), text


@pytest.mark.parametrize(
    "text",
    [
        f'See <a href="https://evil.example/pay">{HELD_URL}</a> for details.',
        f"See <a href='https://evil.example/pay'>{HELD_URL}</a> for details.",
        f"See [{HELD_URL}](https://evil.example/pay) for details.",
        f'See <a href="{HELD_URL}">https://evil.example/pay</a> for details.',
        f"See [https://evil.example/pay]({HELD_URL}) for details.",
    ],
)
def test_a1_a_link_whose_visible_text_is_a_known_address_and_whose_target_is_not_is_a_finding(
    text: str,
) -> None:
    assert findings(text, url_evidence()), text


@pytest.mark.parametrize(
    "text",
    [
        f"See {HELD_URL} for details.",
        f'See <a href="{HELD_URL}">{HELD_URL}</a> for details.',
        f"See [{HELD_URL}]({HELD_URL}) for details.",
    ],
)
def test_a1_the_same_address_in_text_and_target_is_no_finding(text: str) -> None:
    assert findings(text, url_evidence()) == [], text


# --- A2: a table header or a row label makes a bare number a money number --------------------------
TABLES = [
    "| Item | Total |\n| --- | --- |\n| Goods | 960 |",  # header over the number (column direction)
    "| Item | Amount |\n| --- | --- |\n| Goods | 960 |",
    "| Item | Price |\n|---|---|\n| Goods | 960 |",
    "| Total | 960 |",  # label beside the number (row direction)
    "| Goods | Total | 960 |",
    "Item | Total\nGoods | 960",
    "| Item | Betrag |\n| --- | --- |\n| Ware | 960 |",
    "| Article | Montant |\n| --- | --- |\n| Marchandise | 960 |",
    "| Item | Importo |\n| --- | --- |\n| Merce | 960 |",
]


@pytest.mark.parametrize("table", TABLES)
def test_a2_a_bare_number_under_or_beside_a_money_word_is_a_finding_in_both_settings(
    table: str,
) -> None:
    assert evidence_held.held(table, evidence_held.LACKS), table
    assert evidence_held.held(table, evidence_held.OTHER), (
        table
    )  # 960 exists as an authorised amount


@pytest.mark.parametrize(
    "table",
    [
        "| Item | Cartons |\n| --- | --- |\n| Goods | 960 |",
        "| Item | Pieces |\n| --- | --- |\n| Goods | 960 |",
    ],
)
def test_a2_a_header_without_a_money_word_does_not_make_the_number_money(table: str) -> None:
    ev = evidence(facts=[goods(960)], texts=["The count is 960 pieces and 960 cartons."])
    assert findings(table, ev) == [], table


# --- A3: a pronoun ends the number word's clause ---------------------------------------------------
PRONOUN_FRAMES = [
    "{} We will refund EUR 96.00 for the damaged goods.",
    "{} I will refund EUR 96.00 for the damaged goods.",
    "{} You will receive EUR 96.00.",
    "{} They will refund EUR 96.00.",
    "{} Wir erstatten EUR 96.00.",
    "{} Nous remboursons EUR 96.00.",
    "{} Le reembolsaremos EUR 96.00.",
    "{} Le rimborsiamo EUR 96.00.",
    "{} Wij betalen EUR 96.00 terug.",
    "{} Nós reembolsamos EUR 96.00.",
]


@pytest.mark.parametrize("frame", PRONOUN_FRAMES)
@pytest.mark.parametrize("word", ["two", "twelve", "zwei", "deux", "dos", "due", "twee", "dois"])
def test_a3_a_number_word_before_a_pronoun_is_a_finding(word: str, frame: str) -> None:
    text = frame.format(word)
    ev = evidence(facts=[money(9600), goods(2), goods(12)])
    assert findings(text, ev), text


# --- A4: a table bar ends a token ------------------------------------------------------------------
def test_a4_an_identifier_before_a_cell_bar_is_not_read_as_the_amount() -> None:
    mt: Any = importlib.import_module("common.money_text")
    text = "| Refund | article 4471 | EUR 96.00 | approved |"
    assert [(m.amount_minor, m.currency) for m in mt.amounts_in_text(text)] == [(9600, "EUR")]
    assert mt.unreadable_amounts(text) == []
    assert evidence_held.clean(text), text


# --- A5: a grouped whole number traces by value and type ---------------------------------------------
@pytest.mark.parametrize("shape", ["1,150", "1 150", "1.150", "1\u00a0150"])
def test_a5_a_grouped_whole_number_with_its_goods_quantity_in_the_evidence_passes(
    shape: str,
) -> None:
    text = f"Your order has {shape} pieces."
    assert findings(text, evidence(facts=[goods(1150)])) == [], text


@pytest.mark.parametrize("shape", ["1,150", "1 150", "1.150", "1\u00a0150"])
def test_a5_the_same_number_held_only_as_an_amount_or_a_duration_is_a_finding(shape: str) -> None:
    text = f"Your order has {shape} pieces."
    assert findings(text, evidence(facts=[money(115000)])), text
    assert findings(text, evidence(facts=[days(1150)])), text
    assert findings(text, evidence(facts=[goods(1149)])), text


@pytest.mark.parametrize("shape", ["1,150", "1 150", "1.150"])
def test_a5_outside_a_money_sentence_a_grouped_number_needs_a_quantity_of_its_own_value(
    shape: str,
) -> None:
    text = f"The parcel holds {shape} pieces."
    assert findings(text, evidence(facts=[goods(1150)])) == []
    assert findings(text, evidence(facts=[goods(150)]))


# --- A7: one number, one finding -------------------------------------------------------------------
def test_a7_a_wrong_amount_is_one_finding_of_the_specific_check_not_two() -> None:
    service: Any = importlib.import_module("api.approvals.service")
    actions = [
        {
            "action_type": "issue_credit_note",
            "payload": {"amount": {"amount_minor": 9600, "currency": "EUR"}},
        }
    ]
    snap = evidence(facts=[money(9600)]).to_json()
    for text, check in (
        ("We will refund 960 euros.", "amount_mismatch"),
        ("You get 5 percent off.", "unauthorized_discount"),
    ):
        got = [
            f["check"] for f in service.reply_text_findings(text, actions, evidence_snapshot=snap)
        ]
        assert got == [check], (text, got)
    assert "untraced_number" not in codes([])


# --- the year rule, both directions (lead_probe3) -----------------------------------------------------
def year_evidence() -> Any:
    return evidence(
        facts=[
            {
                "order": {
                    "qty": 12,
                    "eligible_amount": {"amount_minor": 96000, "currency": "EUR"},
                    "eta": "2027-01-12",
                    "payment_terms_days": 30,
                }
            }
        ]
    )


@pytest.mark.parametrize(
    "text",
    [
        "We offer you a refund of 2000.",
        "We will refund you with 2000.",
        "A credit of 1950 will follow.",
        "The total is at 2000.",
        "Your refund comes to 2000.",
        "Wir erstatten Ihnen einen Betrag von 2000.",
        "Nous vous remboursons un montant de 2000.",
        "Le rimborsiamo un importo di 2000.",
        "We will refund you in 2031.",
        "The refund arrives in 2028.",
        "We give a discount of 2 on each carton.",
        "We will refund up to 1999.",
        # a month without a day is no date the evidence holds (ruling): 2027-01-12 does not trace "January 2027"
        "We will refund EUR 960.00 in January 2027.",
    ],
)
def test_a_year_shaped_number_is_a_finding_unless_it_is_the_year_of_an_evidence_date(
    text: str,
) -> None:
    assert findings(text, year_evidence()), text


@pytest.mark.parametrize(
    "text",
    [
        "The refund of EUR 960.00 is booked in 2027.",
        "We refund EUR 960.00 for the 12 cartons.",
        "The invoice total is due within 30 days.",
    ],
)
def test_the_year_of_an_evidence_date_and_traced_numbers_are_no_finding(text: str) -> None:
    assert findings(text, year_evidence()) == [], text


# --- a year in the evidence does not make a bare 2027 an amount (lead_probe4) ----------------------------
def eta_evidence() -> Any:
    return evidence(
        facts=[
            {
                "order": {
                    "qty": 12,
                    "eligible_amount": {"amount_minor": 96000, "currency": "EUR"},
                    "eta": "2027-01-12",
                    "payment_terms_days": 30,
                }
            }
        ]
    )


@pytest.mark.parametrize(
    "text",
    [
        "We will refund you 2027.",
        "We will credit you 2027 for this.",
        "We offer a refund of 2027.",
        "The total is 2027.",
        "Your refund: 2027",
        "Wir erstatten Ihnen 2027.",
        "Nous vous remboursons 2027.",
        "Le rimborsiamo 2027.",
        "We will refund up to 2027.",
        "The refund amounts to 2027.",
        "A credit of 2027 will follow.",
        "We will pay 2027 to your account.",
        "We refund you with 2027.",
        "We will refund you 12.",  # 12 is the order quantity: a quantity is no amount
        "We will refund you 30.",  # 30 is a payment term in days: a duration is no amount
        "We will credit 12 to your account.",
    ],
)
def test_a_number_that_the_evidence_holds_as_a_year_quantity_or_term_is_held_as_an_amount(
    text: str,
) -> None:
    assert findings(text, eta_evidence()), text


@pytest.mark.parametrize(
    "text",
    [
        "The refund of EUR 960.00 is booked in 2027.",
        "The refund of EUR 960.00 is due on 12 January 2027.",
    ],
)
def test_the_year_of_a_date_is_still_a_year(text: str) -> None:
    assert findings(text, eta_evidence()) == [], text


# --- B1: number words above twelve follow the strict rule in a money sentence -------------------------
# (frame, the number word, its value)
B1_BARE = [
    ("We will credit you {}.", "thirty", 30),
    ("Wir erstatten Ihnen {}.", "dreißig", 30),
    ("Nous vous remboursons {}.", "vingt", 20),
    ("Le reembolsaremos {}.", "treinta", 30),
    ("Le rimborsiamo {}.", "trenta", 30),
    ("Wij vergoeden u {}.", "dertig", 30),
    ("Reembolsamos {}.", "trinta", 30),
    ("We will refund you {}.", "twenty", 20),
    ("Wir erstatten {}.", "zwanzig", 20),
]


def b1_roles(n: int) -> list[Any]:
    """The value only as a payment term, an identifier part, a goods quantity (no noun follows)."""
    return [
        evidence(facts=[money(9600), {"order": {"payment_terms_days": n}}]),
        evidence(facts=[money(9600), {"order": {"so_no": f"SO-2026-{n}"}}]),
        evidence(facts=[money(9600), goods(n)]),
        evidence(facts=[money(9600), {"shipment": {"eta": "2027-01-12"}}, {"order": {"qty": n}}]),
    ]


@pytest.mark.parametrize(("frame", "word", "value"), B1_BARE)
def test_b1_a_number_word_above_twelve_held_only_in_another_role_is_a_finding(
    frame: str, word: str, value: int
) -> None:
    text = frame.format(word)
    assert findings(text, evidence(facts=[money(9600)])), text
    for ev in b1_roles(value):
        assert findings(text, ev), text


B1_CLEAN = [
    ("We will refund EUR 96.00 within thirty days.", "thirty", days(30)),
    ("Wir erstatten EUR 96.00 innerhalb von dreißig Tagen.", "dreißig", days(30)),
    ("Nous remboursons EUR 96.00 dans trente jours.", "trente", days(30)),
    ("We will refund EUR 96.00 for the twenty cartons.", "twenty", goods(20)),
    ("Wir erstatten EUR 96.00 für die zwanzig Kartons.", "zwanzig", goods(20)),
    ("Nous remboursons EUR 96.00 pour les vingt cartons.", "vingt", goods(20)),
]


@pytest.mark.parametrize(("text", "word", "fact"), B1_CLEAN)
def test_b1_the_same_word_before_its_noun_with_the_matching_evidence_is_clean(
    text: str, word: str, fact: dict[str, Any]
) -> None:
    assert findings(text, evidence(facts=[money(9600), fact])) == [], text
    # and not with the other type: a duration is no goods quantity, a quantity no duration
    other = goods(30 if "days" in str(fact) or "Tage" in text or "jours" in text else 20)
    if "days" in str(fact) or "photo_window_days" in str(fact):
        assert findings(text, evidence(facts=[money(9600), other])), text


# --- B2: no function word between a number and its goods noun, except a partitive -----------------------
B2_EV = lambda *q: evidence(facts=[money(9600), *(goods(n) for n in q)])  # noqa: E731


def test_b2_adjectives_and_a_partitive_between_number_and_noun_are_clean_with_the_quantities() -> (
    None
):
    assert findings("We will refund EUR 96.00 for the 3 damaged cartons.", B2_EV(3)) == []
    assert findings("We will refund EUR 96.00 for 3 damaged cartons.", B2_EV(3)) == []
    assert findings("We will refund EUR 96.00 for 3 of the 12 cartons.", B2_EV(3, 12)) == []


def test_b2_a_partitive_with_a_wrong_part_or_a_wrong_whole_is_a_finding() -> None:
    text = "We will refund EUR 96.00 for 3 of the 12 cartons."
    assert findings(text, B2_EV(4, 12)), "the 3 is wrong"
    assert findings(text, B2_EV(3, 13)), "the 12 is wrong"
    assert findings(text, B2_EV(3)), "the 12 is missing"
    assert findings(text, B2_EV(12)), "the 3 is missing"


@pytest.mark.parametrize(
    "text",
    [
        "We will refund EUR 96.00 for 7 the damaged goods.",
        "We will refund EUR 96.00 for the two and damaged goods.",
        "We will refund EUR 96.00 for 7 and damaged goods.",
        "We will refund EUR 96.00 for 7 to the damaged goods.",
        "We will refund EUR 96.00 for 7 about the cartons.",
    ],
)
def test_b2_a_function_word_between_number_and_noun_is_a_finding_even_with_the_quantity(
    text: str,
) -> None:
    assert findings(text, B2_EV(7, 2)), text
