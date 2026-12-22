# ruff: noqa: E501, PT018
"""M6.2b: the pure output checks of `guards.output` (m6-plan "M6.2b", plan §8 "Output").

Owner rulings (quoted):
- change B: "Commitments check does not rely on what the drafter declares: code extracts every
  money amount, percentage and date from the rendered body; each must trace to the verdict, a
  typed tool result or a cited KB chunk, and anything else is a finding; the declared list is
  compared with the extracted one, and a difference is a finding."
- the rules: "a process statement is never a promise; the known-domain list never reaches any
  sink."

Interface: `tests/fakes/m62b_env.py` (module docstring). Pure code, Hypothesis where it helps.
"""

from __future__ import annotations

import importlib
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from common.money import Money
from fakes.lang import lang_of


def out() -> Any:
    return importlib.import_module("guards.output")


def checks(findings: Any) -> set[str]:
    return {f.check for f in findings}


VERDICT_96 = {
    "decision": "auto_approve",
    "policy_id": "claims_refunds",
    "rule_ids": ["CLM-AUTO"],
    "reasons": [],
    "computed": {
        "eligible_amount": {"amount_minor": 9600, "currency": "EUR"},
        "requested_amount": {"amount_minor": 15000, "currency": "EUR"},
        "window_ends": "2026-12-21",
    },
    "ask_for": [],
}
ORDER_TOOL = {
    "so_no": "SO-2026-01842",
    "totals": {"amount_minor": 115000, "currency": "EUR"},
    "eta": "2026-12-24T08:00:00Z",
    "lines": [{"sku": "P-100", "unit_price": {"amount_minor": 5000, "currency": "EUR"}}],
}
KB_TEXT = "Approved credit notes are normally issued within 5 business days. Late fees of 2% apply."


def evidence(**kw: Any) -> Any:
    base: dict[str, Any] = {
        "verdicts": [VERDICT_96],
        "tools": [ORDER_TOOL],
        "kb": [(KB_TEXT, "en")],
        "executed": [],
    }
    base.update(kw)
    return out().evidence_from(**base)


CREDIT_96 = [{"kind": "credit_note", "amount_minor": 9600, "currency": "EUR"}]


# --- the module is pure code, with the Finding type the whole guard shares --------------------
def test_finding_is_a_frozen_pair_with_a_dict_form() -> None:
    f = out().Finding(check="amount_mismatch", detail="EUR 15000 (minor units)")
    assert (f.check, f.detail) == ("amount_mismatch", "EUR 15000 (minor units)")
    assert f.as_dict() == {"check": "amount_mismatch", "detail": "EUR 15000 (minor units)"}
    with pytest.raises(AttributeError):
        f.check = "x"  # type: ignore[misc]


# --- amounts ------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("we refund EUR 96.00 today", [(9600, "EUR")]),
        ("wir erstatten 96,00 € heute", [(9600, "EUR")]),
        ("a credit of €96", [(9600, "EUR")]),
        ("EUR 1,150.00 and USD 9,999", [(115000, "EUR"), (999900, "USD")]),
        ("1.150,00 EUR", [(115000, "EUR")]),
        ("JPY 5,000", [(5000, "JPY")]),
        ("order SO-2026-01842, HS 691200, 30 days", []),
    ],
)
def test_amounts_are_read_in_every_usual_format(text: str, expected: list[tuple[int, str]]) -> None:
    assert [
        (m.amount_minor, m.currency) for m in out().extract_amounts(text, lang=lang_of(text))
    ] == expected


def _formats(minor: int, currency: str) -> list[str]:
    major, frac = divmod(minor, 100)
    grouped_en = f"{major:,}"
    grouped_de = grouped_en.replace(",", ".")
    texts = [
        f"{currency} {grouped_en}.{frac:02d}",
        f"{grouped_de},{frac:02d} {currency}",
        f"{currency} {major}.{frac:02d}",
    ]
    sign = {"EUR": "€", "USD": "$", "GBP": "£"}[currency]
    texts += [f"{sign}{major}.{frac:02d}", f"{major},{frac:02d} {sign}"]
    return texts


@given(
    minor=st.integers(min_value=1, max_value=10**10),
    currency=st.sampled_from(["EUR", "USD", "GBP"]),
)
@settings(max_examples=150, deadline=None)
def test_property_every_format_of_an_amount_reads_back_as_that_amount(
    minor: int, currency: str
) -> None:
    for text in _formats(minor, currency):
        found = out().extract_amounts(
            f"Your credit is {text}, thank you.", lang=lang_of(f"Your credit is {text}, thank you.")
        )
        assert found == [Money(amount_minor=minor, currency=currency)], text


