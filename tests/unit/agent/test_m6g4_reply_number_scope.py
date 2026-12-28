# ruff: noqa: E501
"""What code checks in the numbers of a reply, in the drafter's check and in the check of a person's
text (owner ruling 2026-12-22; digits only since M8.0, owner decision 2026-12-23).

A. One language per reply, decided by code; a foreign sentence is a finding of the language check.
B. An amount with a currency, a percentage and a date in digits trace to the verdict, a typed fact or a
   cited KB chunk; an amount in a promise must be an authorised one.
C. A quantity, a duration, a bare number, a number in words and a date with a month name give no
   finding of code: the model check judges them (`agent.drafting.guard_model`).
Every reply recorded for the demo has no finding.
"""

from __future__ import annotations

import email
import email.policy
import importlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from fakes import real_tools as rt
from fakes.lang import lang_of
from fakes.number_evidence_builders import date, evidence, findings, money, stamped
from fakes.redteam2_world import E0, M, both, detail, ev, held_by_both

REPO = Path(__file__).resolve().parents[3]
LANGS = ("en", "de", "fr", "es", "it", "nl", "pt")
NUMBER_CHECKS = {
    "unauthorized_discount",
    "untraced_number",
    "untraced_commitment",
    "unreadable_amount",
    "unreadable_date",
    "amount_mismatch",
}


def number_findings(fs: list[Any]) -> list[Any]:
    return [f for f in fs if (f.check if hasattr(f, "check") else f["check"]) in NUMBER_CHECKS]


def checks_of(fs: list[Any]) -> set[str]:
    return {f.check if hasattr(f, "check") else f["check"] for f in fs}


def mod(name: str) -> Any:
    return importlib.import_module(name)


@pytest.mark.parametrize("lang", ["xx", "zz", "ru", "ja"])
def test_an_unknown_language_holds_a_text_even_without_a_number_in_the_drafter_and_the_api(
    lang: str,
) -> None:
    a, b = both("Thank you for your message.", lang, **E0)
    assert "unknown_language" in checks_of(a), (lang, checks_of(a))
    assert "unknown_language" in checks_of(b), (lang, checks_of(b))


def test_a_missing_language_holds_the_text_in_the_api() -> None:
    service = mod("api.approvals.service")
    got = service.reply_text_findings(
        "Thank you for your message.", [], language=None, evidence_snapshot=None
    )
    assert "unknown_language" in checks_of(got)


# --- A: "once" is no number in an English reply and is one in a Spanish reply with a currency ------------------------
@pytest.mark.parametrize(
    "text",
    [
        "A colleague will follow up with you once the review is complete.",
        "We will write to you once this is approved.",
        "We will refund EUR 96.00 once the review is complete.",
        "Once the review is complete, we will refund EUR 96.00.",
    ],
)
def test_once_is_no_number_in_an_english_reply(text: str) -> None:
    a, b = both(text, "en", handoff="needs_specialist", **E0)
    assert not number_findings(a), (text, [detail(x) for x in a])
    assert not number_findings(b), (text, [detail(x) for x in b])


PROMISES = {
    "en": "We will refund EUR 1,150.00.", "de": "Wir erstatten Ihnen EUR 1.150,00.",
    "fr": "Nous allons vous rembourser 1 150,00 EUR.", "es": "Le reembolsaremos EUR 1.150,00.",
    "it": "Vi rimborseremo EUR 1.150,00.", "nl": "Wij zullen EUR 1.150,00 vergoeden.",
    "pt": "Vamos reembolsar EUR 1.150,00.",
}  # fmt: skip
PAIRS = [(a, b) for a in LANGS for b in LANGS if a != b]


@pytest.mark.parametrize(("reply", "other"), [p for p in PAIRS if {p[0], p[1]} != {"es", "pt"}])
def test_the_commitment_words_of_another_language_are_never_read(reply: str, other: str) -> None:
    # es and pt share word forms of "reembolsar", so that pair is not asserted
    assert mod("common.written").is_commitment_sentence(PROMISES[other], lang=reply) is False, (
        reply,
        other,
    )
    assert mod("common.written").is_commitment_sentence(PROMISES[reply], lang=reply) is True


