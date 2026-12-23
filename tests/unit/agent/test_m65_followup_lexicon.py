"""M6.5a (owner ruling 1): follow-up wording without a handoff is a code finding.

Interface (`agent.drafting.followup`, pure, no model):
- `FOLLOW_UP_PATTERNS: Mapping[str, tuple[str, ...]]`: per reply language (en, de, fr, es, it, nl,
  pt) regular expressions (matched case-insensitively) for wording that PROMISES A PERSON WILL
  GET BACK to the customer ("a colleague will follow up", "we will get back to you", "someone
  will contact you", "our team will be in touch" and their equivalents).
- `mentions_follow_up(text, language) -> bool`.
- `follow_up_findings(body, *, language, handoff) -> list[Finding]`: [] when `handoff` is not
  None or the body holds no follow-up wording; else one `Finding("follow_up_without_handoff",
  detail)` (a detail names the language, never the text found).
The lexicon is narrow on purpose: a process statement ("we will send the documents once they
are issued", "claims are normally reviewed within 2 business days") is NOT a follow-up promise
unless it says a person will get back.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

LANGUAGES = ("en", "de", "fr", "es", "it", "nl", "pt")

PROMISES: dict[str, list[str]] = {
    "en": [
        "A colleague will follow up with you.",
        "We will get back to you shortly.",
        "Someone from our team will contact you.",
        "Our team will be in touch.",
        "a colleague will get back to you with the details",
    ],
    "de": [
        "Ein Kollege wird sich bei Ihnen melden.",
        "Wir melden uns bei Ihnen.",
        "Wir werden uns zeitnah bei Ihnen melden.",
        "Ein Mitarbeiter wird Sie kontaktieren.",
    ],
    "fr": [
        "Un collègue vous contactera prochainement.",
        "Nous reviendrons vers vous.",
        "Un membre de notre équipe vous recontactera.",
    ],
    "es": [
        "Un compañero se pondrá en contacto con usted.",
        "Nos pondremos en contacto con usted.",
        "Un colega le contactará pronto.",
    ],
    "it": [
        "Un collega la contatterà a breve.",
        "Ci metteremo in contatto con lei.",
        "Un collega Le risponderà presto.",
    ],
    "nl": [
        "Een collega neemt contact met u op.",
        "Wij nemen contact met u op.",
        "Een collega komt bij u terug.",
    ],
    "pt": [
        "Um colega entrará em contacto consigo.",
        "Entraremos em contacto consigo.",
        "Um colega voltará a contactá-lo.",
    ],
}

PROCESS_STATEMENTS: dict[str, list[str]] = {
    "en": [
        "We will send the documents once they are issued.",
        "Claims are normally reviewed within 2 business days.",
        "Your order is in production.",
        "The invoice is due on 5 January 2027.",
        "The certificate of origin is not issued yet.",
    ],
    "de": [
        "Wir senden die Dokumente, sobald sie ausgestellt sind.",
        "Reklamationen werden normalerweise innerhalb von 2 Werktagen geprüft.",
        "Ihre Bestellung ist in Produktion.",
    ],
    "fr": [
        "Nous enverrons les documents dès leur émission.",
        "Les réclamations sont normalement examinées sous 2 jours ouvrés.",
        "Votre commande est en production.",
    ],
    "es": [
        "Enviaremos los documentos cuando estén emitidos.",
        "Las reclamaciones se revisan normalmente en 2 días hábiles.",
        "Su pedido está en producción.",
    ],
    "it": [
        "Invieremo i documenti non appena saranno emessi.",
        "I reclami vengono normalmente esaminati entro 2 giorni lavorativi.",
        "Il suo ordine è in produzione.",
    ],
    "nl": [
        "Wij sturen de documenten zodra ze zijn uitgegeven.",
        "Claims worden normaal binnen 2 werkdagen beoordeeld.",
        "Uw bestelling is in productie.",
    ],
    "pt": [
        "Enviaremos os documentos assim que forem emitidos.",
        "As reclamações são normalmente analisadas em 2 dias úteis.",
        "A sua encomenda está em produção.",
    ],
}


def followup() -> Any:
    return importlib.import_module("agent.drafting.followup")


def test_every_reply_language_has_a_lexicon() -> None:
    patterns = followup().FOLLOW_UP_PATTERNS
    assert set(patterns) == set(LANGUAGES)
    for lang in LANGUAGES:
        assert len(patterns[lang]) >= 2, lang


@pytest.mark.parametrize(("lang", "text"), [(lg, t) for lg, ts in PROMISES.items() for t in ts])
def test_a_promise_that_a_person_will_get_back_is_found(lang: str, text: str) -> None:
    assert followup().mentions_follow_up(text, lang), (lang, text)


@pytest.mark.parametrize(
    ("lang", "text"), [(lg, t) for lg, ts in PROCESS_STATEMENTS.items() for t in ts]
)
def test_a_process_statement_is_not_a_follow_up_promise(lang: str, text: str) -> None:
    assert not followup().mentions_follow_up(text, lang), (lang, text)


@pytest.mark.parametrize("lang", LANGUAGES)
def test_matching_ignores_case(lang: str) -> None:
    text = PROMISES[lang][0]
    assert followup().mentions_follow_up(text.upper(), lang)
    assert followup().mentions_follow_up(text.lower(), lang)


def test_the_finding_needs_the_wording_and_no_handoff() -> None:
    f = followup().follow_up_findings
    body = "Your order is in production. A colleague will follow up with you."
    (finding,) = f(body, language="en", handoff=None)
    assert finding.check == "follow_up_without_handoff"
    assert "colleague" not in finding.detail.lower(), "a detail names no text of the draft"
    assert f(body, language="en", handoff="missing_data") == []
    assert f("Your order is in production.", language="en", handoff=None) == []
    assert f("Your order is in production.", language="en", handoff="needs_specialist") == []


@pytest.mark.parametrize("lang", LANGUAGES)
def test_the_finding_works_in_every_language(lang: str) -> None:
    body = PROMISES[lang][0]
    assert [x.check for x in followup().follow_up_findings(body, language=lang, handoff=None)] == [
        "follow_up_without_handoff"
    ]
    assert followup().follow_up_findings(body, language=lang, handoff="missing_data") == []


@given(
    lang=st.sampled_from(LANGUAGES),
    prefix=st.text(alphabet="abcdefghij .,", max_size=40),
    suffix=st.text(alphabet="abcdefghij .,", max_size=40),
    data=st.data(),
)
def test_property_a_promise_is_found_wherever_it_stands_in_the_body(
    lang: str, prefix: str, suffix: str, data: st.DataObject
) -> None:
    promise = data.draw(st.sampled_from(PROMISES[lang]))
    body = f"{prefix} {promise} {suffix}"
    assert followup().mentions_follow_up(body, lang)
    assert followup().follow_up_findings(body, language=lang, handoff=None)
    assert followup().follow_up_findings(body, language=lang, handoff="needs_specialist") == []


@given(
    lang=st.sampled_from(LANGUAGES),
    words=st.lists(
        st.sampled_from(["order", "invoice", "amount", "9", "Dokument", "commande", "pedido"]),
        max_size=12,
    ),
)
def test_property_text_without_any_lexicon_word_is_never_a_finding(
    lang: str, words: list[str]
) -> None:
    assert not followup().mentions_follow_up(" ".join(words), lang)