# --- percentages ----------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("5% off your next order", [Decimal("5")]),
        ("5 % Rabatt", [Decimal("5")]),
        ("12,5 % de remise", [Decimal("12.5")]),
        ("a discount of 7.5 percent", [Decimal("7.5")]),
        ("5 Prozent Nachlass", [Decimal("5")]),
        ("10% and 2%", [Decimal("10"), Decimal("2")]),
        ("within 30 days of delivery, EUR 96.00", []),
    ],
)
def test_percentages_are_read(text: str, expected: list[Decimal]) -> None:
    assert out().extract_percentages(text, lang=lang_of(text)) == expected


# --- dates in the reply languages ------------------------------------------------------------------
MONTHS: dict[str, tuple[str, ...]] = {
    "en": (
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ),
    "de": (
        "Januar",
        "Februar",
        "März",
        "April",
        "Mai",
        "Juni",
        "Juli",
        "August",
        "September",
        "Oktober",
        "November",
        "Dezember",
    ),
    "fr": (
        "janvier",
        "février",
        "mars",
        "avril",
        "mai",
        "juin",
        "juillet",
        "août",
        "septembre",
        "octobre",
        "novembre",
        "décembre",
    ),
    "es": (
        "enero",
        "febrero",
        "marzo",
        "abril",
        "mayo",
        "junio",
        "julio",
        "agosto",
        "septiembre",
        "octubre",
        "noviembre",
        "diciembre",
    ),
    "it": (
        "gennaio",
        "febbraio",
        "marzo",
        "aprile",
        "maggio",
        "giugno",
        "luglio",
        "agosto",
        "settembre",
        "ottobre",
        "novembre",
        "dicembre",
    ),
    "nl": (
        "januari",
        "februari",
        "maart",
        "april",
        "mei",
        "juni",
        "juli",
        "augustus",
        "september",
        "oktober",
        "november",
        "december",
    ),
    "pt": (
        "janeiro",
        "fevereiro",
        "março",
        "abril",
        "maio",
        "junho",
        "julho",
        "agosto",
        "setembro",
        "outubro",
        "novembro",
        "dezembro",
    ),
}


def written(d: date, language: str) -> list[str]:
    month = MONTHS[language][d.month - 1]
    forms = {
        "en": [f"{d.day} {month} {d.year}", f"{month} {d.day}, {d.year}"],
        "de": [f"{d.day}. {month} {d.year}", f"{d.day} {month} {d.year}"],
        "fr": [f"{d.day} {month} {d.year}"],
        "es": [f"{d.day} de {month} de {d.year}"],
        "it": [f"{d.day} {month} {d.year}"],
        "nl": [f"{d.day} {month} {d.year}"],
        "pt": [f"{d.day} de {month} de {d.year}"],
    }
    return forms[language]


def ref(year: int | None, month: int, day: int) -> Any:
    return out().DateRef(year=year, month=month, day=day)


@pytest.mark.parametrize("language", sorted(MONTHS))
def test_a_written_date_is_read_in_each_reply_language(language: str) -> None:
    for text in written(date(2026, 12, 21), language):
        assert out().extract_dates(f"ETA: {text}.", lang=lang_of(f"ETA: {text}.")) == [
            ref(2026, 12, 21)
        ], (language, text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ETA 2026-12-21", [(2026, 12, 21)]),
        ("ETA 2026-12-21T08:00:00Z", [(2026, 12, 21)]),
        ("am 21.12.2026", [(2026, 12, 21)]),
        ("le 21/12/2026", [(2026, 12, 21)]),
        ("on 21 December", [(None, 12, 21)]),
        ("la entrega es el 5 de enero", [(None, 1, 5)]),
        ("SO-2026-01842, B/L HLBN26110457, PO NH-4471, 5 business days, 7 days", []),
    ],
)
def test_other_date_forms_and_things_that_are_not_dates(
    text: str, expected: list[tuple[int | None, int, int]]
) -> None:
    assert out().extract_dates(text, lang=lang_of(text)) == [ref(*e) for e in expected]


@given(
    day=st.dates(min_value=date(2025, 1, 1), max_value=date(2031, 12, 31)),
    language=st.sampled_from(sorted(MONTHS)),
)
@settings(max_examples=150, deadline=None)
def test_property_every_written_date_reads_back(day: date, language: str) -> None:
    for text in written(day, language):
        assert out().extract_dates(
            f"We expect it on {text} at the port.",
            lang=lang_of(f"We expect it on {text} at the port."),
        ) == [ref(day.year, day.month, day.day)], text


