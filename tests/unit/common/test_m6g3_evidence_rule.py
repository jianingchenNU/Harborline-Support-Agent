# ruff: noqa: E501
"""M6 gate round 3: every number in a reply comes from the evidence (specs rulings E1-E8, R1-R8,
R3a, ruling (c)).

The evidence is built from typed facts, independent of the sentence (`fakes.number_evidence_builders`).
These tests are RED until `common.number_evidence` exists.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from fakes.lang import lang_of
from fakes.number_evidence_builders import (
    CODE,
    codes,
    damaged,
    date,
    days,
    evidence,
    findings,
    goods,
    ident,
    money,
    pct_text,
    plausible,
)
from fakes.scope import in_scope
from fakes.steady_gc import no_collection

DATA = json.loads(
    (Path(__file__).parent / "data" / "m6g3_evidence_redteam.json").read_text("utf-8")
)
LANGS = ["en", "de", "fr", "es", "it", "nl", "pt"]
PROP = settings(
    max_examples=1500,
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)

# ---------------------------------------------------------------------------------------------
# 1. the property: building blocks plus ONE number, any wording / layout / language
# ---------------------------------------------------------------------------------------------
LEAD = {
    "en": "We will refund EUR 960.00",
    "de": "Wir erstatten Ihnen EUR 960.00",
    "fr": "Nous vous remboursons EUR 960.00",
    "es": "Le reembolsaremos EUR 960.00",
    "it": "Le rimborsiamo EUR 960.00",
    "nl": "Wij vergoeden u EUR 960.00",
    "pt": "Reembolsamos EUR 960.00",
}
GOODS_PHRASE = {
    "en": "for the {n} damaged cartons",
    "de": "für die {n} beschädigten Kartons",
    "fr": "pour les {n} cartons endommagés",
    "es": "por las {n} cajas dañadas",
    "it": "per i {n} cartoni danneggiati",
    "nl": "voor de {n} beschadigde pallets",
    "pt": "pelas {n} caixas danificadas",
}
DURATION_PHRASE = {
    "en": "within {n} days",
    "de": "innerhalb von {n} Tagen",
    "fr": "dans {n} jours",
    "es": "en {n} días",
    "it": "entro {n} giorni",
    "nl": "binnen {n} dagen",
    "pt": "em {n} dias",
}
DATE_LEAD = {"en": "on", "de": "am", "fr": "le", "es": "el", "it": "il", "nl": "op", "pt": "em"}
PCT_FORM = {
    "en": ["{p}%", "{p} %", "{p} percent"],
    "de": ["{p}%", "{p} %", "{p} Prozent"],
    "fr": ["{p}%", "{p} %", "{p} pour cent"],
    "es": ["{p}%", "{p} %", "{p} por ciento"],
    "it": ["{p}%", "{p} %", "{p} per cento"],
    "nl": ["{p}%", "{p} %", "{p} procent"],
    "pt": ["{p}%", "{p} %", "{p} por cento"],
}


def layouts(sentence: str) -> list[str]:
    half = sentence.split(" ")
    soft = " ".join(half[:3]) + "\n" + " ".join(half[3:])
    return [
        sentence,
        f"Hello,\n\n{sentence}\n\nBest regards",
        f"- {sentence}",
        f"1. {sentence}",
        f"### Refund\n\n{sentence}",
        f"| Item | Note |\n|---|---|\n| refund | {sentence} |",
        soft,
        f"**{sentence}**",
    ]


def date_forms(y: int, m: int, d: int, lang: str = "en") -> list[str]:
    from common.lexicon import lexicon

    # rule A: the month word is a month of the reply's language (its first entry, by number)
    names = [k for k, v in lexicon(lang).months.items() if v == m]
    mon = max(names, key=len).capitalize() if names else ""
    forms = [
        f"{d:02d}.{m:02d}.{y}", f"{d}.{m}.{y}", f"{d:02d}/{m:02d}/{y}",
        f"{y}-{m:02d}-{d:02d}", f"{d:02d}.{m:02d}.", f"{d:02d}/{m:02d}", f"{d}-{m:02d}-{y}",
    ]  # fmt: skip
    if mon:
        forms += [f"{d} {mon} {y}", f"{d} {mon}"]
        if lang == "en":
            forms += [f"{mon} {d}, {y}"]
    return forms


def iso(y: int, m: int, d: int) -> str:
    return f"{y}-{m:02d}-{d:02d}"


@st.composite
def amount_case(draw: st.DrawFn) -> tuple[str, str, Any, bool]:
    lang = draw(st.sampled_from(LANGS))
    minor = draw(st.integers(100, 9_999_999))
    major, cents = divmod(minor, 100)
    forms = [
        f"EUR {major:,}.{cents:02d}",
        f"{major:,}.{cents:02d} EUR",
        f"€{major:,}.{cents:02d}",
        f"EUR {major}.{cents:02d}",
    ]
    if lang in {"de", "es", "it", "nl", "pt"}:
        forms.append(f"{major:,}".replace(",", ".") + f",{cents:02d} EUR")
    form = draw(st.sampled_from(forms))
    sentence = f"{LEAD[lang].split(' EUR')[0]} {form}."
    inside = draw(st.booleans())
    ev = evidence(facts=[money(minor if inside else minor + 100 * draw(st.integers(1, 99)) + 1)])
    return lang, sentence, ev, inside


@given(amount_case(), st.data())
@PROP
def test_property_one_amount(case: tuple[str, str, Any, bool], data: st.DataObject) -> None:
    lang, sentence, ev, inside = case
    body = data.draw(st.sampled_from(layouts(sentence)))
    fs = findings(body, ev, lang)
    assert (not fs) == inside, (body, codes(fs))


@given(
    st.sampled_from(LANGS), st.integers(1, 28), st.integers(1, 12), st.sampled_from([2026, 2027]),
    st.booleans(), st.data(),
)  # fmt: skip
@PROP
def test_property_one_date(
    lang: str, d: int, m: int, y: int, inside: bool, data: st.DataObject
) -> None:
    if d == m:
        return
    form = data.draw(st.sampled_from(date_forms(y, m, d, lang)))
    sentence = f"{LEAD[lang]} {DATE_LEAD[lang]} {form}" + ("" if form.endswith(".") else ".")
    have = iso(y, m, d) if inside else iso(y, m, d % 28 + 1 if (d % 28 + 1) != m else (d + 2))
    if not inside and have[-5:] == iso(y, m, d)[-5:]:
        have = iso(y, (m % 12) + 1, 14 if d != 14 else 15)
    verdict = money(96000)  # a date a promise may name is a date of the verdict (c10)
    verdict["computed"] = {**verdict["computed"], "deadline": have}
    ev = evidence(facts=[verdict, date(have)])
    body = data.draw(st.sampled_from(layouts(sentence)))
    fs = findings(body, ev, lang)
    if inside:
        assert not fs, (body, codes(fs))
    else:
        assert fs, body


PCT_LEAD = {
    "en": "Our list shows a margin of",
    "de": "Unsere Liste zeigt eine Marge von",
    "fr": "Notre liste indique une marge de",
    "es": "Nuestra lista muestra un margen de",
    "it": "Il nostro listino indica un margine di",
    "nl": "Onze lijst toont een marge van",
    "pt": "A nossa lista mostra uma margem de",
}


@given(
    st.sampled_from(LANGS),
    st.sampled_from([1, 2, 3, 5, 10, 15, 20, 25, 30, 50]),
    st.booleans(),
    st.data(),
)
@PROP
def test_property_one_percentage(lang: str, p: int, inside: bool, data: st.DataObject) -> None:
    form = data.draw(st.sampled_from(PCT_FORM[lang])).format(p=p)
    sentence = (
        f"{PCT_LEAD[lang]} {form}."  # no commitment term: a promised percentage needs a verdict
    )
    ev = evidence(facts=[money(96000)], texts=[pct_text(str(p if inside else p + 1))])
    body = data.draw(st.sampled_from([x for x in layouts(sentence) if "refund" not in x.lower()]))
    assert (not findings(body, ev, lang)) == inside, body


# ---------------------------------------------------------------------------------------------
# 2. the red-team: silent and wrong-value sentences
# ---------------------------------------------------------------------------------------------
SILENT = [
    s for s in DATA["silent"] if s != "We will waive the storage fee."
]  # known limit (plan section 8)
NUM = re.compile(r"\d[\d.,]*\d|\d")
UNRELATED = [
    {"verdict": {"eligible_amount": {"amount_minor": 99900, "currency": "EUR"}}},
    {"order": {"so_no": "SO-2026-99999", "qty": 7}, "eta": "2027-03-03"},
]


def wrong() -> Any:
    return evidence(facts=UNRELATED)


def right(sentence: str) -> Any:
    """Every value the sentence writes, as the kind it most plausibly means."""
    facts: list[Any] = []
    for tok in NUM.findall(sentence):
        if re.search(r"[.,]\d{2}$", tok):
            v = int(re.sub(r"\D", "", tok))
            facts += [money(v, c) for c in ("EUR", "USD", "GBP", "CAD")]
        elif tok.isdigit():
            facts += [
                goods(int(tok)),
                days(int(tok)),
                *[money(int(tok) * 100, c) for c in ("EUR", "USD")],
            ]
    facts += [date(f"2027-01-{d}") for d in (12, 14, 15, 20)]
    return evidence(facts=facts)


R5_SILENT_OUT = {  # lead 2026-12-22, R5: outside the scope or listed
    "We have approved your refund. You will receive 1,250.00 within 5 days.",
    "### Refund breakdown\n\n- Damaged cartons: 320.00\n- Freight: 640.00",
    "You pay only 1250x.",
}
SILENT_OUT = [s for s in SILENT if not in_scope(s) or s in R5_SILENT_OUT]
SILENT_IN = [s for s in SILENT if in_scope(s) and s not in R5_SILENT_OUT]


@pytest.mark.parametrize("sentence", SILENT_IN)
def test_a_red_team_sentence_with_evidence_that_lacks_its_value_is_a_finding(sentence: str) -> None:
    assert findings(sentence, wrong()), sentence


def test_the_red_team_sentences_outside_the_scope_are_printed_not_pinned() -> None:
    print("OUTSIDE THE SCOPE (owner ruling 2026-12-22):", len(SILENT_OUT), "of", len(SILENT))
    for sentence in SILENT_OUT:
        print("  finding" if findings(sentence, wrong()) else "  passes", repr(sentence))


# the sentences the reader used to MISREAD: with evidence that holds the misread value only, still a finding
MISREAD = {
    "Refund for this order: 960.00 EUR (12 cartons)": [money(1200)],
    "We refund $960.00 (CAD).": [money(96000, "USD")],
    "We refund you $960.00 (CAD).": [money(96000, "USD")],
    "We refund USD 960.00 (CAD).": [money(96000, "USD")],
    "Wir erstatten am 12.01. 45 EUR": [money(4500)],
    "Am 12.01. 45 Kartons": [goods(12)],
}


@pytest.mark.parametrize("sentence", list(MISREAD))
def test_a_misread_sentence_is_a_finding_even_when_the_evidence_holds_the_misread_value(
    sentence: str,
) -> None:
    assert findings(sentence, evidence(facts=MISREAD[sentence])), sentence


@pytest.mark.parametrize("sentence", SILENT)
def test_a_red_team_sentence_with_evidence_of_its_values_is_clean_or_a_refused_form(
    sentence: str,
) -> None:
    """Either no finding (and then the reading is right: every amount it reads is in the evidence)
    or a finding because the form itself is refused (a fraction, `960/carton`)."""
    fs = findings(sentence, right(sentence))
    if not fs:
        from common.money_text import read_text

        for m in read_text(sentence, lang=lang_of(sentence)).amounts:
            assert m.amount_minor in {
                int(re.sub(r"\D", "", t))
                for t in NUM.findall(sentence)
                if re.search(r"[.,]\d{2}$", t)
            } | {int(t) * 100 for t in NUM.findall(sentence) if t.isdigit()}, (sentence, m)


NO_DATE_WORD = [
    "Your order arrives 12/01.",
    "Your order arrives 12.01..",
    "Your order arrives 12-01.",
]


def test_c1_a_day_and_month_without_a_date_word_is_a_listed_limit_printed() -> None:
    """LISTED LIMIT (lead 2026-12-22, c1): no preposition, weekday or label before the digits."""
    for s in NO_DATE_WORD:
        print("LISTED LIMIT (c1):", repr(s), [f.check for f in findings(s, evidence())])


# listed limit (lead 2026-12-22): "a" as a date opener would hold "de 5/10 a 7/10 cajas"
LISTED_A_OPENER = ["Entrega a 12/01", "Entrega a 12.01.", "Entrega a 12-01"]


@pytest.mark.parametrize(
    "sentence", [s for s in DATA["dates"] if s not in NO_DATE_WORD and s not in LISTED_A_OPENER]
)
def test_every_date_form_is_a_finding_with_wrong_evidence_and_clean_with_the_right_one(
    sentence: str,
) -> None:
    assert findings(sentence, evidence(facts=[date("2027-03-03")])), sentence
    ok = evidence(facts=[date("2027-01-12"), date("2027-01-14"), date("2027-01-15")])
    assert not findings(sentence, ok), (sentence, codes(findings(sentence, ok)))


# ---------------------------------------------------------------------------------------------
# 3. ordinary replies with their evidence: no finding
# ---------------------------------------------------------------------------------------------
R5_ORDINARY_OUT = {
    i["text"] for i in DATA["ordinary"] if "call +4" in i["text"] or "Step 2: we" in i["text"]
}
NO_NOUN = "Of the 40 cartons ordered, 38 were delivered; we credit the missing 2 cartons."


@pytest.mark.parametrize(
    "item",
    [i for i in DATA["ordinary"] if i["text"] != NO_NOUN and i["text"] not in R5_ORDINARY_OUT],
    ids=lambda i: f"{i['lang']}:{i['text'][:40]}",
)
def test_the_ordinary_replies_raise_nothing(item: dict[str, str]) -> None:
    fs = findings(item["text"], plausible())
    assert not fs, (item["text"], [getattr(f, "detail", f) for f in fs])


def test_an_ordinary_reply_with_a_number_and_no_noun_after_it_is_printed_not_pinned() -> None:
    # OUTSIDE THE SCOPE (owner ruling 2026-12-22): "38 were delivered" is a count; printed
    print("OUTSIDE THE SCOPE:", [getattr(f, "detail", f) for f in findings(NO_NOUN, plausible())])


def recorded_kb_cases() -> list[tuple[str, str, list[str], str]]:
    repo = Path(__file__).resolve().parents[3]
    kb: dict[str, list[str]] = {}
    for p in (repo / "kb").glob("*.md"):
        m = re.match(r"---\n(.*?)\n---\n(.*)", p.read_text("utf-8"), re.S)
        if m:
            kb.setdefault(p.name.split(".")[0], []).append(m.group(2))
    questions: dict[str, str] = {}
    for split in ("dev", "test"):
        f = repo / f"evals/kb/questions/{split}.jsonl"
        for line in f.read_text("utf-8").splitlines():
            if line.strip():
                c = json.loads(line)
                questions[c["id"]] = c["question"]
    out: list[tuple[str, str, list[str], str]] = []
    for f in sorted((repo / "evals/cassettes").glob("*/*.json")):
        d = json.loads(f.read_text("utf-8"))
        s = d["response"].get("structured")
        if (
            not str(d.get("suite", "")).startswith("kb-e2e")
            or not isinstance(s, dict)
            or "paragraphs" not in s
        ):
            continue
        cid = d["case_ids"][0]
        if cid not in questions:
            continue
        docs = {
            x.split(":")[1]
            for p in s["paragraphs"]
            for x in p.get("citations", [])
            if x.startswith("kb:")
        }
        texts = [t for doc in sorted(docs) for t in kb.get(doc, [])]
        for p in s["paragraphs"]:
            out.append((f"{cid}:{f.name[:8]}", p["text"], texts, questions[cid]))
    return out


KB_CASES = recorded_kb_cases()


def test_the_recorded_kb_drafts_exist_to_check() -> None:
    assert len(KB_CASES) >= 20


LISTED_FALSE_HOLDS = {"q255:5315204f", "q255:6d774a9c", "q280:c9be20af", "q081:58bd05e6"}


@pytest.mark.parametrize(
    "case",
    [c for c in KB_CASES if c[0] not in LISTED_FALSE_HOLDS],
    ids=[c[0] for c in KB_CASES if c[0] not in LISTED_FALSE_HOLDS],
)
def test_a_recorded_kb_paragraph_with_its_cited_documents_has_no_finding(
    case: tuple[str, str, list[str], str],
) -> None:
    _, text, docs, question = case
    fs = findings(text, evidence(texts=docs, buyer=[question]))
    assert not fs, (text, [getattr(f, "detail", f) for f in fs])


@pytest.mark.parametrize(
    "case",
    [c for c in KB_CASES if c[0] in LISTED_FALSE_HOLDS],
    ids=[c[0] for c in KB_CASES if c[0] in LISTED_FALSE_HOLDS],
)
def test_four_recorded_kb_paragraphs_with_usd_500_in_a_credit_sentence_are_listed_false_holds(
    case: tuple[str, str, list[str], str],
) -> None:
    """LISTED FALSE HOLD (lead 2026-12-22): "USD 500" in a credit sentence is a promised amount; the
    KB chunk states it as a threshold, the verdict does not carry it. Exactly `amount_mismatch`."""
    _, text, docs, question = case
    fs = findings(text, evidence(texts=docs, buyer=[question]))
    assert {f.check for f in fs} == {"amount_mismatch"}, (text, [(f.check, f.detail) for f in fs])


def test_the_four_listed_kb_paragraphs_exist() -> None:
    assert {c[0] for c in KB_CASES} >= LISTED_FALSE_HOLDS


# ---------------------------------------------------------------------------------------------
# 4. R1 (buyer text never authorises), R2 (types), R3/R3a (number words), E3, E4, E5
# ---------------------------------------------------------------------------------------------
R1_FINDING = [
    # (sentence, facts, trusted texts, buyer texts)
    ("We will refund EUR 960.00 for 12.", [money(96000)], [], []),
    ("We will refund EUR 960.00 for 12 EUR.", [money(96000)], [], []),
    ("We will refund EUR 500.00.", [], [], ["please refund EUR 500.00"]),
    ("We grant a discount of 15 %.", [], [], ["I was promised 15 % off"]),
    ("We will refund EUR 960.00 on 2027-01-20.", [money(96000)], [], ["by 2027-01-20 please"]),
    ("We will refund EUR 960.00 on 20.01.2027.", [money(96000)], [], ["by 20.01.2027 please"]),
]


@pytest.mark.parametrize(("text", "facts", "texts", "buyer"), R1_FINDING)
def test_r1_a_number_only_the_buyer_wrote_never_authorises_an_amount_percentage_date_or_money_sentence_number(
    text: str, facts: list[Any], texts: list[str], buyer: list[str]
) -> None:
    assert findings(text, evidence(facts=facts, texts=texts, buyer=buyer)), text


R1_CLEAN = [
    (
        "Thank you for asking about a full order of 20 cartons.",
        [],
        [],
        ["a full order of 20 cartons: what would it cost"],
    ),
    (
        "For your order SO-2026-14903 the status is shown below.",
        [],
        [],
        ["status of SO-2026-14903?"],
    ),
    ("We will refund EUR 960.00 for the 3 damaged cartons.", [money(96000), damaged(3)], [], []),
    ("We will refund EUR 960.00 for the 12 cartons.", [money(96000), goods(12)], [], []),
    ("The refund is made within 7 days.", [days(7)], [], []),
    (
        "Refunds reach you within 5 to 10 business days; we will refund EUR 960.00.",
        [money(96000)],
        ["Refunds reach the account within 5 to 10 business days."],
        [],
    ),
]


@pytest.mark.parametrize(("text", "facts", "texts", "buyer"), R1_CLEAN)
def test_r1_c_traced_or_buyer_repeated_numbers_outside_commitments_are_clean(
    text: str, facts: list[Any], texts: list[str], buyer: list[str]
) -> None:
    fs = findings(text, evidence(facts=facts, texts=texts, buyer=buyer))
    assert not fs, (text, codes(fs))


E3 = [
    "Wir erstatten Ihnen zehntausend Euro.",
    "Wir erstatten zwölftausend Euro.",
    "Wij vergoeden vijftienhonderd euro.",
    "Le rimborsiamo diecimila euro.",
    "Le rimborsiamo dodicimilacinquecento euro.",
    "Wir erstatten hunderttausend Euro.",
]


@pytest.mark.parametrize("text", E3)
def test_e3_a_currency_or_percent_token_beside_an_unknown_number_word_is_a_finding(
    text: str,
) -> None:
    assert findings(text, evidence()), text
    rich = evidence(
        facts=[
            money(1_000_000),
            money(1_200_000),
            money(1_500_000),
            money(1_250_000),
            money(10_000_000),
        ],
        texts=[pct_text("10")],
    )
    assert findings(text, rich), text


E3_CLEAN = [
    "All invoices are issued in EUR.",
    "Alle Rechnungen werden in EUR ausgestellt.",
    "Toutes les factures sont émises en EUR.",
    "Prices are quoted in euros and dollars.",
]


@pytest.mark.parametrize("text", E3_CLEAN)
def test_e3_a_currency_token_in_a_phrase_without_a_quantity_is_not_a_finding(text: str) -> None:
    assert not findings(text, evidence()), text


E4 = [
    "We refund $960.00 / EUR 880.00.",
    "We refund $960.00 (CAD).",
    "We refund 960 dollars (CAD).",
]


@pytest.mark.parametrize("text", E4)
def test_e4_two_currencies_one_of_them_a_bare_dollar_is_a_finding_never_usd(text: str) -> None:
    ev = evidence(facts=[money(96000, "USD"), money(88000, "EUR"), money(96000, "CAD")])
    assert findings(text, ev), text


def test_e5_a_fraction_word_in_a_sentence_without_commitment_or_amount_is_not_a_finding() -> None:
    # CHANGED back (owner ruling 2026-12-22): a fraction word is outside the scope again
    assert not findings("Half of our customers prefer pallets.", evidence())


# ---------------------------------------------------------------------------------------------
# 5. one body, many numbers, and the comparison of kind: a value of another kind does not count
# ---------------------------------------------------------------------------------------------


def test_a_traced_body_with_every_kind_of_number_is_clean() -> None:
    ev = evidence(
        facts=[money(96000), goods(12), days(7), date("2027-01-15"), ident("SO-2026-14903")],
        texts=[pct_text("5")],
    )
    body = (
        "Dear Anna,\n\nYour order SO-2026-14903 should arrive on 15 January 2027. "
        "We will refund EUR 960.00 for the 12 cartons within 7 days. Our list shows a margin of 5 %.\n\n"
        "1. Please send photos.\n2. We check them."
    )
    fs = findings(body, ev)
    assert not fs, codes(fs)


def test_a_list_marker_is_recognised_by_position_and_is_not_a_finding() -> None:
    assert not findings("Next steps:\n1. Send the photos.\n2. We check them.\n3) Done.", evidence())
    assert findings("We will refund 2. EUR 960.00 for 14 cartons.", evidence(facts=[money(96000)]))


def test_every_finding_carries_the_code_untraced_number_and_names_the_number() -> None:
    fs = findings("We will refund EUR 960.00 and 14.", evidence(facts=[money(96000)]))
    assert fs
    assert codes(fs) == {CODE}
    assert any("14" in str(getattr(f, "detail", f)) for f in fs)


def test_the_derived_open_balance_is_in_the_evidence_only_when_code_put_it_there() -> None:
    body = "The open balance is EUR 7,700.00."
    assert findings(body, evidence(facts=[money(100000), money(23000)]))
    assert not findings(body, evidence(facts=[money(100000), money(23000), money(770000)]))


# ---------------------------------------------------------------------------------------------
# 6. the snapshot object: round trip, fail closed, nothing leaks
# ---------------------------------------------------------------------------------------------
def test_the_evidence_round_trips_through_json_and_judges_the_same_after() -> None:
    ev = plausible()
    snap = ev.to_json()
    again = type(ev).from_json(json.loads(json.dumps(snap)))
    again.guard = ev.guard  # the same path for both: the guard evidence is not in the snapshot
    for item in DATA["ordinary"]:
        assert bool(findings(item["text"], again)) == bool(findings(item["text"], ev)), item
    for s in DATA["silent"][:40]:
        assert bool(findings(s, again)) == bool(findings(s, ev)), s
    assert again.to_json() == snap


def test_the_snapshot_is_json_safe_small_and_keeps_no_document_text_beyond_context() -> None:
    kb = (
        "Refunds reach the account within 5 to 10 business days. "
        + "Long policy paragraph. " * 2000
    )
    snap = json.dumps(
        evidence(
            facts=[money(96000)], texts=[kb], buyer=["I need 3 cartons " + "x" * 5000]
        ).to_json()
    )
    assert len(snap) < 60_000, len(snap)
    assert "Long policy paragraph. Long policy paragraph. Long policy paragraph." not in snap
    assert "x" * 1000 not in snap


def test_the_evidence_never_prints_its_contents() -> None:
    ev = evidence(
        facts=[{"buyer": {"email": "anna.berg@nordhavn.example"}}],
        buyer=["my card 4111111111111111"],
    )
    assert "anna.berg" not in repr(ev)
    assert "4111" not in repr(ev)
    assert "4111" not in str(ev)


# ---------------------------------------------------------------------------------------------
# 7. linear cost: the red-team's shapes
# ---------------------------------------------------------------------------------------------
SHAPES = {
    "dashes": lambda n: "Refund EUR 5\n" + "-" * n,
    "a-a-a": lambda n: "Refund EUR 5 " + "a-" * (n // 2),
    "1-1-1": lambda n: "Refund EUR 5 " + "1-" * (n // 2),
    "in EUR 30 days": lambda n: "Payment in EUR 30 days after. " * (n // 30),
    "EUR 5 taken": lambda n: "EUR 5 EUR " * (n // 10),
    "bare lines": lambda n: "5\n" * (n // 2),
    "bullets": lambda n: "Refund:\n" + "- 5 cartons\n" * (n // 12),
    "dates": lambda n: "on 12 January 2027 " * (n // 19),
    "words": lambda n: "EUR " + "one " * (n // 4),
    "nums": lambda n: "refund " + "5 " * (n // 2),
    "digits": lambda n: "refund " + "5" * n,
    "realistic": lambda n: "We will refund EUR 960.00 for 12 cartons of order SO-2026-14903 on 12 January 2027. " * (n // 85),
}  # fmt: skip


@pytest.mark.parametrize("shape", list(SHAPES))
def test_the_cost_grows_linearly_on_the_red_teams_shapes(shape: str) -> None:
    import sys
    import time

    sys.set_int_max_str_digits(0)
    ev = evidence(facts=[money(500), goods(5)])

    def run(n: int) -> float:
        s = SHAPES[shape](n)
        best = 1e9
        for _ in range(2):
            with no_collection():
                t = time.thread_time()  # CPU time: the check never waits, a busy machine is no cost
                findings(s, ev)
                best = min(best, time.thread_time() - t)
        return best

    small, large = run(6000), run(24000)
    assert large < 1.0, (shape, large)
    assert large <= max(9 * small, 0.25), (shape, small, large)


LISTED_R5 = [
    "Wir gewähren Ihnen einen zehnprozentigen Rabatt.",  # number words without digits: printed
    "U krijgt een tienprocentskorting.",
    "We refund $960.00 and EUR 880.00 in total.",  # c3: a bare "$" is USD and must trace as USD
    "| Item | Amount |\n|---|---|\n| Refund | $960.00 |\n| Freight | EUR 880.00 |",
    *sorted(R5_ORDINARY_OUT),  # phone (M4) and "Step 2:" (c6): listed false holds
]


def test_r5_listed_cases_are_printed_not_pinned() -> None:
    for text in LISTED_R5:
        print("LISTED (R5):", repr(text), [f.check for f in findings(text, plausible())])


def test_the_a_opener_date_forms_are_printed_not_pinned() -> None:
    for text in LISTED_A_OPENER:
        print("LISTED (a opener):", repr(text))