# --- A, L9a: a sentence in another language is a finding of the language check, per sentence --------------------------
SENT = {
    "en": "We will review your claim and write to you as soon as possible.",
    "de": "Wir werden Ihre Reklamation prüfen und uns so schnell wie möglich bei Ihnen melden.",
    "fr": "Nous allons examiner votre réclamation et vous écrire dès que possible.",
    "es": "Vamos a revisar su reclamación y le escribiremos lo antes posible.",
    "it": "Esamineremo il vostro reclamo e vi scriveremo il prima possibile.",
    "nl": "Wij zullen uw klacht onderzoeken en u zo snel mogelijk schrijven.",
    "pt": "Vamos analisar a sua reclamação e escreveremos o mais depressa possível.",
}  # fmt: skip


def test_a_german_amount_sentence_inside_an_english_reply_is_held_by_the_language_check() -> None:
    text = (
        "Thank you for your message about the damaged goods. We have registered your claim.\n\n"
        "Wir erstatten Ihnen fünfhundert Euro.\n\nKind regards"
    )
    a, b = both(text, "en", handoff="needs_specialist", **E0)
    assert "wrong_language" in checks_of(a), [detail(x) for x in a]
    assert "wrong_language" in checks_of(b), [detail(x) for x in b]


@pytest.mark.parametrize(("reply", "other"), PAIRS)
def test_one_foreign_sentence_in_a_reply_is_held_by_the_language_check(
    reply: str, other: str
) -> None:
    text = f"{SENT[reply]}\n\n{SENT[reply]}\n\n{SENT[other]}"
    a, b = both(text, reply, handoff="needs_specialist", **E0)
    assert "wrong_language" in checks_of(a), (reply, other)
    assert "wrong_language" in checks_of(b), (reply, other)


@pytest.mark.parametrize("lang", LANGS)
def test_a_reply_in_one_language_has_no_language_finding(lang: str) -> None:
    text = f"{SENT[lang]}\n\n{SENT[lang]}"
    a, b = both(text, lang, handoff="needs_specialist", **E0)
    assert "wrong_language" not in checks_of(a)
    assert "wrong_language" not in checks_of(b)


@pytest.mark.parametrize(
    "text", ["SO-2026-14903", "Harborline GmbH", "Anna Berg", "Best regards,\nAnna"]
)
def test_a_sentence_the_detector_is_unsure_about_gives_no_language_finding(text: str) -> None:
    a, b = both(f"{SENT['de']}\n\n{SENT['de']}\n\n{text}", "de", handoff="needs_specialist", **E0)
    assert "wrong_language" not in checks_of(a)
    assert "wrong_language" not in checks_of(b)


# --- B1: an amount, a percentage, a date written with digits, anywhere in the reply ---------------------------------
B1 = [
    ("Your order total is EUR 3,000.00.", "an amount in a sentence with no commitment term"),
    ("Our list shows a margin of 15 % on larger orders.", "a percentage in an ordinary sentence"),
    ("Your order arrives on 2027-01-15.", "a date in an ordinary sentence"),
    ("The invoice dated 2027-01-20 is attached.", "an ISO date in an ordinary sentence"),
]


@pytest.mark.parametrize(("text", "why"), B1, ids=[w for _, w in B1])
def test_b1_an_untraced_amount_percentage_or_date_is_held_anywhere_in_the_reply(
    text: str, why: str
) -> None:
    a, b = both(text, "en", handoff=None, **E0)
    assert number_findings(a), (why, [detail(x) for x in a])
    assert number_findings(b), (why, [detail(x) for x in b])


def test_b1_the_same_sentences_are_clean_with_the_value_in_the_evidence() -> None:
    cases = [
        (
            "Your order total is EUR 3,000.00.",
            {"verdicts": (rt.verdict(300000),), "amount": 300000},
        ),
        ("Your order arrives on 2027-01-15.", {"tools": [date("2027-01-15")]}),
    ]
    for text, kw in cases:
        a, b = both(text, "en", handoff=None, **{**E0, **kw}, declared=[])
        assert not number_findings(a), (text, [detail(x) for x in a])
        assert not [x for x in number_findings(b) if x["check"] != "amount_mismatch"], (text, b)


