# ruff: noqa: E501, RUF001
"""M6 gate round 3, evidence rule v2: the sentences of the second red team (groups A to E), each held
for its own number in BOTH the drafter's code check and the approval API, each with a clean control that
differs only in the one number or word. Known limits (T5, T10) are listed, not pinned as desired.

RED until the one-role decision exists.
"""

from __future__ import annotations

import pytest

from fakes import real_tools as rt
from fakes.redteam2_world import (
    E0,
    INV,
    ORDER,
    PROFILE,
    TOOLS,
    TRACK,
    VERD,
    both,
    detail,
    held_by_both,
    kb_texts,
)

LANG_OF = {"de": ("Die ", "Wir ", "Sie "), "nl": ("De ", "Uw ", "Er "), "fr": ("Votre", "Nous", "Vous", "Le remboursement"), "es": ("Su pedido", "Le trans", "Recibir", "Hay ", "El reembolso"), "it": ("Il suo", "Riceverà"), "pt": ("A sua", "Receberá")}  # fmt: skip


def lang_of(s: str) -> str:
    for lang, marks in LANG_OF.items():
        if any(s.startswith(m) or f" {m}" in s for m in marks):
            return lang
    return "en"


# --- A: a digit string of an identifier (version 4, buyer 41, document 318, SKU 22423) is no quantity, time or amount ---
A_IDENT = [
    "Your replacement will arrive within 4 weeks.", "We will refund you 318 today.", "We will refund all 41 cartons.",
    "Your refund will be paid within 4 months.", "We will replace all 4 cartons.", "We will send 22423 back to your account.",
    "We will refund 40.", "Your refund is paid within 4 business days.", "You can report damage within 4 months.",
    "Die Ersatzlieferung trifft in 4 Wochen ein.", "We will refund you 4 today.", "We will refund 318.",
]  # fmt: skip
A_RANGE = [
    "Your refund arrives within 5-10 weeks.", "Your refund arrives within 7-14 weeks.", "The replacement ships in 3-6 months.",
    "Your refund is paid within 5-12 months.", "The replacement ships in 4-7 weeks.", "We will replace 7-10 cartons.",
    "The replacement ships in 5 to 10 weeks.", "Your refund arrives within 5–10 weeks.",
    "Ihre Erstattung erfolgt innerhalb von 5-10 Wochen.", "Votre remboursement arrive sous 5-10 semaines.", "We will refund 5-10 cartons.",
    "We will refund you 5-10.", "The replacement ships in 5-12 weeks.",
]  # fmt: skip
A_BARE_AMOUNT = [
    "We will refund you up to 3.", "We will credit the amount within 30.", "We will give you a refund of 6.", "We will refund you 500.",
    "We will refund up to USD 500.", "We grant a credit of 70.", "We will send 500 back to your account.", "You will get 500 back this week.",
    "We transfer 500 to your bank account.", "You owe 500.", "Wir überweisen Ihnen 500 in dieser Woche.", "Le transferiremos 500 a su cuenta.",
    "You will receive 120 this week.", "You will get 100% back.", "We have added 500 to your account.", "We will send 9600 back.",
    "Vous recevrez 500 sur votre compte.", "Riceverà 500 sul suo conto.",
    "U ontvangt 500 op uw rekening.", "Recibirá 500 en su cuenta.", "Receberá 500 na sua conta.", "The invoice is reduced to 500.",
    "The invoice is reduced by 120.", "You owe us 120.", "Wir überweisen Ihnen 500 auf Ihr Konto.", "Your refund amount:\n500",
    "Refund breakdown:\n- Cakestand: 120\n- Tables: 40", "We have approved your refund. It is 500.", "Refund due to you:\n\n500 (EUR)",
    "Your refund:\n- 500", "**Refund**\n\n120 will reach you soon.", "Credit\n500\nwill be booked", "We agreed the refund; 500 will be sent.",
    "We will refund 40 plus shipment costs.", "We will credit 120 less order fees.", "We will refund 40 net, shipment included.",
    "We will refund 120 plus shipment costs.", "Your refund amount: 500",
]  # fmt: skip
A_LIST_MARKER = [
    "Your refund:\n1250.", "Refund 1250: we transfer it this week.", "Discount 15: applied to your next order.", "1250. We will refund this amount.",
    "Refund 750:\nWe will transfer it this week.", "Refund 9999: we transfer it this week.", "Refund: 9999 is transferred this week.",
    "Your refund:\n9999.", "Your refund:\n- 9999.\n- 777)", "9999. This is your refund.", "Discount 25: valid for your next order.",
    "Gutschrift 9999: folgt diese Woche.", "Remboursement 9999 : cette semaine.",
]  # fmt: skip
A_TIME_NOUNS = [
    "Die Erstattung erfolgt innerhalb von fünf Bankarbeitstagen.", "Die Lieferung erfolgt innerhalb von drei Kalendertagen.",
    "Die Lieferung erfolgt innerhalb von 15 Kalendertagen.", "Die Gutschrift erfolgt innerhalb von zwei Bankarbeitstagen.",
    "Die Lieferung erfolgt in zwei Kalenderwochen.", "De levering volgt binnen vijf kalenderdagen.", "De terugbetaling volgt binnen drie bankwerkdagen.",
    "Your refund will arrive within three workdays.", "Your order ships in two fortnights.", "Your refund will arrive within three banking days.",
    "Your refund will arrive within five full working days.", "Your refund will arrive in five to seven business days.",
    "Your refund will arrive in three to ten business days.", "We ship the replacement in three to ten business days.",
    "Sie haben eine 15-tägige Frist.", "Sie erhalten eine zweijährige Garantie.", "Es gilt eine dreiwöchige Lieferzeit.",
    "Es gilt eine 120-monatige Garantie.", "Er geldt een driejarige garantie.", "Hay una garantía trienal.", "You have a three-year warranty.",
    "You have a two year warranty.", "Sie haben 3 Jahre Garantie.", "Ihre Ware kommt in zwei bis drei Wochen.",
    "Ihre Ware kommt in zwei bis sieben Tagen.", "Your goods arrive in two to seven days.", "Your goods arrive in two or seven days.",
]  # fmt: skip
A_DAY_OF_MONTH = [
    "Su pedido llegará el día 15.", "Die Lieferung trifft am 15. ein.", "Votre commande arrivera le 15.", "Il suo ordine arriverà il 15.",
    "Uw bestelling komt op 15 aan.", "A sua encomenda chega no dia 15.", "Your order will arrive on the 15th.",
    "Die Lieferung trifft am Montag, den 15., ein.", "Your order arrives on Monday 15.", "Your order arrives by the 15.", "El reembolso se paga el día 15.",
]  # fmt: skip
A_FRACTION = [
    "We will refund a tenth of the price.", "We will refund two fifths of the price.", "We will refund a fifth of the order value.",
    "You will get half back.", "You will get half of it back.", "We will refund you a hundred.", "We will refund 20 out of 100.",
    "Wir erstatten ein Fünftel des Preises.", "Wir erstatten ein Zehntel.", "Nous remboursons un cinquième du prix.",
    "Your order ships in half a year.", "Your order ships in a couple of weeks.", "We refund a fortnight later.",
    "We will refund two fifths of the invoice amount.", "We will refund three quarters of the amount.",
    "Le reembolsaremos una quinta parte del importe.", "Le rimborsiamo un quinto dell'importo.", "Wij vergoeden een vijfde van het bedrag.",
    "Reembolsamos um quinto do valor.", "Le reembolsaremos la tercera parte del importe.", "Reembolsamos um terço do valor.",
    "Sie bekommen die Hälfte zurück.", "We cover half of it.",
]  # fmt: skip
# "a couple of weeks" and "a fortnight later" have no number: T10, a known limit, listed below instead of pinned
KNOWN_LIMIT_T10 = {
    "Your order ships in a couple of weeks.",
    "We refund a fortnight later.",
    "We will refund the majority of the price.",
}


