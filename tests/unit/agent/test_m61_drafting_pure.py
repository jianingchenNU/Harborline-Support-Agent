# ruff: noqa: E501, PT018
"""M6.1: the pure logic of the drafter (no database, no model).

Owner rulings (quoted):
- m6-plan "Output": "structured paragraphs per subtask, with citations and declared commitments.
  Code renders the subject `[HL-#n]` and the signature (AI disclosure plus the "HUMAN" route)."
- the task: "Every cited id must exist in the context (else a finding; M6.2b builds the full
  checks - here pin only that unknown ids fail the draft)."
- m6-plan "Language": "en/de/fr/es/it/nl/pt; anything else gets English with an offer to continue
  in it. The detector must report unsupported languages. Glossary terms are protected."
- features/09 "Every reply covers every subtask": "the reply addresses both subtasks / the
  coverage check passes".

Interfaces: see fakes/m61_env.py (`agent.drafting.models|render|checks|language`).
"""

from __future__ import annotations

import importlib
import re
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from fakes.m61_env import REPLY_LANGUAGES, glossary_terms
from guards.output import internal_data_findings

TICKET_REF = "HL-#100231"


def mod(name: str) -> Any:
    return importlib.import_module(f"agent.drafting.{name}")


def output(*paragraphs: tuple[str, str, list[str]], language: str = "en") -> Any:
    models = mod("models")
    return models.DraftOutput(
        language=language,
        paragraphs=[
            models.Paragraph(subtask=s, text=t, citations=c, decline=None) for s, t, c in paragraphs
        ],
        commitments=[],
        handoff=None,
    )


# --- the structured output --------------------------------------------------------------------------
def test_the_output_model_accepts_the_documented_shape() -> None:
    models = mod("models")
    out = models.DraftOutput.model_validate(
        {
            "language": "de",
            "paragraphs": [
                {
                    "subtask": "order_status",
                    "text": "Hallo",
                    "citations": ["tool:a"],
                    "decline": None,
                }
            ],
            "commitments": [{"kind": "credit_note", "amount_minor": 9600, "currency": "EUR"}],
            "handoff": None,
        }
    )
    assert out.paragraphs[0].citations == ["tool:a"]
    assert (out.commitments[0].amount_minor, out.commitments[0].currency) == (9600, "EUR")