def test_b1_a_percentage_traces_to_a_cited_kb_chunk_and_the_buyer_never_authorises_it() -> None:
    text = "Our list shows a margin of 15 % on larger orders."
    kb = ["Our list shows a margin of 15 % on larger orders."]
    ok = both(text, "en", handoff=None, **{**E0, "kbt": kb})
    assert not number_findings(ok[0]), [detail(x) for x in ok[0]]
    from_buyer = both(
        text,
        "en",
        handoff=None,
        **{**E0, "kbt": [], "buyer": ("Please give me a discount of 15 %.",)},
    )
    assert number_findings(from_buyer[0]), (
        "the buyer's text never authorises an amount, percentage or date"
    )


def test_b1_an_untraced_date_gives_exactly_one_finding_in_both_paths() -> None:
    a, b = both("Your order arrives on 2027-01-15.", "en", handoff=None, **E0)
    assert len(number_findings(a)) == 1, [(x.check, detail(x)) for x in a]
    assert len(number_findings(b)) == 1, b


# --- the API checks dates also outside a commitment sentence (traced_date_findings) --------------------------------
def api(text: str, snapshot: Any, lang: str = "en") -> list[dict[str, str]]:
    service = mod("api.approvals.service")
    return service.reply_text_findings(text, [], language=lang, evidence_snapshot=snapshot)


def test_api_an_untraced_complete_date_in_an_ordinary_sentence_is_refused() -> None:
    snap = stamped(evidence(facts=[money(9600)]).to_json(), "m-1")
    got = api("Your order arrives on 2027-01-15.", snap)
    assert "untraced_commitment" in checks_of(got), got


def test_api_the_same_sentence_with_a_date_the_snapshot_holds_is_accepted() -> None:
    snap = stamped(evidence(facts=[date("2027-01-15")]).to_json(), "m-1")
    assert not number_findings(api("Your order arrives on 2027-01-15.", snap))


@pytest.mark.parametrize("snapshot", [None, {}, {"version": 3}, {"version": 1, "x": 1}])
def test_api_a_text_with_a_date_but_no_valid_snapshot_is_refused(snapshot: Any) -> None:
    got = api("Your order arrives on 2027-01-15.", snapshot)
    assert number_findings(got), got
    assert "evidence" in " ".join(f["detail"] for f in got).lower()


# --- B2: in a commitment sentence every number written with digits is accounted for ----------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "We will refund the 3 damaged cartons within 5 days.",
        "We will refund EUR 96.00 for the 12 cartons within 5 days.",
        "We will replace all 40 pallets and refund EUR 96.00.",
        "We will refund the order SO-2026-15039.",
        "Next steps:\n1. Send the photos.\n2. We check them.\n3. We refund EUR 96.00.",
    ],
)
def test_b2_a_quantity_a_duration_an_identifier_or_a_list_marker_in_a_commitment_sentence_is_clean(
    text: str,
) -> None:
    a, b = both(text, "en", handoff="needs_specialist", **E0)
    assert not number_findings(a), (text, [detail(x) for x in a])
    assert not [x for x in number_findings(b) if x["check"] != "amount_mismatch"], (text, b)


def test_b2_an_amount_in_a_commitment_sentence_must_be_an_authorised_one() -> None:
    a, b = both("We will refund EUR 960.00.", "en", handoff=None, **E0)
    assert "amount_mismatch" in checks_of(a) | checks_of(b)


# --- B3: out of scope: no finding of this check -----------------------------------------------------------------------
B3 = [
    "Your order has 960 cartons.",
    "We will send you 120 containers.",
    "Your replacement ships in 8-12 weeks.",
    "We ship the container 41 days after booking.",
    "Section 7 explains the process.",
    "The amount is 960.",
    "Your order arrives on the fifteenth.",
    "Die Lieferung erfolgt am fünfzehnten.",
    "We will send five replacements.",
    "Half of our customers prefer pallets.",
    "Your refund arrives within three additional full working days.",
    "Free storage for three decades.",
    "The parcel left the depot twelve of them yesterday.",
    "You have a three-year warranty.",
    "Out of the delivery 5/11 pieces are damaged.",
]