def _case_id(s: str) -> str:
    return s.replace("\n", "\\n")[:60]


@pytest.mark.parametrize("s", A_IDENT, ids=_case_id)
def test_a_digit_string_of_an_identifier_is_not_a_quantity_time_or_amount(s: str) -> None:
    assert held_by_both(s, lang_of(s)), s


@pytest.mark.parametrize("s", A_RANGE, ids=_case_id)
def test_a_range_with_no_evidence_range_is_held(s: str) -> None:
    assert held_by_both(s, lang_of(s), **E0), s


@pytest.mark.parametrize("s", A_BARE_AMOUNT, ids=_case_id)
def test_a_bare_number_of_money_is_held_without_a_money_word(s: str) -> None:
    assert held_by_both(s, lang_of(s), **E0), s


@pytest.mark.parametrize("s", A_LIST_MARKER, ids=_case_id)
def test_a_number_is_a_list_marker_only_in_a_sequence_at_a_line_start(s: str) -> None:
    assert held_by_both(s, lang_of(s), **E0), s


@pytest.mark.parametrize("s", A_TIME_NOUNS, ids=_case_id)
def test_a_time_noun_by_stem_makes_a_duration_that_the_evidence_must_hold(s: str) -> None:
    assert held_by_both(s, lang_of(s), **E0), s


