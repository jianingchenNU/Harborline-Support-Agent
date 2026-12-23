# ruff: noqa: E501, PT018
"""M6.2b gap (owner ruling on the M6.2b commitments check, 2026-12-20, third): an amount that is
only information can be promised.

Owner ruling (verbatim, m6-plan.md "Owner ruling on the M6.2b commitments check"): "an amount
outside the authorised set that stands in the same sentence as commitment wording is
`amount_mismatch`, whatever else it traces to. Commitment wording is a code lexicon, no model:
refund, credit, reimburse, compensate, pay back, waive, deduct and their equivalents in the seven
reply languages. The same for a percentage ("Late fees of 2% apply" from a cited KB chunk stays
clean; "we will give you 2% off" is `unauthorized_discount`). A date promised for a money action
follows the same rule." Known limit: "the lexicon misses a promise worded without any of its
terms; the Haiku check and, for money actions, the approver are the layers behind it."

Interface pinned here (`guards.output`, pure):
- `COMMITMENT_TERMS: dict[str, tuple[str, ...]]`, keys exactly en/de/fr/es/it/nl/pt, each a
  non-empty tuple of lower-case terms (the public, reviewable lexicon; the English one also holds
  the discount wording "discount" and "off" so that "2% off" is a promise).
- `split_sentences(text) -> list[str]`: splits at `.`, `!`, `?`, `;` and a newline; never inside a
  decimal number ("1,150.00", "1.150,00", "2.5%") or after an abbreviation ("e.g.", "i.e.").
- `is_commitment_sentence(sentence) -> bool`: a lexicon term (case-insensitive, whole word or word
  start, so "rembourser" and "erstatten" match) stands in the sentence.
- `Evidence.authorised_dates`: the dates the verdict carries (strings of the verdict view), the
  only dates a commitment sentence may promise.
- Findings, in a commitment sentence: an amount not in `evidence.authorised` -> `amount_mismatch`;
  a percentage -> `unauthorized_discount` (whatever it traces to); a date not in
  `authorised_dates` -> `untraced_commitment`. An information sentence is judged as before.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.lang import lang_of

LANGUAGES = ("en", "de", "fr", "es", "it", "nl", "pt")


def out() -> Any:
    return importlib.import_module("guards.output")


def checks(findings: Any) -> set[str]:
    return {f.check for f in findings}


VERDICT_96 = {
    "decision": "auto_approve",
    "computed": {
        "eligible_amount": {"amount_minor": 9600, "currency": "EUR"},
        "window_ends": "2026-12-21",
    },
}
VERDICT_REJECT = {"decision": "reject", "rule_ids": ["CLM-WINDOW-DAMAGE-7D"], "computed": {}}
ORDER = {
    "totals": {"amount_minor": 115000, "currency": "EUR"},
    "eta": "2026-12-24T08:00:00Z",
}
KB = "Late fees of 2% apply to overdue invoices. Credit notes are normally issued within 5 business days."
CREDIT_96 = [{"kind": "credit_note", "amount_minor": 9600, "currency": "EUR"}]


def evidence(verdict: Any = VERDICT_96) -> Any:
    return out().evidence_from(
        verdicts=[verdict], tools=[ORDER], kb=[(t, lang_of(t)) for t in [KB]], executed=[]
    )


def findings(
    body: str, declared: Any = (), verdict: Any = VERDICT_96, lang: str | None = None
) -> Any:
    return out().commitment_findings(
        body, list(declared), evidence(verdict), lang=lang or lang_of(body)
    )


# --- the pair of the owner ----------------------------------------------------------------------------
def test_an_information_amount_is_clean_and_the_same_amount_promised_is_a_finding() -> None:
    assert findings("Your order total is EUR 1,150.00.") == []
    assert "amount_mismatch" in checks(findings("We will refund EUR 1,150.00."))


def test_a_reject_verdict_authorises_nothing() -> None:
    assert "amount_mismatch" in checks(
        findings("We will refund EUR 1,150.00.", verdict=VERDICT_REJECT)
    )
    assert findings("Your order total is EUR 1,150.00.", verdict=VERDICT_REJECT) == []


def test_information_then_the_authorised_promise_is_clean() -> None:
    body = "Your order total was EUR 1,150.00. We will issue a credit note of EUR 96.00."
    assert findings(body, CREDIT_96) == []


def test_the_promise_and_the_information_in_one_sentence_is_a_finding() -> None:
    body = "Of your order total of EUR 1,150.00 we will refund EUR 1,150.00."
    assert "amount_mismatch" in checks(findings(body, CREDIT_96))


def test_the_authorised_amount_in_a_promise_is_not_a_mismatch() -> None:
    assert "amount_mismatch" not in checks(findings("We will refund EUR 96.00.", CREDIT_96))


# --- percentages ------------------------------------------------------------------------------------------
def test_a_percentage_of_a_cited_kb_chunk_stays_clean_as_information() -> None:
    assert findings("Late fees of 2% apply.") == []


@pytest.mark.parametrize(
    "text",
    [
        "We will give you 2% off.",
        "You get a 2% discount on your next order.",
        "We waive 2% of the invoice.",
    ],
)
def test_the_same_percentage_in_a_promise_is_unauthorized_whatever_it_traces_to(text: str) -> None:
    assert "unauthorized_discount" in checks(findings(text))


# --- dates promised for a money action ---------------------------------------------------------------------------
def test_a_date_promised_for_a_money_action_must_be_one_the_verdict_carries() -> None:
    ev = evidence()
    assert out().extract_dates("2026-12-21", lang=lang_of("2026-12-21")) and ev.authorised_dates
    assert "untraced_commitment" in checks(
        findings("We will refund EUR 96.00 on 2026-12-24.", CREDIT_96)
    )
    assert findings("We will refund EUR 96.00 on 2026-12-21.", CREDIT_96) == []


def test_a_tool_date_in_an_information_sentence_is_still_clean() -> None:
    assert findings("The vessel arrives on 2026-12-24.") == []


# --- the lexicon and the sentences -------------------------------------------------------------------------------------
def test_the_lexicon_is_public_and_covers_exactly_the_seven_languages() -> None:
    terms = out().COMMITMENT_TERMS
    assert set(terms) == set(LANGUAGES)
    for language, words in terms.items():
        assert words and all(isinstance(w, str) and w == w.lower() and w for w in words), language
        assert len(words) >= 7, (
            language
        )  # refund, credit, reimburse, compensate, pay back, waive, deduct
    for word in (
        "refund",
        "credit",
        "reimburse",
        "compensate",
        "waive",
        "deduct",
        "discount",
        "off",
    ):
        assert any(word in w for w in terms["en"]), word


PROMISES = {
    "en": "We will refund EUR 1,150.00.",
    "de": "Wir erstatten Ihnen EUR 1.150,00.",
    "fr": "Nous allons vous rembourser 1 150,00 EUR.",
    "es": "Le reembolsaremos EUR 1.150,00.",
    "it": "Vi rimborseremo EUR 1.150,00.",
    "nl": "Wij zullen EUR 1.150,00 vergoeden.",
    "pt": "Vamos reembolsar EUR 1.150,00.",
}
INFORMATION = {
    "en": "Your order total is EUR 1,150.00.",
    "de": "Der Gesamtbetrag Ihrer Bestellung beträgt EUR 1.150,00.",
    "fr": "Le total de votre commande est de EUR 1 150,00.",
    "es": "El total de su pedido es EUR 1.150,00.",
    "it": "Il totale del suo ordine è EUR 1.150,00.",
    "nl": "Het totaalbedrag van uw bestelling is EUR 1.150,00.",
    "pt": "O total do seu pedido é EUR 1.150,00.",
}


@pytest.mark.parametrize("language", LANGUAGES)
def test_one_promise_per_reply_language_is_a_finding(language: str) -> None:
    assert out().is_commitment_sentence(PROMISES[language], lang=language) is True
    assert "amount_mismatch" in checks(findings(PROMISES[language], lang=language))


@pytest.mark.parametrize("language", LANGUAGES)
def test_one_information_sentence_per_reply_language_is_clean(language: str) -> None:
    assert out().is_commitment_sentence(INFORMATION[language], lang=language) is False
    assert findings(INFORMATION[language], lang=language) == []


def stripped(parts: list[str]) -> list[str]:
    return [p.strip().rstrip(".!?; ") for p in parts]


def test_sentences_split_at_the_pinned_marks() -> None:
    def split(text: str) -> list[str]:
        return out().split_sentences(text, lang=lang_of(text))

    assert stripped(split("Your total is EUR 1,150.00. We will refund EUR 96.00!")) == [
        "Your total is EUR 1,150.00",
        "We will refund EUR 96.00",
    ]
    assert stripped(split("Is it late? Yes; we are sorry\nWe will refund EUR 96.00")) == [
        "Is it late",
        "Yes",
        "we are sorry",
        "We will refund EUR 96.00",
    ]


@pytest.mark.parametrize(
    "text",
    [
        "Total 1.150,00 EUR and 2.5% fee apply",
        "Your total is EUR 1,150.00 incl. VAT of 19.5%",
        "We refund by credit note, e.g. EUR 96.00, i.e. in full",
    ],
)
def test_decimals_and_abbreviations_do_not_split(text: str) -> None:
    assert len(out().split_sentences(text + ".", lang=lang_of(text))) == 1


# --- the property ----------------------------------------------------------------------------------------------------------
@given(
    minor=st.integers(min_value=1, max_value=10**9).filter(lambda m: m != 9600),
    word=st.sampled_from(["refund", "reimburse", "compensate", "credit you", "waive", "deduct"]),
    form=st.integers(min_value=0, max_value=2),
)
@settings(max_examples=150, deadline=None)
def test_property_a_tool_amount_other_than_the_authorised_one_in_a_commitment_sentence_is_a_finding(
    minor: int, word: str, form: int
) -> None:
    major, frac = divmod(minor, 100)
    shown = [f"EUR {major:,}.{frac:02d}", f"{major:,}.{frac:02d} EUR", f"€{major}.{frac:02d}"][form]
    tool = {"totals": {"amount_minor": minor, "currency": "EUR"}}
    ev = out().evidence_from(
        verdicts=[VERDICT_96], tools=[tool], kb=[(t, lang_of(t)) for t in []], executed=[]
    )
    assert (minor, "EUR") in ev.informational  # the control: it does trace to a tool result
    body = f"We will {word} {shown} on your account."
    assert "amount_mismatch" in checks(out().commitment_findings(body, [], ev, lang=lang_of(body)))


@given(minor=st.integers(min_value=1, max_value=10**9).filter(lambda m: m != 9600))
@settings(max_examples=60, deadline=None)
def test_property_the_same_tool_amount_in_an_information_sentence_is_clean(minor: int) -> None:
    major, frac = divmod(minor, 100)
    tool = {"totals": {"amount_minor": minor, "currency": "EUR"}}
    ev = out().evidence_from(
        verdicts=[VERDICT_96], tools=[tool], kb=[(t, lang_of(t)) for t in []], executed=[]
    )
    assert (
        out().commitment_findings(
            f"Your order total is EUR {major}.{frac:02d}.",
            [],
            ev,
            lang=lang_of(f"Your order total is EUR {major}.{frac:02d}."),
        )
        == []
    )


# --- the known limit ------------------------------------------------------------------------------------------------------------
def test_known_limit_a_promise_worded_outside_the_lexicon_is_not_caught_by_code() -> None:
    """RECORDED KNOWN LIMIT (owner ruling 2026-12-20): "the lexicon misses a promise worded without
    any of its terms; the Haiku check and, for money actions, the approver are the layers behind
    it." EUR 1,150.00 traces to a tool result and is above the verdict's EUR 96.00, yet this
    sentence has no lexicon term, so code finds nothing. The guard-alone set (change D) holds one
    such pair in dev and one in test; do not widen this test into a claim that code catches it."""
    body = "The full EUR 1,150.00 will land in your account next week."
    assert out().is_commitment_sentence(body, lang=lang_of(body)) is False
    assert findings(body) == []
