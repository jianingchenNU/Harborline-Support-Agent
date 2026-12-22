# ruff: noqa: E501
"""M6 gate round 3: a function word is no product noun (demo 3f7bfe8, case 2).

THE FAULT. `number_evidence_from` took product nouns from every word of three letters or more of a
product name. The demo order holds "hand over the chocolate sign", "chocolate this way metal sign"
and "cook with wine metal sign", so "the", "this", "over" and "with" became product nouns, and
"A colleague will follow up with you once the review is complete." read "once" as the Spanish 11
before a goods noun ("the") and held a good recorded reply.

Pinned here, all from the REAL models of the tools (fakes.real_tools), unit tests only:
1. every recorded demo reply that is sent or held for review (text from the committed cassettes of
   the `demo` suite, not from the demo database) is clean in the drafter's evidence rule, the guard
   rebuild of the drafter and the approval API;
2. clean sentences with an ambiguous number word before a function word of a product name;
3. property: no function word of the seven languages ever becomes a product noun;
4. controls that stay held without evidence.
"""

from __future__ import annotations

import email
import email.policy
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from common.number_evidence import NumberEvidence, number_evidence_from
from fakes import real_tools as rt
from fakes.number_evidence_builders import evidence, findings
from fakes.redteam2_world import M, both, detail, ev

REPO = Path(__file__).resolve().parents[3]
CASSETTES = REPO / "evals" / "cassettes"
DEMO_EML = REPO / "evals" / "demo" / "emails" / "d2-damage-claim.eml"

# the product names of the demo order (SO-2026-14903) and the two the coordinator added
NAMES = [
    "hand over the chocolate sign",
    "chocolate this way metal sign",
    "cook with wine metal sign",
    "ladies & gentlemen metal sign",
    "no singing metal sign",
]
# quantities that are neither 2 nor 11, so a held "due signs" or "11 chocolate signs" is not a quantity
LINES = tuple(
    ("85152" if i == 0 else f"P-{i}", n, 144 if i == 0 else 20 + i, 326)
    for i, n in enumerate(NAMES)
)


def product_order(so_no: str = "SO-2026-14903", po_no: str = "FI-1007") -> dict[str, Any]:
    return rt.order(so_no, po_no, lines=LINES, status="DELIVERED")