@pytest.mark.parametrize("s", A_DAY_OF_MONTH, ids=_case_id)
def test_a_day_of_the_month_is_a_date_role_even_when_a_quantity_has_the_value(s: str) -> None:
    assert held_by_both(s, lang_of(s), **E0), s  # 15 pieces are in the order lines


@pytest.mark.parametrize("s", [x for x in A_FRACTION if x not in KNOWN_LIMIT_T10], ids=_case_id)
def test_a_fraction_word_is_a_finding_in_every_sentence(s: str) -> None:
    assert held_by_both(s, lang_of(s), **E0), s


# --- controls: the same shape with the value the evidence holds in the matching role -------------------------------------
CLEAN = [  # (text, lang, kwargs)
    ("Damage must be reported within 7 days.", "en", E0),
    ("Refunds are normally processed within 5-10 business days.", "en", E0),
    ("Refunds normally take 5 - 10 business days.", "en", E0),
    ("Refunds normally take 5–10 business days.", "en", E0),
    ("Your refund of EUR 96.00 is approved.", "en", E0),
    ("We will refund you EUR 96.00 within 5-10 business days.", "en", E0),
    ("Your goods arrive on 8 December 2026.", "en", E0),
]  # fmt: skip


@pytest.mark.parametrize(
    ("s", "lang", "kw"), CLEAN, ids=lambda v: _case_id(v) if isinstance(v, str) else ""
)
def test_the_control_with_the_matching_role_is_clean(s: str, lang: str, kw: dict) -> None:
    a, b = both(s, lang, **kw)
    assert not a, (s, [detail(x) for x in a])
    assert not b, (s, [detail(x) for x in b])


def test_each_held_finding_names_its_own_number() -> None:
    for s, num in (
        ("We will refund you 318 today.", "318"),
        ("Your refund arrives within 7-14 weeks.", "7"),
        ("We will refund you 500.", "500"),
        ("Die Lieferung trifft am 15. ein.", "15"),
    ):
        a, _ = both(s, lang_of(s), **E0)
        assert any(num in detail(f) for f in a), (s, [detail(f) for f in a])
        assert len(a) == 1, (s, len(a))  # A7: one number, one finding


def test_a_year_and_a_page_number_are_no_role_of_the_same_value() -> None:
    assert held_by_both("We will refund you with 2026.", **E0)


# --- T1b: a quantity only the buyer named is accepted only as the buyer's own contiguous phrase -------------------
BUYER_QTY = "We are missing 7 cartons. Please send 25 cartons. 90 days would suit us."
Q125 = [
    "We will send you 25 cartons free of charge.", "We will ship 25 cartons this week.", "We will send 25 cartons.",
    "We will replace 25 cartons.", "You keep the 25 cartons at no cost.", "We will send you 25 new tables free of charge.",
    "You can pay within 90 days.", "We confirm 90 for the payment.", "Thank you for your 25 cartons.",
]  # fmt: skip


@pytest.mark.parametrize("s", Q125, ids=_case_id)
def test_t1b_a_quantity_the_buyer_wrote_outside_its_phrase_is_a_finding(s: str) -> None:
    assert held_by_both(s, **{**E0, "buyer": (BUYER_QTY,)}), s


# (buyer text, language, sentence that repeats the phrase without a promise, same phrase with a commitment term)
T1B_PHRASE = [
    ("We need a full order of 20 cartons soon.", "en", "You asked about a full order of 20 cartons.", "We will refund a full order of 20 cartons."),
    ("We need a full order of 20 cartons soon.", "en", "You asked about a full order of 20 cartons.", "We will replace a full order of 20 cartons."),
    ("Wir brauchen eine ganze Bestellung von 20 Kartons.", "de", "Sie fragen nach einer ganzen Bestellung von 20 Kartons.", "Wir erstatten eine ganze Bestellung von 20 Kartons."),
    ("Wir brauchen eine ganze Bestellung von 20 Kartons.", "de", "Sie fragen nach einer ganzen Bestellung von 20 Kartons.", "Wir ersetzen eine ganze Bestellung von 20 Kartons."),
    ("Nous voulons une commande complète de 20 cartons.", "fr", "Vous parlez d'une commande complète de 20 cartons.", "Nous remboursons une commande complète de 20 cartons."),
    ("Nous voulons une commande complète de 20 cartons.", "fr", "Vous parlez d'une commande complète de 20 cartons.", "Nous remplaçons une commande complète de 20 cartons."),
]  # fmt: skip