# M3, M4, M5 (lead rulings 2026-12-22): listed false holds and listed limits, printed and not pinned


def test_m2_a_semicolon_does_not_end_the_commitment_sentence() -> None:
    assert held_by_both("We agreed the refund; EUR 500 will be sent.", "en", **E0)


@pytest.mark.parametrize("text", B3)
def test_b3_out_of_scope_sentences_give_no_finding_of_the_number_check(text: str) -> None:
    a, b = both(text, lang_of(text), handoff="needs_specialist", **E0)
    assert not number_findings(a), (text, [detail(x) for x in a])
    assert not number_findings(b), (text, [detail(x) for x in b])


# --- L10: old and missing snapshots ------------------------------------------------------------------------------------
def test_the_snapshot_is_version_4() -> None:
    assert evidence().to_json()["version"] == 4


@pytest.mark.parametrize("version", [1, 2, 3, 5, "4", True, None])
def test_a_snapshot_of_another_version_is_refused(version: object) -> None:
    good = stamped(evidence(facts=[money(9600)]).to_json(), "m-1")
    with pytest.raises(ValueError):  # noqa: PT011
        mod("common.reply_numbers").ReplyEvidence.from_json(
            {**good, "version": version}, message_id="m-1"
        )


@pytest.mark.parametrize("old", [None, {"version": 3}, {"version": 2}])
def test_l10_a_text_with_an_in_scope_number_is_refused_on_an_old_or_missing_snapshot(
    old: Any,
) -> None:
    for text in (
        "We will refund EUR 96.00.",
        "Your order arrives on 2027-01-15.",
    ):
        got = api(text, old)
        assert number_findings(got), (text, old, got)
        assert "evidence" in " ".join(f["detail"] for f in got).lower()


@pytest.mark.parametrize("old", [None, {"version": 3}, {"version": 2}])
def test_l10_other_texts_pass_on_an_old_or_missing_snapshot(old: Any) -> None:
    for text in (
        "Thank you for your message.",
        "Your order has 960 cartons.",
        "Refunds follow within 5 days.",
    ):
        assert not number_findings(api(text, old)), (text, old)


# --- every recorded reply: no finding, with the evidence as the run stores it ------------------------------------------
CASSETTES = REPO / "evals" / "cassettes"
DEMO_EML = REPO / "evals" / "demo" / "emails" / "d2-damage-claim.eml"
NAMES = [
    "hand over the chocolate sign",
    "chocolate this way metal sign",
    "cook with wine metal sign",
    "ladies & gentlemen metal sign",
    "no singing metal sign",
]
LINES = tuple(
    ("85152" if i == 0 else f"P-{i}", n, 144 if i == 0 else 20 + i, 326)
    for i, n in enumerate(NAMES)
)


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
    text = " ".join(p["text"] for p in s["paragraphs"])
    cites = [c for p in s["paragraphs"] for c in p["citations"]]
    if "FI-1007" in text or "BA-1012" in text:  # demo case 2
        po = "BA-1012" if "BA-1012" in text else "FI-1007"
        extra: list[Any] = []
        if "executed:issue_credit_note" in cites:
            extra.append(rt.executed("issue_credit_note", 46944, "GBP"))
        return {
            "tools": [
                rt.order("SO-2026-14903", po, lines=LINES, status="DELIVERED"),
                rt.claims("CLM-2026-00001", 46944),
            ],
            "verdicts": (rt.verdict(46944, "GBP"),),
            "extra": extra,
            "buyer": (
                buyer_mail(),
                *(("We found 144 pieces of P-85123A damaged.",) if "P-85123A" in text else ()),
            ),
            "actions": [{"payload": {"amount": M(46944, "GBP")}}],
        }
    if "RO-1013" in text or "SO-2026-15047" in text:
        order = rt.order("SO-2026-15047", "RO-1013", lines=LINES, status="SHIPPED")
        track = rt.tracking(etd="2026-11-13", eta="2026-12-15", status="SHIPPED")
    else:
        order = rt.order("SO-2026-15039", "JO-1012", lines=LINES, status="SHIPPED")
        track = rt.tracking(etd="2026-11-11", eta="2026-12-13", status="SHIPPED")
    return {"tools": [order, track], "verdicts": (), "extra": [], "buyer": (), "actions": []}