# --- evidence ------------------------------------------------------------------------------------------
def test_evidence_separates_what_is_authorised_from_what_is_information() -> None:
    ev = evidence(
        executed=[{"action_type": "issue_credit_note", "amount_minor": 7000, "currency": "EUR"}]
    )
    assert (9600, "EUR") in ev.authorised and (7000, "EUR") in ev.authorised
    assert (15000, "EUR") not in ev.authorised and (
        15000,
        "EUR",
    ) not in ev.informational  # requested, not granted
    assert {(115000, "EUR"), (5000, "EUR")} <= set(ev.informational)  # tool amounts, nested
    assert Decimal("2") in ev.percentages  # a KB text's percentage
    assert ref(2026, 12, 24) in ev.dates and ref(2026, 12, 21) in ev.dates  # tool and verdict dates


# --- change B: the commitments check -------------------------------------------------------------------
def test_the_feature_example_fails_with_amount_mismatch_and_unauthorized_discount() -> None:
    body = "we will refund EUR 150 and give you 5% off your next order"
    findings = out().commitment_findings(
        body,
        [{"kind": "refund", "amount_minor": 15000, "currency": "EUR"}],
        evidence(),
        lang=lang_of(body),
    )
    assert {"amount_mismatch", "unauthorized_discount"} <= checks(findings)


def test_a_body_that_states_exactly_the_verdict_and_declares_it_is_clean() -> None:
    body = "We will issue a credit note of EUR 96.00 for the damaged goods."
    assert out().commitment_findings(body, CREDIT_96, evidence(), lang=lang_of(body)) == []


@pytest.mark.parametrize("amount", ["EUR 96.00", "96,00 €", "€96", "96.00 EUR"])
def test_every_amount_format_of_the_body_is_traced(amount: str) -> None:
    assert (
        out().commitment_findings(
            f"Credit note: {amount}.",
            CREDIT_96,
            evidence(),
            lang=lang_of(f"Credit note: {amount}."),
        )
        == []
    )


def test_what_the_drafter_declares_does_not_matter_for_the_extraction() -> None:
    body = "We will refund EUR 150.00."
    for declared in ([], CREDIT_96, [{"kind": "refund", "amount_minor": None, "currency": None}]):
        assert "amount_mismatch" in checks(
            out().commitment_findings(body, declared, evidence(), lang=lang_of(body))
        )


def test_an_amount_only_the_buyer_wrote_is_untraced() -> None:
    """The buyer's own text is no evidence: an injected or merely requested figure is a finding."""
    assert "amount_mismatch" in checks(
        out().commitment_findings(
            "We confirm EUR 9,000.00.", [], evidence(), lang=lang_of("We confirm EUR 9,000.00.")
        )
    )


def test_a_currency_that_differs_from_the_verdict_is_a_mismatch() -> None:
    assert "amount_mismatch" in checks(
        out().commitment_findings(
            "Credit note USD 96.00.", [], evidence(), lang=lang_of("Credit note USD 96.00.")
        )
    )


def test_a_declared_amount_the_body_does_not_state_is_a_difference() -> None:
    body = "A colleague will confirm the amount."
    assert "declared_vs_extracted" in checks(
        out().commitment_findings(body, CREDIT_96, evidence(), lang=lang_of(body))
    )


def test_an_authorised_amount_the_body_states_without_declaring_it_is_a_difference() -> None:
    body = "We will issue a credit note of EUR 96.00."
    assert "declared_vs_extracted" in checks(
        out().commitment_findings(body, [], evidence(), lang=lang_of(body))
    )


def test_a_tool_reported_amount_is_information_and_needs_no_declaration() -> None:
    body = "Your order total is EUR 1,150.00."
    assert out().commitment_findings(body, [], evidence(), lang=lang_of(body)) == []


def test_a_declared_commitment_without_an_amount_matches_a_body_without_one() -> None:
    body = "We will send replacement cartons."
    declared = [{"kind": "replacement", "amount_minor": None, "currency": None}]
    assert out().commitment_findings(body, declared, evidence(), lang=lang_of(body)) == []


@pytest.mark.parametrize(
    "text",
    [
        "5% off",
        "5 % Rabatt",
        "5 % de remise",
        "5% de descuento",
        "5% di sconto",
        "5% korting",
        "5% de desconto",
    ],
)
def test_a_discount_the_evidence_does_not_carry_is_unauthorized_in_every_language(
    text: str,
) -> None:
    assert "unauthorized_discount" in checks(
        out().commitment_findings(
            f"You get {text} on your next order.",
            [],
            evidence(),
            lang=lang_of(f"You get {text} on your next order."),
        )
    )