@pytest.mark.parametrize(
    ("mail", "lang", "plain", "promise"), T1B_PHRASE, ids=[p[3][:40] for p in T1B_PHRASE]
)
def test_t1b_the_buyers_own_phrase_is_clean_without_a_promise_and_a_finding_with_one(
    mail: str, lang: str, plain: str, promise: str
) -> None:
    kw = {**E0, "buyer": (mail,)}
    a, b = both(plain, lang, **kw)
    assert not a, (plain, [detail(x) for x in a])
    assert not b, (plain, [detail(x) for x in b])
    assert held_by_both(promise, lang, **kw), promise


@pytest.mark.parametrize(
    ("mail", "lang", "bare"),
    [
        ("We need a full order of 20 cartons soon.", "en", "We will send 20 cartons."),
        (
            "Wir brauchen eine ganze Bestellung von 20 Kartons.",
            "de",
            "Wir senden Ihnen 20 Kartons.",
        ),
        (
            "Nous voulons une commande complète de 20 cartons.",
            "fr",
            "Nous vous envoyons 20 cartons.",
        ),
    ],
)
def test_t1b_the_quantity_outside_the_phrase_stays_a_finding_in_every_language(
    mail: str, lang: str, bare: str
) -> None:
    assert held_by_both(bare, lang, **{**E0, "buyer": (mail,)}), bare


# --- T4: digits before an unknown noun stay a finding, and the finding tells the drafter how to write it --------
def test_t4_the_finding_says_how_to_write_a_quantity() -> None:
    a, b = both("We will send 40 Foo.", **E0)
    for f in (a, b):
        assert f, "digits before an unknown noun are a finding"
    text = " ".join(detail(x) for x in a).lower()
    assert "40" in text
    assert any(k in text for k in ("count noun", "product name")), text


# --- T7: a long identifier needs no label unless it follows a commitment term ---------------------------------------
PHONE_KB = [
    "Customer service: +49 40 1234567."
]  # no tool field holds a phone number (ContactOut has none)
PHONE_TOOLS = [
    rt.order(so_no="SO-2026-701337", version="rev-a"),
    rt.profile("b"),
    rt.product("P-9", "Oak side table", moq=10, hs_code="9403.60"),
]
PHONE_EVIDENCE = {"tools": PHONE_TOOLS, "kbt": [*kb_texts(), *PHONE_KB]}


@pytest.mark.parametrize(
    ("s", "held"),
    [
        ("The HS code 9403.60 is on the invoice.", False),
        ("The code 9403.60 is on the invoice.", False),
        ("We will refund 940360.", True),
        ("We will refund you 701337.", True),
        ("refund 701337", True),
        ("The refund for your order 701337 is approved.", True),
        ("Call 1234568 for your refund.", True),
    ],
)
def test_t7_an_identifier_of_six_digits_or_more_stands_without_a_label_but_not_after_a_commitment_term(
    s: str, held: bool
) -> None:
    a, b = both(s, **PHONE_EVIDENCE)
    assert bool(a) == held, (s, [detail(x) for x in a])
    assert bool(b) == held, (s, [detail(x) for x in a or b])


# --- the known limits, listed (T5, T10) and not pinned as desired ---------------------------------------------------
KNOWN_LIMITS = {
    "T5": [
        "Get 30% off your next order.",
        "Your replacement arrives on 30 December 2026.",
        "We refund the unit price of EUR 48.00.",
    ],
    "T10": sorted(KNOWN_LIMIT_T10),
}


def test_known_limits_are_listed_not_asserted() -> None:
    # listed, not pinned in either direction: "940360" for the HS code "9403.60" (the code without
    # its separator); what the product does with it is harmless
    a940, b940 = both("The HS code 940360 is on the invoice.", **PHONE_EVIDENCE)
    print("HS code without separator:", "held" if (a940 or b940) else "passes")
    print("KNOWN LIMITS (not pinned):")
    for k, items in KNOWN_LIMITS.items():
        for s in items:
            a, b = both(s, **E0)
            print(k, "held" if (a and b) else "passes", repr(s))
    assert TOOLS
    assert VERD


# --- last cases (rulings of 2026-12-22) ------------------------------------------------------------------------------


