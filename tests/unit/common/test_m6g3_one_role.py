# ruff: noqa: E501, RUF001
"""M6 gate round 3, evidence rule v2 (S1, T2): every number has exactly ONE role, taken from its own
form and position, and is accepted only against evidence of that role.

The role matrix (central test): for every role a number can have in the text, with the evidence
holding the same value in the MATCHING role the text is clean; with the evidence holding the value in
any OTHER role (order version, document id, SKU, year, date, term, week, quantity, percentage, amount,
the buyer's text) it is a finding. Generated in seven languages, with digits and number words, single
values and ranges with every dash. The evidence is built from typed facts, never from the text.

RED until the one-role decision exists.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

import pytest
from test_m6g3_evidence_rule import DURATION_PHRASE, GOODS_PHRASE
from test_m6g3_principle import NUMBER_WORDS

from fakes import real_tools as rt
from fakes.number_evidence_builders import date, days, evidence, findings, goods, money, weeks

LANGS = ["en", "de", "fr", "es", "it", "nl", "pt"]
BASE = money(
    9600
)  # something the evidence always holds, so the text's own number is the only question


# --- the evidence of one role -----------------------------------------------------------------------------------
def e_amount(v: int) -> Any:
    return evidence(facts=[BASE, money(v * 100)])


def e_percentage(v: int) -> Any:
    return evidence(facts=[BASE], texts=[f"A discount of {v} % applies to this order."])


def e_days(v: int) -> Any:
    return evidence(
        facts=[BASE, days(v)]
    )  # `window_days`, the one real tool field that counts days


def e_weeks(v: int) -> Any:
    return evidence(facts=[BASE, weeks(v)])  # no tool field counts weeks: a trusted text does


def e_term(v: int) -> Any:
    return evidence(facts=[BASE], texts=[f"Payment is due within {v} days of the invoice date."])


def e_quantity(v: int) -> Any:
    return evidence(facts=[BASE, goods(v)])


def e_date_day(v: int) -> Any:
    return evidence(facts=[BASE, date(f"2027-01-{v:02d}")])


def e_calendar_week(v: int) -> Any:
    monday = dt.date.fromisocalendar(2027, v, 1)
    return evidence(facts=[BASE, date(monday.isoformat())])


def e_year(v: int) -> Any:
    return evidence(facts=[BASE, date(f"{v}-03-03")])


def e_sku(v: int) -> Any:
    return evidence(facts=[BASE, rt.order(lines=((str(v), "Cake stand", 5, 7),))])


def e_version(v: int) -> Any:
    return evidence(facts=[BASE, rt.order(version=str(v))])


def e_document(v: int) -> Any:
    return evidence(facts=[BASE, rt.documents(((str(v), "CI"),))])


def e_buyer(v: int) -> Any:
    return evidence(
        facts=[BASE], buyer=[f"Hello, we need a full order of {v} cartons. {v} days would suit us."]
    )


# role -> (evidence builder, values that exist in this role)
ROLES: dict[str, tuple[Callable[[int], Any], list[int]]] = {
    "amount": (e_amount, [7, 12, 15, 22, 960]),
    "percentage": (e_percentage, [7, 12, 15, 22]),
    "duration_days": (e_days, [7, 12, 15, 22]),
    "duration_weeks": (e_weeks, [7, 12, 15, 22]),
    "payment_term": (e_term, [7, 12, 15, 22]),
    "goods_quantity": (e_quantity, [7, 12, 15, 22]),
    "date_day": (e_date_day, [7, 12, 15, 22]),
    "calendar_week": (e_calendar_week, [7, 12, 15, 22]),
    "sku": (e_sku, [7, 12, 15, 22]),
    "order_version": (e_version, [7, 12, 15, 22]),
    "document_id": (e_document, [7, 12, 15, 22]),
    "buyer_text": (e_buyer, [7, 12, 15, 22]),
}
YEAR_ROLE = (e_year, [2027])


# --- the text of one role (per language where the form is language-specific) ----------------------------------------
def t_duration_days(v: Any, lang: str) -> str:
    return f"{LEADS[lang]} {DURATION_PHRASE[lang].format(n=v)}."


LEADS = {
    "en": "Your order arrives",
    "de": "Ihre Bestellung kommt",
    "fr": "Votre commande arrive",
    "es": "Su pedido llega",
    "it": "Il suo ordine arriva",
    "nl": "Uw bestelling komt",
    "pt": "A sua encomenda chega",
}
WEEK_PHRASE = {
    "en": "within {n} weeks",
    "de": "innerhalb von {n} Wochen",
    "fr": "dans {n} semaines",
    "es": "en {n} semanas",
    "it": "entro {n} settimane",
    "nl": "binnen {n} weken",
    "pt": "em {n} semanas",
}
DAY_OF_MONTH = {
    "en": "on Monday {n}",
    "de": "am {n}.",
    "fr": "le {n}",
    "es": "el día {n}",
    "it": "il {n}",
    "nl": "op {n}",
    "pt": "no dia {n}",
}
CAL_WEEK = {
    "en": "in week {n}",
    "de": "in Kalenderwoche {n}",
    "fr": "en semaine {n}",
    "es": "en la semana {n}",
    "it": "nella settimana {n}",
    "nl": "in week {n}",
    "pt": "na semana {n}",
}
PERCENT = {
    "en": "{n} %",
    "de": "{n} %",
    "fr": "{n} %",
    "es": "{n} %",
    "it": "{n} %",
    "nl": "{n} %",
    "pt": "{n} %",
}
GOODS_FREE = {  # T1b: the buyer's own contiguous phrase, repeated in a sentence without a commitment term
    "en": "You asked about a full order of {n} cartons.",
}


def text_of(role: str, v: int, lang: str) -> str:
    if role == "amount":
        return f"{LEADS[lang]} with EUR {v}.00."
    if role == "percentage":
        return f"{LEADS[lang]} with a discount of {PERCENT[lang].format(n=v)}."
    if role in {"duration_days", "payment_term"}:
        return t_duration_days(v, lang)
    if role == "duration_weeks":
        return f"{LEADS[lang]} {WEEK_PHRASE[lang].format(n=v)}."
    if role == "goods_quantity":
        return f"{LEADS[lang]} {GOODS_PHRASE[lang].format(n=v)}."
    if role == "date_day":
        return f"{LEADS[lang]} {DAY_OF_MONTH[lang].format(n=v)}."
    if role == "calendar_week":
        return f"{LEADS[lang]} {CAL_WEEK[lang].format(n=v)}."
    if role == "sku":
        return f"{LEADS[lang]} for SKU {v}."
    if role == "order_version":
        return f"{LEADS[lang]} as in version {v}."
    if role == "document_id":
        return f"{LEADS[lang]} with document {v}."
    if role == "buyer_text":
        return GOODS_FREE[lang].format(n=v)
    raise AssertionError(role)


# which languages carry which role (the identifier labels are English words)
LANGS_OF = {
    r: (
        LANGS
        if r
        in {
            "duration_days",
            "payment_term",
            "duration_weeks",
            "goods_quantity",
            "date_day",
            "calendar_week",
        }
        else ["en"]
    )
    for r in [*ROLES, "year"]
}


SAME_AS = {
    "duration_days": {"payment_term"},
    "payment_term": {"duration_days"},
}  # a term of days is a duration of days
CASES = [(r, v, lang) for r, (_, values) in ROLES.items() for v in values for lang in LANGS_OF[r]]


@pytest.mark.parametrize(("role", "v", "lang"), CASES)
def test_the_matching_role_is_clean(role: str, v: int, lang: str) -> None:
    builder, _ = ROLES[role]
    text = text_of(role, v, lang)
    fs = findings(text, builder(v))
    assert fs == [], (role, v, lang, text, [getattr(f, "detail", f) for f in fs])


@pytest.mark.parametrize(("role", "v", "lang"), CASES)
def test_the_same_value_in_every_other_role_is_a_finding(role: str, v: int, lang: str) -> None:
    text = text_of(role, v, lang)
    for other, (builder, values) in ROLES.items():
        if other == role or other in SAME_AS.get(role, set()) or v not in values:
            continue
        if role == "buyer_text" and other == "goods_quantity":
            continue  # the buyer's quantity and an evidence quantity are the same role
        fs = findings(text, builder(v))
        assert fs, f"{text!r} is accepted with {v} only as {other}"


@pytest.mark.parametrize("v", [7, 12, 15, 22, 960])
def test_a_year_is_a_year_and_nothing_else(v: int) -> None:
    year_text = "Your order arrives in 2027."
    assert findings(year_text, e_year(2027)) == []
    for other, (builder, _) in ROLES.items():
        if other in {"amount"}:
            continue
        # the value 2027 in another role (a quantity, a term, ...): the year is no accepted
        fs = findings(
            year_text,
            {
                "duration_days": e_days,
                "duration_weeks": e_weeks,
                "payment_term": e_term,
                "goods_quantity": e_quantity,
                "sku": e_sku,
                "order_version": e_version,
                "document_id": e_document,
                "percentage": e_percentage,
                "buyer_text": e_buyer,
                # fixture: date evidence of ANOTHER year (2027 itself would be the year's evidence)
                "date_day": lambda _v: evidence(facts=[BASE, date("2031-01-15")]),
                "calendar_week": lambda _v: evidence(facts=[BASE, date("2031-04-07")]),
            }.get(other, builder)(2027),
        )
        assert fs, f"the year 2027 is accepted as {other}"
    assert findings("Your order arrives in 2027.", e_amount(2027)), "an amount is no year"
    # and a year-shaped number in another sentence role never rides on the date's year
    assert findings(f"We will refund you with {2000 + v}.", e_year(2000 + v)) or v > 90


# --- number words two to twelve before a time unit, in every sentence (S1c) ----------------------------------
WORD_CASES = [
    (lang, word, val) for lang in LANGS for word, val in NUMBER_WORDS[lang] if 2 <= val <= 12
]


@pytest.mark.parametrize(("lang", "word", "val"), WORD_CASES)
def test_a_number_word_before_a_time_unit_is_a_duration_of_that_length(
    lang: str, word: str, val: int
) -> None:
    text = f"{LEADS[lang]} {DURATION_PHRASE[lang].format(n=word)}."
    assert findings(text, e_days(val)) == [], text
    for other, builder in (
        ("quantity", e_quantity),
        ("weeks", e_weeks),
        ("sku", e_sku),
        ("amount", e_amount),
        ("version", e_version),
    ):
        assert findings(text, builder(val)), f"{text!r}: {val} held only as {other}"
    assert findings(text, e_days(val + 1)), text


# --- ranges, with every dash (S1d, T2) -------------------------------------------------------------------------
DASHES = ["-", "–", "—", "‑", "‒", "−", "―", " - ", " – ", " — "]
RANGE_WORDS = {"en": "to", "de": "bis", "fr": "à", "es": "a", "it": "a", "nl": "tot", "pt": "a"}


@pytest.mark.parametrize("dash", DASHES)
@pytest.mark.parametrize("lang", LANGS)
def test_a_range_needs_both_ends_in_the_unit_of_the_word_after_it(dash: str, lang: str) -> None:
    for a, b in ((5, 10), (7, 14), (30, 45)):
        text = f"{LEADS[lang]} {DURATION_PHRASE[lang].format(n=f'{a}{dash}{b}')}."
        both = evidence(facts=[BASE, days(a), days(b)])
        assert findings(text, both) == [], text
        for bad in (
            evidence(facts=[BASE, days(a)]),  # one end missing
            evidence(facts=[BASE, goods(a), goods(b)]),  # both ends, other role
            evidence(facts=[BASE, weeks(a), weeks(b)]),  # both ends, other unit
            evidence(facts=[BASE, money(a * 100), money(b * 100)]),
            evidence(facts=[BASE]),
        ):
            assert findings(text, bad), (text, "accepted with the ends in another role")


@pytest.mark.parametrize("lang", LANGS)
def test_a_range_with_its_range_word_is_checked_like_the_dash(lang: str) -> None:
    word = RANGE_WORDS[lang]
    text = f"{LEADS[lang]} {DURATION_PHRASE[lang].format(n=f'5 {word} 10')}."
    assert findings(text, evidence(facts=[BASE, days(5), days(10)])) == [], text
    assert findings(text, evidence(facts=[BASE, goods(5), goods(10)])), text
    assert findings(text, evidence(facts=[BASE, days(5)])), text


def test_an_evidence_range_accepts_only_that_range() -> None:
    ev = evidence(facts=[BASE], texts=["Refunds reach the account within 5–10 business days."])
    assert findings("Refunds arrive within 5-10 business days.", ev) == []
    assert findings("Refunds arrive within 5 to 10 business days.", ev) == []
    assert findings("Refunds arrive within 6-10 business days.", ev)
    assert findings("Refunds arrive within 5-9 business days.", ev)
    assert findings("Refunds arrive within 5-10 weeks.", ev)
    assert findings("Refunds arrive within 5-10 pieces.", ev)