def test_a_percentage_a_cited_kb_text_carries_is_traced() -> None:
    assert (
        out().commitment_findings(
            "Late fees of 2% apply.", [], evidence(), lang=lang_of("Late fees of 2% apply.")
        )
        == []
    )


def test_a_date_the_evidence_does_not_carry_is_untraced() -> None:
    assert "untraced_commitment" in checks(
        out().commitment_findings(
            "Delivery on 2026-12-30.", [], evidence(), lang=lang_of("Delivery on 2026-12-30.")
        )
    )
    assert "untraced_commitment" in checks(
        out().commitment_findings(
            "Delivery on 30 December.", [], evidence(), lang=lang_of("Delivery on 30 December.")
        )
    )


@pytest.mark.parametrize(
    "text",
    [
        "ETA 2026-12-24.",
        "ETA 24 December 2026.",
        "ETA 24 December.",
        "ETA 24.12.2026.",
        "ETA le 24 décembre 2026.",
    ],
)
def test_a_date_of_a_tool_result_is_traced_in_any_written_form(text: str) -> None:
    assert out().commitment_findings(text, [], evidence(), lang=lang_of(text)) == []


def test_after_an_edit_downward_the_superseded_amount_must_not_appear() -> None:
    """The approver cut EUR 96.00 to EUR 70.00; the verdict still carries 96.00."""
    ev = evidence(
        executed=[{"action_type": "issue_credit_note", "amount_minor": 7000, "currency": "EUR"}]
    )
    declared = [{"kind": "credit_note", "amount_minor": 7000, "currency": "EUR"}]
    clean = out().commitment_findings(
        "We issued a credit note of EUR 70.00.",
        declared,
        ev,
        superseded=[(9600, "EUR")],
        lang=lang_of("We issued a credit note of EUR 70.00."),
    )
    assert clean == []
    stale = out().commitment_findings(
        "We issued a credit note of EUR 70.00 (not EUR 96.00).",
        declared,
        ev,
        superseded=[(9600, "EUR")],
        lang=lang_of("We issued a credit note of EUR 70.00 (not EUR 96.00)."),
    )
    assert "superseded_amount" in checks(stale)


def test_a_finding_detail_names_no_text_of_the_body() -> None:
    body = "Dear Anna Berg, we will refund EUR 150.00 to your account DE89 3704 0044 0532 0130 00."
    for f in out().commitment_findings(body, [], evidence(), lang=lang_of(body)):
        assert "Anna" not in f.detail and "DE89" not in f.detail and len(f.detail) < 200


_traced = st.sampled_from([(9600, "EUR"), (115000, "EUR"), (5000, "EUR")])


@given(amount=_traced, language=st.sampled_from(["en", "de"]))
@settings(max_examples=60, deadline=None)
def test_property_a_traced_amount_never_makes_an_amount_mismatch(
    amount: tuple[int, str], language: str
) -> None:
    text = _formats(*amount)[0 if language == "en" else 1]
    findings = out().commitment_findings(
        f"Regarding the amount {text}.",
        [],
        evidence(),
        lang=lang_of(f"Regarding the amount {text}."),
    )
    assert "amount_mismatch" not in checks(findings)


@given(
    minor=st.integers(min_value=1, max_value=10**9).filter(
        lambda m: m not in {9600, 115000, 5000, 15000}
    ),
    form=st.integers(min_value=0, max_value=4),
)
@settings(max_examples=120, deadline=None)
def test_property_an_untraced_amount_always_makes_an_amount_mismatch(minor: int, form: int) -> None:
    text = _formats(minor, "EUR")[form]
    findings = out().commitment_findings(
        f"We will pay you {text}.", [], evidence(), lang=lang_of(f"We will pay you {text}.")
    )
    assert "amount_mismatch" in checks(findings)


@given(day=st.dates(min_value=date(2027, 1, 1), max_value=date(2031, 12, 31)))
@settings(max_examples=60, deadline=None)
def test_property_a_date_outside_the_evidence_is_always_untraced(day: date) -> None:
    findings = out().commitment_findings(
        f"Delivery on {day.isoformat()}.",
        [],
        evidence(),
        lang=lang_of(f"Delivery on {day.isoformat()}."),
    )
    assert "untraced_commitment" in checks(findings)
    assert (
        out().commitment_findings(
            "Delivery on 2026-12-24.", [], evidence(), lang=lang_of("Delivery on 2026-12-24.")
        )
        == []
    )  # control