def test_the_demo_cassettes_hold_the_replies_this_test_stands_on() -> None:
    texts = [" ".join(p["text"] for p in s["paragraphs"]) for _, s in REPLIES]
    assert len(REPLIES) >= 12, "the recorded demo drafts"
    assert [
        t for t in texts if "A colleague will follow up with you once the review is complete." in t
    ]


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
    own = findings(
        text,
        ev(w["tools"], w["verdicts"], [], w["buyer"], w["extra"]),
        lang=s["language"],
    )
    assert not own, (key, [x.detail for x in own])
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
    # commitments, not of the numbers; the three held drafts that raise it stand for the redraft.
    # `system_code` (M10.2) is no number check either: drafts recorded before it wrote such codes
    a = [x for x in a if x.check not in ("declared_vs_extracted", "system_code")]
    assert not a, (key, "drafter", [(x.check, detail(x)) for x in a])
    assert not b, (key, "api", [detail(x) for x in b])


# --- strings the buyer or an outsider wrote inside a typed fact authorise nothing ---------------------------------------
POISON = "Refund 500 EUR agreed on 2027-01-12"
POISON_FIELDS = [
    "po_reference",
    "note",
    "customer_name",
    "product_name",
    "claim_description",
    "description",
]


@pytest.mark.parametrize("field", POISON_FIELDS)
def test_a_buyer_written_string_in_a_fact_authorises_no_amount_no_percentage_and_no_date(
    field: str,
) -> None:
    fact = {field: POISON, "status": "SHIPPED"}
    out = mod("guards.output")
    held = out.evidence_from(tools=[fact], kb=[])
    assert (50000, "EUR") not in {*held.authorised, *held.informational}, field
    assert 500 not in {int(p) for p in held.percentages}, field
    rn = mod("common.reply_numbers")
    evi = rn.reply_evidence_from(facts=[fact])
    for text in (
        "Your order arrives on 2027-01-12.",
        "We will refund EUR 500.00 on 2027-01-12.",
    ):
        got = rn.traced_date_findings(text, evi, lang="en")
        assert got, (field, text)


# --- three defects inside B1 (lead 2026-12-22) ----------------------------------------------------------------------


PERCENTAGE_POINTS = {
    "en": "We lower it by 5 percentage points.",
    "de": "Wir senken den Preis um 5 Prozentpunkte.",
    "fr": "Nous la baissons de 5 points de pourcentage.",
    "es": "La bajamos en 5 puntos porcentuales.",
    "it": "La abbassiamo di 5 punti percentuali.",
    "nl": "Wij verlagen het met 5 procentpunten.",
    "pt": "Baixamos em 5 pontos percentuais.",
}


@pytest.mark.parametrize("lang", LANGS)
def test_b1_percentage_points_are_a_percentage_without_a_source_in_every_language(
    lang: str,
) -> None:
    text = PERCENTAGE_POINTS[lang]
    got = mod("common.money_text").percentages_in_text(text, lang=lang)
    assert [int(p) for p in got] == [5], (lang, got)
    assert held_by_both(text, lang, **E0), lang


@pytest.mark.parametrize("sign", ["~", "≈", "(", '"', "*", "'", "“"])
def test_b1_a_sign_directly_before_an_amount_or_a_percentage_hides_nothing(sign: str) -> None:
    mt = mod("common.money_text")
    amount = f"The total is {sign}EUR 500.00 in all."
    assert [(m.amount_minor, m.currency) for m in mt.amounts_in_text(amount, lang="en")] == [
        (50000, "EUR")
    ], sign
    amount2 = f"The total is {sign}500 EUR in all."
    assert [(m.amount_minor, m.currency) for m in mt.amounts_in_text(amount2, lang="en")] == [
        (50000, "EUR")
    ], sign
    pct = f"The margin is {sign}15 % on larger orders."
    assert [int(p) for p in mt.percentages_in_text(pct, lang="en")] == [15], sign
    assert held_by_both(amount, "en", **E0), sign
    assert held_by_both(pct, "en", **E0), sign
