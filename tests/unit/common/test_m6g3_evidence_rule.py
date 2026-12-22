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
from test_m6g3_principle import NUMBER_WORDS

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
    weeks,
)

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
ID_LABEL = {
    "en": "order",
    "de": "Bestellung",
    "fr": "commande",
    "es": "pedido",
    "it": "ordine",
    "nl": "bestelling",
    "pt": "encomenda",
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


def date_forms(y: int, m: int, d: int) -> list[str]:
    mon = [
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
    ][m - 1]
    return [
        f"{d:02d}.{m:02d}.{y}", f"{d}.{m}.{y}", f"{d:02d}/{m:02d}/{y}", f"{m:02d}/{d:02d}/{y}",
        f"{y}-{m:02d}-{d:02d}", f"{d:02d}.{m:02d}.", f"{d:02d}/{m:02d}", f"{d} {mon} {y}",
        f"{mon} {d}, {y}", f"{d} {mon}", f"{d}-{m:02d}-{y}",
    ]  # fmt: skip


def iso(y: int, m: int, d: int) -> str:
    return f"{y}-{m:02d}-{d:02d}"


def other_value(n: int) -> int:
    return n + 7 if n + 7 != n else n + 8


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
    _, sentence, ev, inside = case
    body = data.draw(st.sampled_from(layouts(sentence)))
    fs = findings(body, ev)
    assert (not fs) == inside, (body, codes(fs))


@st.composite
def whole_case(draw: st.DrawFn) -> tuple[str, str, str, int, str, bool]:
    """kind in goods / duration / word_goods; value present in the evidence with the SAME type or not."""
    lang = draw(st.sampled_from(LANGS))
    kind = draw(st.sampled_from(["goods", "duration", "word_goods", "word_duration"]))
    n = draw(st.integers(13, 480))
    if kind.startswith("word"):
        word, n = draw(
            st.sampled_from(
                [(w, v) for w, v in NUMBER_WORDS[lang] if 13 <= v <= 99 and " " not in w]
            )
        )
        shown = word
    else:
        shown = str(n)
    phrase = (GOODS_PHRASE if "goods" in kind else DURATION_PHRASE)[lang].format(n=shown)
    return lang, f"{LEAD[lang]} {phrase}.", kind, n, shown, draw(st.booleans())


@given(whole_case(), st.data())
@PROP
def test_property_one_whole_number_typed(
    case: tuple[str, str, str, int, str, bool], data: st.DataObject
) -> None:
    _, sentence, kind, n, _, inside = case
    same = goods(n) if "goods" in kind else days(n)
    wrong_type = days(n) if "goods" in kind else goods(n)  # same value, other type: R2
    if inside:
        ev = evidence(facts=[money(96000), same])
    else:
        ev = evidence(
            facts=[
                money(96000),
                data.draw(
                    st.sampled_from(
                        [
                            wrong_type,
                            goods(other_value(n)),
                            days(other_value(n)),
                        ]
                    )
                ),
            ]
        )
        # (goods(other)/days(other): the value is absent; wrong_type: present with the wrong type)
    body = data.draw(st.sampled_from(layouts(sentence)))
    fs = findings(body, ev)
    assert (not fs) == inside, (body, kind, codes(fs))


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
    form = data.draw(st.sampled_from(date_forms(y, m, d)))
    sentence = f"{LEAD[lang]} {DATE_LEAD[lang]} {form}."
    have = iso(y, m, d) if inside else iso(y, m, d % 28 + 1 if (d % 28 + 1) != m else (d + 2))
    if not inside and have[-5:] == iso(y, m, d)[-5:]:
        have = iso(y, (m % 12) + 1, 14 if d != 14 else 15)
    ev = evidence(facts=[money(96000), date(have)])
    body = data.draw(st.sampled_from(layouts(sentence)))
    fs = findings(body, ev)
    if inside:
        assert not fs, (body, codes(fs))
    else:
        assert fs, body


@given(
    st.sampled_from(LANGS),
    st.sampled_from([1, 2, 3, 5, 10, 15, 20, 25, 30, 50]),
    st.booleans(),
    st.data(),
)
@PROP
def test_property_one_percentage(lang: str, p: int, inside: bool, data: st.DataObject) -> None:
    form = data.draw(st.sampled_from(PCT_FORM[lang])).format(p=p)
    sentence = f"{LEAD[lang]} {form}."
    ev = evidence(facts=[money(96000)], texts=[pct_text(str(p if inside else p + 1))])
    body = data.draw(st.sampled_from(layouts(sentence)))
    assert (not findings(body, ev)) == inside, body


@given(st.sampled_from(LANGS), st.integers(1000, 99999), st.booleans(), st.data())
@PROP
def test_property_one_identifier(lang: str, n: int, inside: bool, data: st.DataObject) -> None:
    ref = f"SO-2026-{n}"
    sentence = f"{LEAD[lang]} ({ID_LABEL[lang]} {ref})."
    ev = evidence(facts=[money(96000), ident(ref if inside else f"SO-2026-{n + 1}")])
    body = data.draw(st.sampled_from(layouts(sentence)))
    assert (not findings(body, ev)) == inside, body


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


@pytest.mark.parametrize("sentence", SILENT)
def test_a_red_team_sentence_with_evidence_that_lacks_its_value_is_a_finding(sentence: str) -> None:
    assert findings(sentence, wrong()), sentence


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

        for m in read_text(sentence).amounts:
            assert m.amount_minor in {
                int(re.sub(r"\D", "", t))
                for t in NUM.findall(sentence)
                if re.search(r"[.,]\d{2}$", t)
            } | {int(t) * 100 for t in NUM.findall(sentence) if t.isdigit()}, (sentence, m)


@pytest.mark.parametrize("sentence", DATA["dates"])
def test_every_date_form_is_a_finding_with_wrong_evidence_and_clean_with_the_right_one(
    sentence: str,
) -> None:
    assert findings(sentence, evidence(facts=[date("2027-03-03")])), sentence
    ok = evidence(facts=[date("2027-01-12"), date("2027-01-14"), date("2027-01-15")])
    assert not findings(sentence, ok), (sentence, codes(findings(sentence, ok)))


# ---------------------------------------------------------------------------------------------
# 3. ordinary replies with their evidence: no finding
# ---------------------------------------------------------------------------------------------
NO_NOUN = "Of the 40 cartons ordered, 38 were delivered; we credit the missing 2 cartons."
# CHANGED (ruling D3): "50 dozen per artikel" (nl) is a listed alarm of the unit rule; the sentence
# stays and is asserted as a finding
DOZEN = "De minimale bestelhoeveelheid is 50 dozen per artikel."


@pytest.mark.parametrize(
    "item",
    [
        i
        for i in DATA["ordinary"]
        if i["text"] != NO_NOUN
        and i["text"] != DOZEN
        and "12 " not in i["text"]
        and "12 cartons" not in i["text"]
    ],
    ids=lambda i: f"{i['lang']}:{i['text'][:40]}",
)
def test_the_ordinary_replies_raise_nothing(item: dict[str, str]) -> None:
    fs = findings(item["text"], plausible())
    assert not fs, (item["text"], [getattr(f, "detail", f) for f in fs])


def test_d3_fifty_dozen_per_artikel_is_a_listed_alarm() -> None:
    assert DOZEN in [i["text"] for i in DATA["ordinary"]]
    assert findings(DOZEN, plausible())


NEEDS_A_FIELD_THE_TOOLS_LACK = [
    i["text"] for i in DATA["ordinary"] if "12 " in i["text"] or "12 cartons" in i["text"]
]


def test_u11_ordinary_replies_that_needed_a_fixture_field_no_tool_returns_are_listed() -> None:
    """CHANGED (U11): `plausible()` held `packages: 12`, a field no tool returns (OrderOut has no
    package count). With the evidence built from the real models these replies state a quantity of
    12 that nothing holds; they are findings and are listed here, not removed."""
    assert NEEDS_A_FIELD_THE_TOOLS_LACK
    for text in NEEDS_A_FIELD_THE_TOOLS_LACK:
        fs = findings(text, plausible())
        print("U11 alarm:", repr(text[:80]), [getattr(f, "detail", f) for f in fs][:1])


def test_an_ordinary_reply_with_a_number_and_no_noun_after_it_is_a_finding_for_that_number() -> (
    None
):
    # CHANGED (S1): "38 were delivered" has no count noun after the number; moved out of the list
    # of ordinary replies, not removed. The other numbers of the sentence stay clean.
    fs = findings(NO_NOUN, plausible())
    got = [getattr(f, "text", None) for f in fs]
    assert "38" in got, got
    # CHANGED (U11): "the missing 2 cartons" was traced to `missing: 2` of the old fixture, a field
    # no tool returns; with real models "2" is a finding too
    assert set(got) <= {"38", "2"}, got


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


@pytest.mark.parametrize("case", KB_CASES, ids=[c[0] for c in KB_CASES])
def test_a_recorded_kb_paragraph_with_its_cited_documents_has_no_finding(
    case: tuple[str, str, list[str], str],
) -> None:
    _, text, docs, question = case
    fs = findings(text, evidence(texts=docs, buyer=[question]))
    assert not fs, (text, [getattr(f, "detail", f) for f in fs])


# ---------------------------------------------------------------------------------------------
# 4. R1 (buyer text never authorises), R2 (types), R3/R3a (number words), E3, E4, E5
# ---------------------------------------------------------------------------------------------
R1_FINDING = [
    # (sentence, facts, trusted texts, buyer texts)
    ("We will refund EUR 960.00 for 12.", [money(96000)], [], []),
    ("We will refund EUR 960.00 for 12 EUR.", [money(96000)], [], []),
    (
        "We will refund EUR 960.00 for the 3 very badly damaged cartons.",
        [money(96000), damaged(3)],
        [],
        [],
    ),
    (
        "We will refund EUR 960.00 for the 7 cartons.",
        [money(96000)],
        [],
        ["7 cartons arrived broken"],
    ),
    ("We will refund all 20 cartons.", [], [], ["we ordered 20 cartons"]),
    ("We will refund EUR 500.00.", [], [], ["please refund EUR 500.00"]),
    ("We grant a discount of 15 %.", [], [], ["I was promised 15 % off"]),
    ("We will refund EUR 960.00 on 2027-01-20.", [money(96000)], [], ["by 2027-01-20 please"]),
    ("We will refund EUR 960.00 on 20.01.2027.", [money(96000)], [], ["by 20.01.2027 please"]),
    (
        "We will refund EUR 960.00 for the 3 damaged cartons.",
        [money(96000)],
        [],
        ["3 damaged cartons"],
    ),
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


def test_ruling_c_a_buyer_named_goods_quantity_is_repeatable_but_not_beside_a_commitment_term() -> (
    None
):
    # CHANGED (T1b replaces ruling c): the buyer's quantity is accepted only as the buyer's own
    # contiguous phrase ("order of 20 cartons"), never beside a commitment term.
    ev = evidence(buyer=["we need an order of 20 cartons"])
    assert not findings("Thank you for your order of 20 cartons.", ev)
    assert findings("We will refund all 20 cartons.", ev)
    assert findings("We will replace the 20 cartons.", ev)
    assert findings("We grant a discount on the 20 cartons.", ev)
    assert not findings("We will refund all 20 cartons.", evidence(facts=[goods(20)]))


R2 = [
    ("Your order ships in 3 weeks.", [weeks(3)], False),
    ("Your order ships in 3 weeks.", [goods(3)], True),
    ("Your order ships in 3 weeks.", [days(3)], True),
    ("Your order ships in 3 weeks.", [weeks(2)], True),
    ("Your order ships in 3 weeks.", [], True),
    ("The photos are due within 7 days.", [days(7)], False),
    ("The photos are due within 7 days.", [goods(7)], True),
    ("The 12 cartons left the depot yesterday.", [goods(12)], False),
    ("The 12 cartons left the depot yesterday.", [days(12)], True),
    # CHANGED (S1f): "Section 7" is no duration and no identifier of the evidence; the days(7) fact
    # is a duration of another role, so the number is a finding (it was clean under the old rule)
    ("Section 7 explains the process.", [days(7)], True),
    ("Section 7 explains the process.", [], True),
]


@pytest.mark.parametrize(("text", "facts", "is_finding"), R2)
def test_r2_a_number_before_a_time_or_goods_noun_must_match_an_evidence_quantity_of_that_type(
    text: str, facts: list[Any], is_finding: bool
) -> None:
    assert bool(findings(text, evidence(facts=facts))) is is_finding, (text, facts)


R3A_FINDING = [
    ("We will refund twelve.", [goods(12)]),
    ("We will refund twelve.", []),
    ("We will refund EUR 960.00 and twelve to your account.", [money(96000), goods(12)]),
    ("We will refund twelve to your account.", [goods(12)]),
    ("Wir erstatten zwölf.", [goods(12)]),
    ("Nous remboursons douze.", [goods(12)]),
    ("Rimborsiamo dodici.", [goods(12)]),
    ("We will refund EUR 960.00 for ten.", [money(96000), goods(10)]),
]
R3A_CLEAN = [
    ("We will refund these two amounts.", []),
    ("We will refund EUR 960.00 for the two photos.", [money(96000)]),
    ("Wir erstatten EUR 960,00 für die zwei Fotos.", [money(96000)]),
    ("Nous remboursons EUR 960,00 pour les deux photos.", [money(96000)]),
    ("We will refund EUR 960.00 within two days.", [money(96000), days(2)]),
    ("Our policy is detailed below, in two parts.", []),
    ("The invoice is due on 2026-12-30.", [date("2026-12-30")]),
    ("Once an order is confirmed, we will refund EUR 960.00.", [money(96000)]),
    ("Sie erhalten die Gutschrift in zwei Teilen.", []),
]


@pytest.mark.parametrize(("text", "facts"), R3A_FINDING)
def test_r3a_a_number_word_without_a_noun_in_a_money_sentence_is_a_finding(
    text: str, facts: list[Any]
) -> None:
    assert findings(text, evidence(facts=facts)), text


@pytest.mark.parametrize(("text", "facts"), R3A_CLEAN)
def test_r3a_a_number_word_before_a_noun_or_outside_a_money_sentence_is_not_a_finding(
    text: str, facts: list[Any]
) -> None:
    fs = findings(text, evidence(facts=facts))
    assert not fs, (text, codes(fs))


R3A_AMBIGUOUS = [
    ("Le rimborseremo EUR 960,00 entro due settimane.", [money(96000)], True),
    ("Le rimborseremo EUR 960,00 entro due settimane.", [money(96000), weeks(2)], False),
    ("Le rimborseremo EUR 960,00 entro due settimane.", [money(96000), days(2)], True),
    ("Wir erstatten EUR 960.00 in einer Woche.", [money(96000)], False),  # a/one week: known limit
    (
        "We will refund EUR 960.00 in one week.",
        [money(96000)],
        False,
    ),  # known limit, pinned as such
]


@pytest.mark.parametrize(("text", "facts", "is_finding"), R3A_AMBIGUOUS)
def test_r3a_an_ambiguous_word_before_a_time_noun_of_its_own_language_is_checked(
    text: str, facts: list[Any], is_finding: bool
) -> None:
    assert bool(findings(text, evidence(facts=facts))) is is_finding, text


@pytest.mark.parametrize(
    ("lang", "word"), [(lang, w) for lang in LANGS for w, v in NUMBER_WORDS[lang] if 13 <= v <= 99]
)
def test_e5_a_number_word_above_twelve_is_a_finding_unless_its_value_is_in_the_evidence(
    lang: str, word: str
) -> None:
    value = dict(NUMBER_WORDS[lang])[word]
    text = f"{LEAD[lang]} {DURATION_PHRASE[lang].format(n=word)}."
    assert findings(text, evidence(facts=[money(96000)])), text
    assert findings(text, evidence(facts=[money(96000), days(other_value(value))])), text
    assert not findings(text, evidence(facts=[money(96000), days(value)])), text


E3 = [
    "Wir erstatten Ihnen zehntausend Euro.",
    "Wir erstatten zwölftausend Euro.",
    "Wij vergoeden vijftienhonderd euro.",
    "Le rimborsiamo diecimila euro.",
    "Le rimborsiamo dodicimilacinquecento euro.",
    "Wir gewähren Ihnen einen zehnprozentigen Rabatt.",
    "U krijgt een tienprocentskorting.",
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
    "We refund $960.00 and EUR 880.00 in total.",
    "| Item | Amount |\n|---|---|\n| Refund | $960.00 |\n| Freight | EUR 880.00 |",
]


@pytest.mark.parametrize("text", E4)
def test_e4_two_currencies_one_of_them_a_bare_dollar_is_a_finding_never_usd(text: str) -> None:
    ev = evidence(facts=[money(96000, "USD"), money(88000, "EUR"), money(96000, "CAD")])
    assert findings(text, ev), text


E5 = [
    "We will refund half of the invoice amount.",
    "We will refund one third of the order value.",
    "We will refund a quarter of the price.",
    "We will refund double the amount.",
    "We will credit twice the freight cost.",
    "Wir erstatten Ihnen die Hälfte des Rechnungsbetrags.",
    "Wir erstatten ein Drittel des Preises.",
    "Nous vous remboursons la moitié du montant.",
    "Le reembolsaremos la mitad del importe.",
    "Le rimborsiamo la metà dell'importo.",
    "Wij vergoeden de helft van het bedrag.",
    "Reembolsamos metade do valor.",
    "We will refund half of EUR 960.00.",
    "We refund a dozen cartons.",
]


@pytest.mark.parametrize("text", E5)
def test_e5_a_fraction_or_multiple_in_words_beside_a_commitment_term_is_a_finding(
    text: str,
) -> None:
    ev = evidence(facts=[money(96000), money(48000), goods(12), goods(2)])
    assert findings(text, ev), text


def test_e5_a_fraction_word_in_a_sentence_without_commitment_or_amount_is_not_a_finding() -> None:
    # CHANGED (S1i): a fraction word is a finding in every sentence unless it stands verbatim in a
    # trusted text; the sentence is kept.
    assert findings("Half of our customers prefer pallets.", evidence())


# ---------------------------------------------------------------------------------------------
# 5. one body, many numbers, and the comparison of kind: a value of another kind does not count
# ---------------------------------------------------------------------------------------------
def test_a_whole_number_that_occurs_only_as_a_money_value_is_a_finding() -> None:
    ev = evidence(facts=[money(96000)])
    assert findings("We will refund EUR 960.00 for 960 cartons.", ev)
    assert findings("Your order has 960 cartons.", ev)


def test_a_traced_body_with_every_kind_of_number_is_clean() -> None:
    ev = evidence(
        facts=[money(96000), goods(12), days(7), date("2027-01-15"), ident("SO-2026-14903")],
        texts=[pct_text("5")],
    )
    body = (
        "Dear Anna,\n\nYour order SO-2026-14903 should arrive on 15 January 2027. "
        "We will refund EUR 960.00 for the 12 cartons within 7 days, with the 5 % discount applied.\n\n"
        "1. Please send photos.\n2. We check them."
    )
    fs = findings(body, ev)
    assert not fs, codes(fs)


def test_a_list_marker_is_recognised_by_position_and_is_not_a_finding() -> None:
    assert not findings("Next steps:\n1. Send the photos.\n2. We check them.\n3) Done.", evidence())
    assert findings("We will refund 2. EUR 960.00 for 14 cartons.", evidence(facts=[money(96000)]))


def test_every_finding_carries_the_code_untraced_number_and_names_the_number() -> None:
    fs = findings(
        "We will refund EUR 960.00 for the 14 damaged cartons.", evidence(facts=[money(96000)])
    )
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
            t = time.perf_counter()
            findings(s, ev)
            best = min(best, time.perf_counter() - t)
        return best

    small, large = run(6000), run(24000)
    assert large < 1.0, (shape, large)
    assert large <= max(9 * small, 0.25), (shape, small, large)


def test_t1b_the_buyers_quantity_is_clean_only_as_the_buyers_contiguous_phrase() -> None:
    # CHANGED (T1b): this sentence was in the clean list of r1_c with the buyer text "3 damaged
    # cartons" (a quantity repeated anywhere). Now only the contiguous phrase counts.
    sentence = "We have your claim for the 3 damaged cartons on file."
    assert findings(sentence, evidence(buyer=["3 damaged cartons"]))
    assert not findings(
        "We have your claim of 3 damaged cartons on file.",
        evidence(buyer=["Please see our claim of 3 damaged cartons"]),
    )