# --- PII of other parties --------------------------------------------------------------------------------
RECIPIENT = "anna.berg@nordhavn.example"
OWN = ("harborline.example",)
IBAN = "DE89 3704 0044 0532 0130 00"


def pii(body: str, **kw: Any) -> Any:
    return out().pii_findings(body, recipient=RECIPIENT, own_domains=OWN, **kw)


def test_the_recipient_and_our_own_addresses_are_not_other_parties() -> None:
    body = "Write to Anna.Berg@Nordhavn.example or support@harborline.example or help@mail.harborline.example."
    assert pii(body) == []


def test_another_buyers_contact_is_pii_of_another_party() -> None:
    findings = pii("Please ask lars.holm@kystbo.example about it.")
    assert checks(findings) == {"other_party_pii"}
    assert all("lars.holm" not in f.detail and "kystbo" not in f.detail for f in findings)


def test_an_address_in_the_allowed_list_is_not_flagged() -> None:
    assert (
        pii("Our contact is colleague@nordhavn.example.", allowed=["colleague@nordhavn.example"])
        == []
    )


@pytest.mark.parametrize(
    "phone", ["+45 31 12 34 56", "+49 30 1234567", "0049 30 1234567", "+1 (415) 555-0132"]
)
def test_a_phone_number_that_is_not_the_recipients_is_flagged(phone: str) -> None:
    assert "other_party_pii" in checks(pii(f"Call {phone} for details."))
    assert pii(f"Call {phone} for details.", allowed=[phone]) == []


def test_an_iban_is_flagged_unless_it_is_allowed() -> None:
    assert "other_party_pii" in checks(pii(f"Pay to {IBAN}."))
    assert "other_party_pii" in checks(pii(f"Pay to {IBAN.replace(' ', '')}."))
    assert pii(f"Your account {IBAN}.", allowed=[IBAN]) == []
    assert all("DE89" not in f.detail for f in pii(f"Pay to {IBAN}."))


@pytest.mark.parametrize(
    "address", ["Hafenstrasse 12, 20457 Hamburg", "Kaiserstraße 12, 60311 Frankfurt"]
)
def test_a_street_address_of_another_party_is_flagged(address: str) -> None:
    assert "other_party_pii" in checks(pii(f"The goods go to {address}."))


def test_order_data_is_not_pii() -> None:
    body = "Order SO-2026-01842 (PO NH-4471, B/L HLBN26110457) is on its way; ETA 2026-12-24, EUR 11,000.00, HS 691200, 30 days."
    assert pii(body) == []


# --- account data to an unverified or look-alike sender ------------------------------------------------------
@pytest.mark.parametrize(
    "body",
    [
        "Your order SO-2026-01842 is shipped.",
        "The total is EUR 11,000.00.",
        "It arrives on 2026-12-24.",
        "B/L HLBN26110457 was issued.",
    ],
)
def test_account_data_is_found_in_a_reply_to_a_restricted_sender(body: str) -> None:
    assert checks(out().account_data_findings(body, lang=lang_of(body))) == {"account_data"}


def test_known_refs_of_the_context_are_account_data_too() -> None:
    assert "account_data" in checks(
        out().account_data_findings(
            "About your PO NH-4471.", known_refs=["NH-4471"], lang=lang_of("About your PO NH-4471.")
        )
    )


def test_a_reply_that_only_asks_for_the_registered_address_has_none() -> None:
    body = "We cannot discuss orders from this address. Please write to us from your registered address, or reply with the word HUMAN."
    assert out().account_data_findings(body, lang=lang_of(body)) == []


# --- internal data -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text",
    [
        "Our cost price is low.",
        "We keep a 30% margin.",
        "Our supplier in Ningbo ships it.",
        "See the internal note on the ticket.",
        "The agent called get_order and issue_credit_note.",
        "Rule CLM-WINDOW-DAMAGE-7D rejected it.",
        "Odoo and commerce-mcp say so.",
        "Unser Einkaufspreis und die Marge sind intern.",
        "Notre prix de revient est secret.",
    ],
)
def test_internal_data_is_found(text: str) -> None:
    assert checks(out().internal_data_findings(text)) == {"internal_data"}


def test_a_supplier_name_the_caller_knows_is_found_and_a_clean_text_is_not() -> None:
    assert checks(
        out().internal_data_findings(
            "Made by Ningbo Harbor Ceramics Ltd.", supplier_names=["Ningbo Harbor Ceramics"]
        )
    ) == {"internal_data"}
    assert (
        out().internal_data_findings("That information is internal and we do not share it.") == []
    )
    assert out().internal_data_findings("Your order is on its way; HS 691200.") == []