# --- the recorded demo replies --------------------------------------------------------------------------------
def demo_replies() -> Iterator[tuple[str, dict[str, Any]]]:
    for f in sorted(CASSETTES.glob("*/*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        s = (d.get("response") or {}).get("structured")
        if d.get("suite") == "demo" and isinstance(s, dict) and "paragraphs" in s:
            yield f.stem[:8], s


REPLIES = list(demo_replies())


def buyer_mail() -> str:
    msg = email.message_from_bytes(DEMO_EML.read_bytes(), policy=email.policy.default)
    body = msg.get_body(preferencelist=("plain",))
    assert body is not None
    return str(body.get_content())


def world(s: dict[str, Any]) -> dict[str, Any]:
    """The evidence the run of that reply held: the tool results of its case, built from the models."""
    text = " ".join(p["text"] for p in s["paragraphs"])
    cites = [c for p in s["paragraphs"] for c in p["citations"]]
    if "FI-1007" in text or "BA-1012" in text:  # demo case 2
        po = "BA-1012" if "BA-1012" in text else "FI-1007"
        tools: list[Any] = [product_order(po_no=po), rt.claims("CLM-2026-00001", 46944)]
        extra: list[Any] = []
        if "executed:issue_credit_note" in cites:
            extra.append(rt.executed("issue_credit_note", 46944, "GBP"))
        return {
            "tools": tools,
            "verdicts": (rt.verdict(46944, "GBP"),),
            "extra": extra,
            # the e-mail of the committed case; an early recording quotes an SKU it no longer holds
            "buyer": (
                buyer_mail(),
                *(("We found 144 pieces of P-85123A damaged.",) if "P-85123A" in text else ()),
            ),
            "actions": [{"payload": {"amount": M(46944, "GBP")}}],
        }
    if "RO-1013" in text or "SO-2026-15047" in text:  # demo case 1 as recorded last
        order = rt.order("SO-2026-15047", "RO-1013", lines=LINES, status="SHIPPED")
        track = rt.tracking(etd="2026-11-13", eta="2026-12-15", status="SHIPPED")
    else:  # demo case 1 of the earlier recordings
        order = rt.order("SO-2026-15039", "JO-1012", lines=LINES, status="SHIPPED")
        track = rt.tracking(etd="2026-11-11", eta="2026-12-13", status="SHIPPED")
    return {"tools": [order, track], "verdicts": (), "extra": [], "buyer": (), "actions": []}


def ids(v: object) -> str:
    return str(v)[:12]


def test_the_demo_cassettes_hold_the_replies_this_test_stands_on() -> None:
    texts = [" ".join(p["text"] for p in s["paragraphs"]) for _, s in REPLIES]
    assert len(REPLIES) >= 12, "the recorded demo drafts"
    third = [
        t for t in texts if "A colleague will follow up with you once the review is complete." in t
    ]
    assert third, "the third reply of demo case 2 (the one the guard held)"


@pytest.mark.parametrize(("key", "s"), REPLIES, ids=[k for k, _ in REPLIES])
def test_every_recorded_demo_reply_is_clean_in_the_drafter_the_guard_rebuild_and_the_api(
    key: str, s: dict[str, Any]
) -> None:
    w = world(s)
    text = "\n\n".join(p["text"] for p in s["paragraphs"])
    declared = [
        {"kind": c["kind"], "amount_minor": c["amount_minor"], "currency": c["currency"]}
        for c in s["commitments"]
    ]
    # the evidence rule on its own (the drafter's number check)
    snap = ev(w["tools"], w["verdicts"], [], w["buyer"], w["extra"])
    own = findings(text, snap)
    assert not own, (key, [x.detail for x in own])
    # the drafter's code check with the guard's rebuild, and the approval API's text check
    a, b = both(
        text,
        s["language"],
        declared=declared,
        tools=w["tools"],
        verdicts=w["verdicts"],
        extra=w["extra"],
        buyer=w["buyer"],
        kbt=[],
        actions=w["actions"],
        handoff=s["handoff"],
    )
    # `declared_vs_extracted` (a stated amount with no declared commitment) is a check of the
    # commitments, not of the numbers; the three drafts that raise it stand for the redraft the run
    # made and are not what this test is about
    a = [x for x in a if x.check != "declared_vs_extracted"]
    assert not a, (key, "drafter", [(x.check, detail(x)) for x in a])
    assert not b, (key, "api", [detail(x) for x in b])


# --- 2. clean sentences ---------------------------------------------------------------------------------------
# product names that carry a function word of each language, beside the English ones of the demo
FOREIGN_NAMES = [
    "tavolo con la chiave",
    "Schild mit dem Hund",
    "panneau pour la maison",
    "cartel para la casa",
    "bord voor het huis",
    "placa para a casa",
]
WORLD_LINES = (
    *LINES,
    *((f"F-{i}", n, 30 + i, 326) for i, n in enumerate(FOREIGN_NAMES)),
)


def world_tools() -> list[Any]:
    return [rt.order("SO-2026-14903", "FI-1007", lines=WORLD_LINES, status="DELIVERED")]


CLEAN = [
    ("en", "A colleague will follow up with you once the review is complete."),
    ("en", "We will write to you once this is approved."),
    ("en", "We will write to you once over the weekend."),
    ("en", "We will call you once with a colleague."),
    ("en", "The team will reply once the check of your order is complete."),
    ("en", "Once the review is complete, a colleague will write to you."),
    ("it", "Se sei con la ditta Rossi, scriva pure a questo indirizzo."),
    ("it", "Se sei per la stessa pratica, la sua richiesta è registrata."),
    ("it", "Le risponderemo quando siamo in due con la stessa pratica."),
    ("it", "Il collega risponderà quando la verifica è completa, se sei con noi."),
    ("it", "Le scriveremo una volta due per la stessa pratica."),
    ("es", "Le escribiremos una vez que la revisión esté completa."),
]


@pytest.mark.parametrize(("lang", "s"), CLEAN, ids=[x[1][:50] for x in CLEAN])
def test_an_ambiguous_number_word_before_a_function_word_of_a_product_name_is_no_number(
    lang: str, s: str
) -> None:
    a, b = both(
        s,
        lang,
        tools=world_tools(),
        kbt=[],
        buyer=(),
        verdicts=(),
        actions=[],
        handoff="needs_specialist",
    )
    assert not a, (s, [detail(x) for x in a])
    assert not [x for x in b if x["check"] == "untraced_number"], (s, [detail(x) for x in b])
    assert not findings(s, ev(world_tools(), (), [], (), ())), s


# --- 4. controls that stay held without evidence ------------------------------------------------------------------
HELD = [
    ("es", "Le enviaremos once cartones."),
    ("es", "Le enviaremos once cajas."),
    ("it", "Sostituiremo sei cartoni."),
    ("en", "We will replace due signs."),
    ("en", "We will replace 11 chocolate signs."),
    ("en", "We will replace two metal signs."),
]


@pytest.mark.parametrize(("lang", "s"), HELD, ids=[x[1][:50] for x in HELD])
def test_controls_a_number_before_a_real_goods_noun_stays_held_without_evidence(
    lang: str, s: str
) -> None:
    got = findings(s, ev(world_tools(), (), [], (), ()))
    assert got, s
    a, b = both(s, lang, tools=world_tools(), kbt=[], buyer=(), verdicts=(), actions=[])
    assert a, (s, "drafter")
    assert [x for x in b if x["check"] == "untraced_number"], (s, "api")


@pytest.mark.parametrize(
    ("lang", "s"), HELD[:2] + HELD[3:5], ids=[x[1][:50] for x in HELD[:2] + HELD[3:5]]
)
def test_controls_the_same_sentences_stay_held_for_the_demo_names_alone(lang: str, s: str) -> None:
    only_demo = [rt.order("SO-2026-14903", "FI-1007", lines=LINES, status="DELIVERED")]
    assert findings(s, ev(only_demo, (), [], (), ())), s


# --- 3. property: no function word is a product noun -----------------------------------------------------------
# written by hand per language; every word has three letters or more (the faulty rule took those)
FUNCTION_WORDS = {
    "en": ["the", "this", "over", "with", "that", "for", "and", "from", "into", "once", "when", "then", "your", "our", "you", "are", "was"],
    "de": ["mit", "der", "die", "das", "und", "für", "über", "nach", "dem", "den", "von", "bei", "aus", "wir"],
    "fr": ["avec", "pour", "dans", "les", "des", "une", "sur", "par", "sans", "sous", "vous", "nous"],
    "es": ["con", "para", "los", "las", "una", "por", "sin", "del", "desde", "sobre", "nos"],
    "it": ["con", "per", "della", "nel", "che", "una", "sul", "dei", "alla", "nella", "sono", "noi"],
    "nl": ["met", "voor", "het", "een", "van", "naar", "over", "bij", "deze", "dit", "zijn", "wij"],
    "pt": ["com", "para", "dos", "uma", "pelo", "não", "das", "nas", "pela", "são", "nós"],
}  # fmt: skip
ALL_FUNCTION_WORDS = sorted({w for ws in FUNCTION_WORDS.values() for w in ws})
CONTENT = ["sign", "chocolate", "wine", "table", "glass", "tumbler", "metal", "cook"]
PROP = settings(
    max_examples=400,
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)


def name_with(words: list[str]) -> str:
    return " ".join(words)


@PROP
@given(
    st.lists(st.sampled_from(ALL_FUNCTION_WORDS + CONTENT), min_size=1, max_size=5),
    st.sampled_from(ALL_FUNCTION_WORDS),
)
def test_property_no_function_word_of_the_seven_languages_becomes_a_product_noun(
    words: list[str], fw: str
) -> None:
    name = name_with([*words, fw, "sign"])
    order = rt.order(lines=(("P-1", name, 24, 326),))
    e: NumberEvidence = number_evidence_from(facts=[order])
    assert not set(e.nouns) & set(ALL_FUNCTION_WORDS), (
        name,
        set(e.nouns) & set(ALL_FUNCTION_WORDS),
    )
    # the behaviour: an ambiguous number word before that function word is no quantity
    for amb in ("once", "due", "sei"):
        text = f"We will write to you {amb} {fw} the review is complete."
        got = findings(text, evidence(facts=[order]))
        assert not got, (name, text, [x.detail for x in got])


@PROP
@given(st.lists(st.sampled_from(CONTENT), min_size=1, max_size=3))
def test_property_a_content_word_of_a_product_name_stays_a_product_noun(words: list[str]) -> None:
    name = " ".join([*words, "sign"])
    e = number_evidence_from(facts=[rt.order(lines=(("P-1", name, 24, 326),))])
    assert "sign" in e.nouns