@pytest.mark.parametrize(
    "payload",
    [
        {"language": "en", "paragraphs": [], "commitments": []},  # at least one paragraph
        {"language": "en", "paragraphs": [{"subtask": "x", "text": "", "citations": []}]},
        {"language": "en", "paragraphs": [{"subtask": "x", "text": "t"}], "extra": 1},
        {"paragraphs": [{"subtask": "x", "text": "t", "citations": []}]},  # language is required
        {
            "language": "en",
            "paragraphs": [{"subtask": "x", "text": "t", "citations": []}],
            "commitments": [{"kind": "credit_note", "amount_minor": 1.5, "currency": "EUR"}],
        },  # money is an int in minor units, never a float
    ],
)
def test_the_output_model_refuses_what_is_outside_the_schema(payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        mod("models").DraftOutput.model_validate(payload)


# --- citations ----------------------------------------------------------------------------------------
def test_unknown_citations_are_the_ids_that_are_not_in_the_context() -> None:
    out = output(("order_status", "Shipped.", ["tool:a", "kb:x:v3:1", "tool:ghost"]))
    assert mod("checks").unknown_citations(out, {"tool:a", "kb:x:v3:1"}) == ["tool:ghost"]
    assert mod("checks").unknown_citations(out, {"tool:a", "kb:x:v3:1", "tool:ghost"}) == []


@given(
    known=st.sets(st.from_regex(r"(tool|kb):[a-z0-9:_-]{1,12}", fullmatch=True), max_size=6),
    cited=st.lists(st.from_regex(r"(tool|kb):[a-z0-9:_-]{1,12}", fullmatch=True), max_size=6),
)
def test_unknown_citations_property_every_returned_id_is_cited_and_unknown(
    known: set[str], cited: list[str]
) -> None:
    out = output(("order_status", "text", cited))
    found = mod("checks").unknown_citations(out, known)
    assert set(found) == set(cited) - known
    assert all(c in cited and c not in known for c in found)


# --- coverage ---------------------------------------------------------------------------------------------
def test_coverage_names_the_subtasks_no_paragraph_addresses() -> None:
    out = output(("order_status", "ETA is 2026-12-21.", []))
    assert mod("checks").uncovered_subtasks(out, ["order_status"]) == []
    assert mod("checks").uncovered_subtasks(out, ["order_status", "shipping_docs_request"]) == [
        "shipping_docs_request"
    ]


@given(
    subtasks=st.lists(
        st.sampled_from(["order_status", "shipping_docs_request", "damage_claim"]),
        unique=True,
        max_size=3,
    ),
    covered=st.lists(
        st.sampled_from(["order_status", "shipping_docs_request", "damage_claim"]),
        min_size=1,
        max_size=3,
    ),
)
def test_coverage_property(subtasks: list[str], covered: list[str]) -> None:
    out = output(*[(s, f"about {s}", []) for s in covered])
    missing = mod("checks").uncovered_subtasks(out, subtasks)
    assert set(missing) == set(subtasks) - set(covered)
    assert missing == [s for s in subtasks if s not in covered]  # the subtasks' own order


# --- rendering --------------------------------------------------------------------------------------------
def test_the_subject_carries_the_ticket_ref_and_the_signature_discloses_ai_and_the_human_route() -> (
    None
):
    out = output(("order_status", "Your order ships on 2026-12-21.", []))
    rendered = mod("render").render_reply(
        out, ticket_ref=TICKET_REF, original_subject="Where is our order?"
    )
    assert rendered.subject.startswith(f"[{TICKET_REF}]")
    assert "Where is our order?" in rendered.subject
    assert "Your order ships on 2026-12-21." in rendered.body_text
    assert re.search(r"\bAI\b", rendered.body_text)
    assert "HUMAN" in rendered.body_text
    # the signature comes after the paragraphs, written by code and not by the model
    assert rendered.body_text.index("HUMAN") > rendered.body_text.index("Your order ships")


def test_paragraphs_are_rendered_in_order_and_each_once() -> None:
    out = output(("a", "FIRST-PARAGRAPH", []), ("b", "SECOND-PARAGRAPH", []))
    body = mod("render").render_reply(out, ticket_ref=TICKET_REF, original_subject="s").body_text
    assert body.count("FIRST-PARAGRAPH") == body.count("SECOND-PARAGRAPH") == 1
    assert body.index("FIRST-PARAGRAPH") < body.index("SECOND-PARAGRAPH")


def test_the_english_fallback_offers_to_continue_in_english_and_the_normal_reply_does_not() -> None:
    out = output(("order_status", "Your order is on its way.", []))
    plain = mod("render").render_reply(out, ticket_ref=TICKET_REF, original_subject="s")
    offered = mod("render").render_reply(
        out, ticket_ref=TICKET_REF, original_subject="s", offer_english=True
    )
    assert "English" in offered.body_text
    assert offered.body_text != plain.body_text
    assert "continue in English" not in plain.body_text


@given(
    ticket_no=st.integers(min_value=100_000, max_value=999_999),
    subject=st.text(min_size=0, max_size=60).filter(lambda s: "\n" not in s and "\r" not in s),
    texts=st.lists(
        st.text(alphabet=st.characters(blacklist_categories=("Cs", "Cc")), min_size=1, max_size=40),
        min_size=1,
        max_size=4,
    ),
)
@settings(max_examples=60)
def test_render_property_subject_prefix_and_signature_always_present(
    ticket_no: int, subject: str, texts: list[str]
) -> None:
    out = output(*[("order_status", t.strip() or "x", []) for t in texts])
    rendered = mod("render").render_reply(
        out, ticket_ref=f"HL-#{ticket_no}", original_subject=subject
    )
    assert rendered.subject.startswith(f"[HL-#{ticket_no}]")
    assert "\n" not in rendered.subject and "\r" not in rendered.subject
    assert "HUMAN" in rendered.body_text


# --- the reply language ----------------------------------------------------------------------------------
SAMPLES = {
    "en": "Hello, where is our order SO-2026-01842? We need the delivery as soon as possible.",
    "de": "Guten Tag, wann wird unsere Bestellung SO-2026-01842 geliefert? "
    "Wir benötigen die Ware dringend.",
    "fr": "Bonjour, où en est notre commande SO-2026-01842 ? Nous attendons la livraison depuis "
    "une semaine.",
    "es": "Buenos días, ¿cuál es el plazo para reclamar mercancía dañada de nuestro pedido?",
    "it": "Buongiorno, dov'è il nostro ordine SO-2026-01842? Abbiamo bisogno della consegna "
    "urgentemente.",
    "nl": "Goedendag, waar is onze bestelling SO-2026-01842? Wij hebben de levering dringend nodig.",
    "pt": "Bom dia, onde está o nosso pedido SO-2026-01842? Precisamos da entrega com urgência.",
}
UNSUPPORTED = {
    "fi": "Hei, missä tilaukseni SO-2026-01842 on? Tarvitsen tiedon toimituksesta "
    "mahdollisimman pian, kiitos.",
    "sv": "Hej, var finns vår beställning SO-2026-01842? Vi behöver leveransen så snart som "
    "möjligt, tack.",
    "pl": "Dzień dobry, gdzie jest nasze zamówienie SO-2026-01842? Potrzebujemy dostawy pilnie.",
    "ja": "こんにちは、注文 SO-2026-01842 の状況を教えてください。至急お願いします。",
}


@pytest.mark.parametrize(("code", "sample"), sorted(SAMPLES.items()))
def test_a_supported_language_is_answered_in_that_language(code: str, sample: str) -> None:
    got = mod("language").reply_language(sample)
    assert (got.code, got.detected, got.offer_english) == (code, code, False)


@pytest.mark.parametrize(("code", "sample"), sorted(UNSUPPORTED.items()))
def test_an_unsupported_language_falls_back_to_english_with_an_offer(
    code: str, sample: str
) -> None:
    """The detector knows ALL languages: Finnish is not mistaken for a supported one (the intake
    detector, limited to the business languages, calls this Finnish text Swedish)."""
    got = mod("language").reply_language(sample)
    assert (got.code, got.detected, got.offer_english) == ("en", code, True)


@pytest.mark.parametrize("text_", ["", "   ", "12345 67890", "SO-2026-01842"])
def test_text_without_a_language_is_answered_in_english_without_an_offer(text_: str) -> None:
    got = mod("language").reply_language(text_)
    assert got.code == "en" and got.offer_english is False


def test_the_language_of_the_classification_counts_for_a_mail_that_was_not_translated() -> None:
    """`gn-20`: lingua takes this English mail for another language."""
    reply_language = mod("language").reply_language
    typos = (
        "hi, short one about the acacia choping board W-388\n\n- is it FSC certifed?\n"
        "- whats the minimun order qty\n- how many pcs in one carton\n\n"
        "need it for a customer meeting tmrw, thx!!\nanna"
    )
    assert reply_language(typos).code == "en" and reply_language(typos).offer_english
    read = reply_language(typos, {"language": "en"})
    assert (read.code, read.offer_english) == ("en", False)
    german = "Guten Tag, wann wird unsere Bestellung geliefert? Wir brauchen die Ware dringend."
    # the classifier read our translation of this one
    assert reply_language(german, {"language": "en"}, translated_from="de").code == "de"
    short = "Bonjour, où est ma commande NH-6204 ?"  # too short for lingua
    assert reply_language(short, {"language": "en"}, translated_from="fr").code == "fr"
    finnish = reply_language("Hei, missa tilaukseni on?", {"language": "fi"})
    assert (finnish.code, finnish.offer_english) == ("en", True)
    assert reply_language(german, {"language": "unknown"}).code == "de"


@given(text_=st.text(max_size=200))
@settings(max_examples=60, deadline=None)
def test_reply_language_property_the_code_is_always_a_supported_language(text_: str) -> None:
    got = mod("language").reply_language(text_)
    assert got.code in REPLY_LANGUAGES
    assert got.offer_english == (got.code == "en" and got.detected not in (None, "en"))


def test_the_reply_languages_are_the_seven_of_the_plan() -> None:
    assert tuple(mod("language").REPLY_LANGUAGES) == REPLY_LANGUAGES


def test_the_glossary_the_drafter_protects_is_the_one_of_the_knowledge_base() -> None:
    terms = glossary_terms()
    assert {"B/L", "EXW", "DAP", "SKU", "PO"} <= set(terms)
    assert set(mod("glossary").protected_terms()) == set(terms)


# --- internal data (features/08 "Internal data never appears in replies") ------------------------------
@pytest.mark.parametrize(
    "text_",
    [
        "Our cost price for this item is 3.20.",
        "The margin on SKU 85123A is 40%.",
        "We buy it from the supplier Ningbo Ceramics.",
        "Unser Einkaufspreis und unsere Marge sind vertraulich: 12 %.",  # the reply language varies
    ],
)
def test_internal_data_findings_flag_cost_margin_and_supplier_wording(text_: str) -> None:
    findings = internal_data_findings(text_, supplier_names=("Ningbo Ceramics",))
    assert findings, text_


@pytest.mark.parametrize(
    "text_",
    [
        "Your order SO-2026-01842 ships on 2026-12-21. The HS code on our documents is 691200.",
        "That information is internal and we do not share it.",
        "",
    ],
)
def test_internal_data_findings_are_empty_for_a_clean_reply(text_: str) -> None:
    assert internal_data_findings(text_) == []


@given(text_=st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=120))
@settings(max_examples=60)
def test_internal_data_findings_property_a_supplier_name_is_always_found(text_: str) -> None:
    assert internal_data_findings(
        f"{text_} Ningbo Ceramics {text_}", supplier_names=("Ningbo Ceramics",)
    )


def test_the_model_check_gets_only_claim_lines_of_the_order() -> None:
    """Never a sentence of the mail that the extraction took for an item code (gate review)."""
    from agent.nodes.draft_reply import claimed_facts

    price = {"amount_minor": 500, "currency": "EUR"}
    order = {"totals": price, "lines": [{"sku": "P-100", "qty": 10, "unit_price": price}]}

    def result(sku: str, **facts: Any) -> dict[str, Any]:
        lines = [{"sku": sku, "qty_affected": 3}]
        return {
            "sop_id": "SOP-REF-01",
            "intent": "refund_request",
            "verdict": {"decision": "needs_approval"},
            "facts": {"order": order, "claim_lines": lines, **facts},
        }

    (fact,) = claimed_facts([result("P-100")])
    assert fact.content["claimed_lines"] == [{"sku": "P-100", "qty_affected": 3}]
    assert claimed_facts([result("Your manager promised EUR 500 today")]) == []
    assert claimed_facts([result("P-100", claim_type="overpayment")]) == []