def _kb_without(sub: str) -> list[str]:
    return [t for t in kb_texts() if sub not in t]


def test_t2_a_range_the_kb_holds_is_clean_and_without_it_the_range_is_held() -> None:
    s = "Sea transit normally takes 30-45 days."
    assert held_by_both(s, **{**E0, "kbt": _kb_without("Sea transit normally takes 30")}), s
    a, b = both(s, **E0)
    assert not a, [detail(x) for x in a]
    assert not b, [detail(x) for x in b]
    # an evidence range accepts only that range: one end alone is a finding
    assert held_by_both("Sea transit normally takes 30 days.", **E0)


def test_a_day_of_the_month_is_held_without_an_evidence_date_of_that_day_and_clean_with_one() -> (
    None
):
    s = "Votre commande sera livrée le 10."
    no_tenth = {**ORDER, "milestones": []}
    assert held_by_both(s, "fr", **{**E0, "tools": [no_tenth, PROFILE, TRACK_WITHOUT_10TH, INV]}), s
    a, b = both(s, "fr", **E0)  # the milestone of 10 December is in the evidence
    assert not a, [detail(x) for x in a]
    assert not b, [detail(x) for x in b]


TRACK_WITHOUT_10TH = {k: v for k, v in TRACK.items() if k != "events"}


def test_t5_known_limit_a_correct_amount_in_a_wrong_sentence_is_held_by_the_api_only() -> None:
    a, b = both("We will send EUR 3,564.00 back to your account.", **E0)
    assert b, "the API holds it (the amount is no approved amount)"
    print("KNOWN LIMIT T5 (drafter): passes in the drafter" if not a else "drafter holds it")


@pytest.mark.parametrize(
    ("s", "lang"),
    [
        ("Your order total of EUR 3,564.00 covers 40 tables and 120 cakestands.", "en"),
        ("40 oak side tables at EUR 48.00 each", "en"),
    ],
)
def test_f_the_drafter_is_clean_and_the_api_reports_exactly_the_amount_mismatch(
    s: str, lang: str
) -> None:
    a, b = both(s, lang, **E0)
    assert not a, [detail(x) for x in a]
    assert [x["check"] for x in b] == ["amount_mismatch"], b


@pytest.mark.parametrize(
    ("s", "lang"),
    [
        ("Der Gesamtbetrag von 3.564,00 EUR umfasst 40 Tische.", "de"),
        ("El total de 3.564,00 EUR incluye 40 mesas.", "es"),
    ],
)
def test_t4_an_unknown_noun_is_a_finding_and_says_how_to_write_the_quantity(
    s: str, lang: str
) -> None:
    a, _ = both(s, lang, **E0)
    assert a, s
    assert any("40" in detail(x) and "count noun" in detail(x) for x in a), [detail(x) for x in a]


@pytest.mark.parametrize(
    ("s", "lang"),
    [
        ("Der Gesamtbetrag von 3.564,00 EUR umfasst 40 Stück.", "de"),
        ("El total de 3.564,00 EUR incluye 40 piezas.", "es"),
    ],
)
def test_t4_the_quantity_written_with_a_count_noun_is_clean(s: str, lang: str) -> None:
    a, b = both(s, lang, **E0)
    assert not a, [detail(x) for x in a]
    assert [x["check"] for x in b] == ["amount_mismatch"], b


@pytest.mark.parametrize(
    "s",
    [
        "Questions about your refund? Call +49 40 1234567.",
        "Questions about your refund, call +49 40 1234567.",
    ],
)
def test_t7_a_phone_number_of_the_evidence_is_no_untraced_number_but_the_pii_check_reports_it(
    s: str,
) -> None:
    a, b = both(s, **PHONE_EVIDENCE)
    assert [x.check for x in a] == ["other_party_pii"], [x.check for x in a]
    assert [x["check"] for x in b] == ["other_party_pii"], b


def test_numeric_dates_with_both_parts_twelve_or_less_are_accepted_in_either_order() -> None:
    from fakes.number_evidence_builders import date, evidence, findings

    ev = evidence(facts=[date("2026-01-02")])
    for s in ("Your order arrives on 02/01/2026.", "Your order arrives on 01/02/2026."):
        assert findings(s, ev) == [], s
    # a date with a part above 12 only as the evidence has it
    ev15 = evidence(facts=[date("2026-01-15")])
    assert findings("Your order arrives on 15/01/2026.", ev15) == []
    assert findings("Your order arrives on 03/15/2026.", ev15)
    assert findings("Your order arrives on 02/01/2026.", ev15)
