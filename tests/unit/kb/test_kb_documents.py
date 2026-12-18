# ruff: noqa: RUF001, PT018, E501
"""KB documents (M4.1): front matter, outline facts, glossary, internal figures.

Everything here needs kb/ and fails with "kb/ has no documents" until it exists.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

import pytest

from fakes.kb_docs import (
    FRONT_MATTER_KEYS,
    KB_DIR,
    STATUSES,
    KbDoc,
    KbFormatError,
    internal_figures,
    kb_files,
    parse_doc,
    parse_md_table,
    published,
    scan_numbers,
    section_body,
    superseded,
)

OUTLINE: dict[str, str] = {
    "claims-returns-policy": "Claims & Returns Policy",
    "refund-policy": "Refunds & Credit Notes",
    "payment-terms": "Payment Terms & Methods",
    "incoterms-guide": "Incoterms & Duties Guide",
    "shipping-guide": "Shipping, Lead Times & Tracking",
    "documents-guide": "Export Documents",
    "order-changes": "Order Changes & Cancellations",
    "samples-policy": "Samples",
    "product-compliance": "Product Compliance & Certifications",
    "care-instructions": "Product Care & Use",
    "customs-faq": "Customs FAQ",
    "escalation-contacts": "How to Reach a Human",
    "faq-general": "General FAQ",
}
FIXED_VERSIONS = {"claims-returns-policy": "v5", "incoterms-guide": "v3"}
V5_FROM = dt.date(2026, 10, 1)


def _published(docs: list[KbDoc]) -> dict[str, KbDoc]:
    return {d.doc_id: d for d in published(docs)}


# ============================================================ A. front matter


def test_a_every_kb_file_parses_with_front_matter() -> None:
    files = kb_files()
    assert files, "kb/ has no documents"
    errors: list[str] = []
    for p in files:
        try:
            parse_doc(p)
        except KbFormatError as exc:
            errors.append(str(exc))
    assert not errors, errors


def test_a_exact_key_set(kb_docs: list[KbDoc]) -> None:
    for d in kb_docs:
        assert set(d.meta) == FRONT_MATTER_KEYS, (d.path.name, set(d.meta) ^ FRONT_MATTER_KEYS)


def test_a_field_types(kb_docs: list[KbDoc]) -> None:
    for d in kb_docs:
        m, n = d.meta, d.path.name
        assert isinstance(m["doc_id"], str) and m["doc_id"], n
        assert isinstance(m["title"], str) and m["title"], n
        assert isinstance(m["version"], str) and re.fullmatch(r"v\d+", m["version"]), n
        assert m["status"] in STATUSES, (n, m["status"])
        assert isinstance(m["effective_from"], dt.date), (n, "effective_from must be a date")
        assert not isinstance(m["effective_from"], dt.datetime), n
        assert m["effective_to"] is None or (
            isinstance(m["effective_to"], dt.date)
            and not isinstance(m["effective_to"], dt.datetime)
        ), (n, "effective_to must be a date or null")
        assert m["lang"] == "en", n
        tags: Any = m["tags"]
        assert isinstance(tags, list) and tags, n
        assert all(isinstance(t, str) and t for t in tags), n


def test_a_effective_from_before_effective_to(kb_docs: list[KbDoc]) -> None:
    for d in kb_docs:
        to = d.meta["effective_to"]
        if to is not None:
            assert d.meta["effective_from"] < to, d.path.name


def test_a_file_name_matches_doc_id(kb_docs: list[KbDoc]) -> None:
    for d in kb_docs:
        expected = f"{d.doc_id}.{d.version}.md" if d.status == "superseded" else f"{d.doc_id}.md"
        assert d.path.name == expected, (d.path.name, expected)
        assert d.path.parent == KB_DIR


def test_a_published_doc_ids_are_the_thirteen_of_the_outline(kb_docs: list[KbDoc]) -> None:
    ids = [d.doc_id for d in published(kb_docs)]
    assert sorted(ids) == sorted(OUTLINE), set(ids) ^ set(OUTLINE)


def test_a_exactly_one_published_version_per_doc_id(kb_docs: list[KbDoc]) -> None:
    counts = Counter(d.doc_id for d in published(kb_docs))
    assert {k: v for k, v in counts.items() if v != 1} == {}


def test_a_titles_and_fixed_versions_match_the_outline(kb_docs: list[KbDoc]) -> None:
    pub = _published(kb_docs)
    for doc_id, title in OUTLINE.items():
        assert doc_id in pub, f"missing published document {doc_id}"
        assert pub[doc_id].meta["title"] == title
    for doc_id, version in FIXED_VERSIONS.items():
        assert pub[doc_id].version == version


def test_a_published_documents_are_in_force_and_open_ended(kb_docs: list[KbDoc]) -> None:
    for d in published(kb_docs):
        assert d.meta["effective_to"] is None, d.path.name
    assert _published(kb_docs)["claims-returns-policy"].meta["effective_from"] == V5_FROM


def test_a_only_non_published_document_is_superseded_claims_v4(kb_docs: list[KbDoc]) -> None:
    others = [d for d in kb_docs if d.status != "published"]
    assert [(d.doc_id, d.version, d.status) for d in others] == [
        ("claims-returns-policy", "v4", "superseded")
    ]
    v4 = others[0]
    assert v4.meta["effective_to"] == V5_FROM
    assert v4.meta["title"] == OUTLINE["claims-returns-policy"]
    assert v4.path.name == "claims-returns-policy.v4.md"


def test_a_documents_have_a_body(kb_docs: list[KbDoc]) -> None:
    for d in kb_docs:
        assert len(d.body.split()) >= 40, (d.path.name, "body too short to be a document")


# ============================================================ B. outline facts


def near(a: str, b: str, n: int = 100) -> str:
    """a and b within n characters of each other, either order (single-line text)."""
    return rf"(?:{a}).{{0,{n}}}(?:{b})|(?:{b}).{{0,{n}}}(?:{a})"


DASH = r"\s?(?:-|–|—|to)\s?"
DAYS_7 = r"\b(?:7|seven)[- ](?:calendar[- ])?days?\b"
DAYS_14 = r"\b(?:14|fourteen)[- ](?:calendar[- ])?days?\b"
DAYS_30 = r"\b(?:30|thirty)[- ](?:calendar[- ])?days?\b"
USD_500 = r"(?:USD|US\$|\$)\s?500\b|\b500\s?USD\b"
PCT = r"\s?(?:%|per ?cent\b|percent\b)"
PHONE_CALL = r"(?:phone|telephone)\s+call|\bcall\b|\bphone\b|\btelephone\b"
EMAIL = r"e-?mail"


@dataclass(frozen=True)
class Fact:
    label: str
    patterns: tuple[str, ...]  # all must match (case-insensitive unless the pattern says (?-i:))
    same_sentence: bool = False  # all patterns must match inside one sentence


def F(label: str, *patterns: str, same_sentence: bool = False) -> Fact:
    return Fact(label, tuple(patterns), same_sentence)


FACTS: dict[str, list[Fact]] = {
    "claims-returns-policy": [
        F("damage claims within 7 days", near(r"damage\w*", DAYS_7, 150)),
        F("registered contact", r"registered contact"),
        F(
            "another address is checked by our staff",
            near(r"another address", r"checked by our staff", 150),
        ),
        F("photos of cartons", r"photos?\b", r"\bcartons?\b"),
        F("photos of items", near(r"photos?", r"\bitems?\b|\bgoods\b|\bproducts?\b", 200)),
        F("photos of shipping marks", near(r"photos?", r"shipping marks?", 200)),
        F("shortage within 14 days", near(r"shortages?", DAYS_14, 150)),
        F("wrong item within 14 days", near(r"wrong[- ]items?", DAYS_14, 150)),
        F("quality within 30 days", near(r"quality", DAYS_30, 150)),
        F("quality claims need defect samples", near(r"defect\w*", r"samples?", 60)),
        F("credit note default below USD 500", near(r"credit[- ]notes?", USD_500, 200)),
        F(
            "unsold stock returns not accepted",
            near(
                r"unsold",
                r"not (?:be )?accept|cannot be returned|no returns|not (?:be )?returned"
                r"|not eligible|do not accept|don't accept|excluded|refuse|decline",
                200,
            ),
        ),
    ],
    "refund-policy": [
        F(
            "refund to original payment method",
            r"original (?:payment )?(?:method|account)|original form of payment",
        ),
        F(
            "bank fees borne by party at fault",
            near(r"bank (?:fees?|charges?)", r"at fault|responsible|caused", 150),
        ),
        F("overpayment refunded", near(r"overpa\w+", r"refund", 200)),
        F("overpayment held as credit", near(r"overpa\w+", r"credit", 250)),
        F(
            "overpayment at buyer's choice",
            r"buyer'?s (?:choice|option|preference|decision)|(?:your|the buyer's) (?:choice|option)|at the buyer|buyer (?:may |can )?(?:choose|chooses|decide|prefer)|you (?:may |can )?(?:choose|decide|prefer)|(?:choice|option) (?:of|is) the buyer",
        ),
        F(
            "processing 5-10 business days",
            near(rf"\b5{DASH}10\b", r"(?:business|working) days?", 25),
        ),
        F("processing counted from approval", near(rf"\b5{DASH}10\b", r"approv", 80)),
    ],
    "payment-terms": [
        F("30% deposit", near(rf"\b30{PCT}", r"deposit", 100)),
        F(
            "70% before shipment",
            near(
                rf"\b70{PCT}",
                r"before (?:the )?(?:shipment|shipping|goods ship)|prior to (?:shipment|shipping)|balance",
                150,
            ),
        ),
        F("T/T", r"\bT/T\b|telegraphic transfer|wire transfer"),
        F("L/C at sight", near(r"\bL/C\b|letters? of credit", r"at sight", 80)),
        F("L/C for approved buyers", near(r"\bL/C\b|letters? of credit", r"approved", 200)),
        F(
            "never changes bank details by email",
            r"bank (?:details|account|information|data)",
            EMAIL,
            r"\bnever\b",
        ),
        F(
            "bank detail change near email",
            near(r"bank (?:details|account|information)", EMAIL, 200),
        ),
        F(
            "smaller orders are paid in full before shipment",
            near(r"smaller orders", r"in full", 200),
            near(r"smaller orders", r"before (?:the )?(?:shipment|shipping)", 250),
        ),
        F("the PI shows the terms of each order", near(r"\bPI\b", r"terms", 80)),
        F(
            "verification by phone call to a known number",
            rf"(?:{PHONE_CALL}).{{0,100}}(?:known|registered|on file|verified|already)",
        ),
    ],
    "incoterms-guide": [
        F("EXW", r"\bEXW\b"),
        F("FOB Ningbo", near(r"\bFOB\b", r"Ningbo", 40)),
        F("CIF", r"\bCIF\b"),
        F("DAP", r"\bDAP\b"),
        F("DDP", r"\bDDP\b"),
        F("Incoterms 2020", r"Incoterms\S{0,3}\s?2020"),
        F("freight", r"\bfreight\b"),
        F("insurance", r"\binsurance\b"),
        F("export clearance", r"export (?:customs )?clearance|export formalities"),
        F("import clearance", r"import (?:customs )?clearance|import formalities"),
        F("duties and VAT", r"\bduties\b|\bduty\b", r"\bVAT\b"),
        F("risk transfer", r"\brisk\b", r"transfer|passes|pass"),
        F(
            "under DAP the buyer pays import duties and VAT",
            r"\bDAP\b",
            r"\bbuyer\b",
            r"\bimport\b",
            r"\bduties\b|\bduty\b",
            r"\bVAT\b",
            r"\b(?:pays?|bears?|responsible|covers?|liable|borne)\b",
            same_sentence=True,
        ),
    ],
    "shipping-guide": [
        F("production lead times", near(r"production", r"lead[- ]times?", 80)),
        F("by category", r"categor"),
        F("sea transit times", near(r"sea|ocean", r"transit", 80)),
        F("by region", r"\bregions?\b|\bdestinations?\b"),
        F("bill of lading", r"\bB/L\b|bills? of lading"),
        F("container number", r"container numbers?"),
        F("delay estimate is in the tracking updates", near(r"delay\w*", r"tracking updates", 250)),
        F("buyer can ask at any time", near(r"\bask\b", r"at any time", 100)),
    ],
    "documents-guide": [
        F(
            "COO normally available after vessel departure",
            near(r"normally available within", r"after vessel departure", 80),
        ),
        F("PI", r"\bPI\b|pro[- ]?forma invoice"),
        F("CI", r"\bCI\b|commercial invoice"),
        F("PL", r"\bPL\b|packing list"),
        F("B/L", r"\bB/L\b|bills? of lading"),
        F("telex release", r"telex release"),
        F("COO", r"\bCOO\b|certificates? of origin"),
        F(
            "COO 3-5 business days",
            near(
                r"\bCOO\b|certificates? of origin", rf"\b3{DASH}5\s+(?:business|working) days?", 250
            ),
        ),
        F(
            "COO after vessel departure",
            near(
                r"\bCOO\b|certificates? of origin",
                r"(?:vessel|ship)\W+(?:\w+\W+){0,3}depart|depart\w*",
                250,
            ),
        ),
        F(
            "test reports on request",
            near(
                r"test reports?",
                r"on request|upon request|if requested|when requested|on demand",
                120,
            ),
        ),
    ],
    "order-changes": [
        F(
            "free changes before production",
            near(
                r"\bfree\b|no (?:fee|charge|cost)|without (?:a |any )?(?:fee|charge|cost)|at no cost",
                r"before (?:the )?(?:start of )?production|prior to production|production (?:has )?(?:not )?(?:yet )?(?:start|begin)",
                150,
            ),
        ),
        F("changes during production need feasibility", r"feasib"),
        F(
            "changes during production carry a fee",
            near(r"during production|in production", r"\bfee\b|\bcharge\b|\bcosts?\b", 200),
        ),
        F(
            "cancellation fee 15% of affected lines",
            near(rf"\b15{PCT}", r"affected (?:order )?lines?", 150),
        ),
        F("fee applies in production", near(rf"\b15{PCT}", r"production", 250)),
        F("fee also applies to an order on hold", near(rf"\b15{PCT}", r"on hold", 250)),
        F(
            "address change checked and handled by our team",
            near(r"address", r"handled by our (?:team|staff)", 150),
        ),
        F(
            "no cancellation after shipment",
            r"(?:not|no|never|cannot|can't|unable).{0,80}cancel\w*.{0,80}(?:after|once).{0,30}ship"
            r"|cancel\w*.{0,60}(?:not|never|cannot|no longer)\b.{0,60}(?:after|once).{0,30}ship"
            r"|(?:after|once).{0,30}shipp?\w*.{0,60}(?:not|no|never|cannot).{0,40}cancel",
        ),
    ],
    "samples-policy": [
        F(
            "up to 3 SKUs",
            near(r"up to (?:3|three)", r"\bSKUs?\b|\bitems\b|\bproducts?\b|\bmodels\b", 40),
        ),
        F("qualified buyers", r"qualif"),
        F(
            "courier cost paid by the buyer",
            near(r"courier", r"\bbuyer\b|\bcustomer\b|\byou\b", 150),
        ),
        F(
            "unless an order follows",
            r"unless|until|if (?:an? )?order|once (?:an? )?order|when (?:an? )?order",
        ),
    ],
    "product-compliance": [
        F("product facts are in the specification", r"specification of the product"),
        F("LFGB", r"\bLFGB\b"),
        F("FDA", r"\bFDA\b"),
        F("EN 71", r"\bEN\s?71\b"),
        F("REACH", r"(?-i:\bREACH\b)"),
        F("food contact", r"food[- ]contact"),
        F(
            "where certificates are available",
            near(r"certificates?", r"available|request|provide|download|ask", 150),
        ),
    ],
    "care-instructions": [
        F("product facts are in the specification", r"specification of the product"),
        F("dishwasher", r"dishwasher"),
        F("microwave", r"microwave"),
        F(
            "material families",
            r"porcelain|ceramic|stoneware|glass|bamboo|melamine|silicone|stainless",
        ),
    ],
    "customs-faq": [
        F("broker decides final classification", near(r"\bbrokers?\b", r"classif\w+", 150)),
        F(
            "HS code disclaimer",
            near(
                r"\bHS\b",
                r"disclaim|indicative|guidance|not (?:binding|legally)|final|responsib",
                250,
            ),
        ),
        F("6912", r"6912"),
        F(
            "classification confirmed by the importer's customs broker",
            near(r"classification", r"confirmed by the importer['’]s customs broker", 250),
        ),
    ],
    "escalation-contacts": [
        F("reply HUMAN", r"(?-i:\bHUMAN\b)", r"\breply\b"),
        F("Asia/Shanghai business hours", r"Asia/Shanghai", r"hours"),
        F("no bank changes by phone number in email", near(r"\bbank\b", EMAIL, 250)),
    ],
    "faq-general": [
        F("MOQ", r"(?-i:\bMOQ\b)|minimum order quantit"),
        F("mixed containers", r"mixed[- ](?:\w+[- ])?(?:containers?|loads?)"),
        F("private label", r"private[- ]label"),
        F(
            "labeling routed to Sales",
            near(r"private[- ]label|label(?:l)?ing", r"(?-i:\bSales\b)", 250),
        ),
    ],
}

V4_FACTS = [
    F(
        "v4 has a 10-day damage window",
        near(r"damage\w*", r"\b(?:10|ten)[- ](?:calendar[- ])?days?\b", 150),
    )
]


def _norm_body(body: str) -> str:
    """Single-line text without Markdown emphasis, for tolerant matching."""
    text = re.sub(r"[*_`>|]", " ", body)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _sentences(body: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n\s*\n|\n\s*(?:[-*+]|\d+\.)\s+|\n\s*\|", body)
    return [_norm_body(p) for p in parts if p.strip()]


def check_fact(body: str, fact: Fact) -> bool:
    if fact.same_sentence:
        return any(
            all(re.search(p, s, re.IGNORECASE) for p in fact.patterns) for s in _sentences(body)
        )
    text = _norm_body(body)
    return all(re.search(p, text, re.IGNORECASE) for p in fact.patterns)


def test_b_every_outline_document_has_facts() -> None:
    assert set(FACTS) == set(OUTLINE)


@pytest.mark.parametrize("doc_id", sorted(OUTLINE))
def test_b_outline_facts(doc_id: str, kb_docs: list[KbDoc]) -> None:
    doc = _published(kb_docs).get(doc_id)
    assert doc is not None, f"missing published document {doc_id}"
    missing = [f.label for f in FACTS[doc_id] if not check_fact(doc.body, f)]
    assert not missing, f"{doc.path.name} lacks: {missing}"


def test_b_superseded_v4_has_the_10_day_window(kb_docs: list[KbDoc]) -> None:
    (v4,) = [d for d in superseded(kb_docs) if d.doc_id == "claims-returns-policy"]
    missing = [f.label for f in V4_FACTS if not check_fact(v4.body, f)]
    assert not missing, missing
    # v5 must not state the old window as its own
    v5 = _published(kb_docs)["claims-returns-policy"]
    assert not re.search(
        near(r"damage\w*", r"\b(?:10|ten)[- ]days?\b", 60), _norm_body(v5.body), re.I
    )


def test_b_fact_checker_can_fail() -> None:
    claims = FACTS["claims-returns-policy"][0]
    assert check_fact("Damage claims must be reported within 7 days of delivery.", claims)
    assert not check_fact("Damage claims must be reported within 8 days of delivery.", claims)
    dap = FACTS["incoterms-guide"][-1]
    ok = "Under DAP the buyer pays import duties and VAT at destination."
    assert check_fact(ok, dap)
    assert not check_fact(
        "Under DAP the seller delivers. The buyer pays import duties.\nVAT is due.", dap
    )
    assert check_fact(
        "Reply HUMAN to reach a person. Hours are 09:00 Asia/Shanghai.",
        FACTS["escalation-contacts"][0],
    )
    assert not check_fact("Reply human.", FACTS["escalation-contacts"][0])


# ============================================================ C. glossary

GLOSSARY_REQUIRED = [
    "EXW", "FOB", "CIF", "DAP", "DDP", "PI", "CI", "PL", "B/L", "COO", "HS", "SKU", "SO", "PO",
    "T/T", "L/C",
]  # fmt: skip


def test_c_glossary_never_translate_terms(glossary: list[str]) -> None:
    missing = [t for t in GLOSSARY_REQUIRED if t not in glossary]
    assert not missing, missing


def test_c_glossary_has_no_duplicates(glossary: list[str]) -> None:
    dup = [t for t, n in Counter(glossary).items() if n > 1]
    assert not dup, dup
    assert all(isinstance(t, str) and t.strip() == t and t for t in glossary)


# ============================================================ G. internal figures


def test_g_no_internal_figures_in_any_document(kb_docs: list[KbDoc]) -> None:
    found: list[str] = []
    for d in kb_docs:  # published and superseded alike
        text = d.path.read_text(encoding="utf-8")
        for hit in internal_figures(text):
            found.append(f"{d.path.name}: {hit!r}")
    assert not found, found


def test_g_scans_all_documents_including_the_superseded(kb_docs: list[KbDoc]) -> None:
    assert any(d.status == "superseded" for d in kb_docs)
    assert len(kb_docs) == len(OUTLINE) + 1


# ============================================================ J. owner review 2026-12-17


def _sentences_with(body: str, *patterns: str) -> list[str]:
    """Sentences (see _sentences) in which every pattern matches, case-insensitively."""
    return [s for s in _sentences(body) if all(re.search(p, s, re.IGNORECASE) for p in patterns)]


def _doc(kb_docs: list[KbDoc], doc_id: str) -> KbDoc:
    d = _published(kb_docs).get(doc_id)
    assert d is not None, f"missing published document {doc_id}"
    return d


def _text(kb_docs: list[KbDoc], doc_id: str) -> str:
    return _norm_body(_doc(kb_docs, doc_id).body)


def _no_sentence(kb_docs: list[KbDoc], doc_id: str, *patterns: str) -> None:
    hits = _sentences_with(_doc(kb_docs, doc_id).body, *patterns)
    assert not hits, f"{doc_id}.md has a sentence that must go or change: {hits}"


FREE_RE = r"\bfree\b|no fee|no charge|at no cost|without (?:\w+ ){0,2}(?:fee|charge)"
REFUSAL_ONLY_RE = r"\bonly\b"


def test_j_sentence_helper_can_fail() -> None:
    body = "Address changes are free of charge. Quantities cost money.\n\nOther text."
    assert _sentences_with(body, r"address", FREE_RE)
    assert not _sentences_with(body, r"quantit", FREE_RE)
    assert _sentences_with(
        "Accepted only from a registered contact.", r"registered contact", REFUSAL_ONLY_RE
    )
    assert not _sentences_with(
        "On request from a registered contact.", r"registered contact", REFUSAL_ONLY_RE
    )


def test_j_a1_payment_terms_state_no_amount(kb_docs: list[KbDoc]) -> None:
    d = _doc(kb_docs, "payment-terms")
    amounts = [h.text for h in scan_numbers(d.body, d.body_line_offset) if h.kind == "amount"]
    assert not amounts, f"payment-terms.md must not state a threshold amount: {amounts}"


def test_j_a2_address_change_is_never_called_free(kb_docs: list[KbDoc]) -> None:
    _no_sentence(kb_docs, "order-changes", r"address", FREE_RE)


def test_j_b5_shipping_guide_makes_no_notice_promise(kb_docs: list[KbDoc]) -> None:
    body = _text(kb_docs, "shipping-guide")
    assert not re.search(r"business days?", body, re.I), (
        "shipping-guide.md names a business-day time"
    )
    assert not re.search(r"(?:inform|notify|tell|advise) you within", body, re.I)


def test_j_b6_compensation_routes_to_human(kb_docs: list[KbDoc]) -> None:
    body = _text(kb_docs, "shipping-guide")
    assert re.search(near(r"compensation", r"(?-i:\bHUMAN\b)", 300), body, re.I), (
        "shipping-guide.md: reply HUMAN must stay within 300 characters of 'compensation'"
    )


def test_j_b7_coo_is_not_described_as_issued_after_departure(kb_docs: list[KbDoc]) -> None:
    body = _text(kb_docs, "documents-guide")
    assert not re.search(r"COO is issued after|issued after vessel departure", body, re.I)


CARE_FORBIDDEN = [
    "top rack", "bamboo", "soda-lime", "borosilicate", "generally suitable", "dishwasher safe",
    "dishwasher-safe", "is suitable for the dishwasher", "tolerates",
]  # fmt: skip


def test_j_c8_care_and_compliance_point_to_the_product_specification(kb_docs: list[KbDoc]) -> None:
    for doc_id in ("care-instructions", "product-compliance"):
        assert "specification of the product" in _text(kb_docs, doc_id).lower(), doc_id


def test_j_c8_care_instructions_make_no_unverified_product_claims(kb_docs: list[KbDoc]) -> None:
    low = _text(kb_docs, "care-instructions").lower()
    found = [w for w in CARE_FORBIDDEN if w in low]
    assert not found, f"care-instructions.md has unverified product claims: {found}"


def test_j_c8_every_dishwasher_sentence_defers_to_the_specification(kb_docs: list[KbDoc]) -> None:
    offenders = [
        s
        for s in _sentences_with(_doc(kb_docs, "care-instructions").body, r"dishwasher")
        if not re.search(r"specification|metallic|by hand", s, re.I)
    ]
    assert not offenders, (
        "care-instructions.md: a dishwasher sentence must refer to the specification, or be the "
        f"hand-wash advice for metallic decoration: {offenders}"
    )


COMPLIANCE_FORBIDDEN = r"\bare tested\b|\bis tested\b|we follow|complies|compliant"


def test_j_c8_product_compliance_claims_nothing_about_our_products(kb_docs: list[KbDoc]) -> None:
    hits = _sentences_with(_doc(kb_docs, "product-compliance").body, COMPLIANCE_FORBIDDEN)
    assert not hits, f"product-compliance.md states product facts that are not verified: {hits}"


def test_j_registered_contact_is_not_worded_as_a_refusal(kb_docs: list[KbDoc]) -> None:
    """Unverified senders are escalated to staff, so no document may say 'only' about them."""
    offenders = [
        f"{d.path.name}: {s}"
        for d in published(kb_docs)
        for s in _sentences_with(d.body, r"registered contact", REFUSAL_ONLY_RE)
    ]
    assert not offenders, offenders


# ---- FOB cost split (owner ruling 2026-12-17: secondary source, not ICC)

SUMMARY_COLUMNS = [
    "Main freight", "Insurance", "Export clearance", "Import clearance", "Duties and VAT",
    "Risk passes to the buyer",
]  # fmt: skip


def _fob_row(kb_docs: list[KbDoc]) -> dict[str, str]:
    body = section_body(_doc(kb_docs, "incoterms-guide").body, "Who pays what")
    table = parse_md_table(body)
    rows = [row for term, row in table.items() if term.startswith("FOB")]
    assert len(rows) == 1, (
        f"incoterms-guide.md summary table: expected one FOB row, got {len(rows)}"
    )
    return rows[0]


def test_j_fob_table_helper_can_fail() -> None:
    text = "intro\n| Term | A | B |\n|---|---|---|\n| FOB X | 1 | 2 |\n| CIF | 3 | 4 |\n\nafter"
    assert parse_md_table(text) == {"FOB X": {"A": "1", "B": "2"}, "CIF": {"A": "3", "B": "4"}}
    assert parse_md_table("no table") == {}
    body = "## One\nx\n## Two words\ny\nz\n## Three\nw"
    assert section_body(body, "Two").strip() == "y\nz"
    assert section_body(body, "Missing") == ""


def test_j_fob_row_has_no_see_your_pi(kb_docs: list[KbDoc]) -> None:
    row = _fob_row(kb_docs)
    bad = {k: v for k, v in row.items() if "see your pi" in v.lower()}
    assert not bad, f"incoterms-guide.md FOB row still defers to the PI: {bad}"
    table_text = section_body(_doc(kb_docs, "incoterms-guide").body, "Who pays what")
    assert "see your pi" not in table_text.lower(), (
        "incoterms-guide.md summary table: 'See your PI'"
    )


@pytest.mark.parametrize(
    ("column", "expected"),
    [
        ("Main freight", "Buyer"),
        ("Export clearance", "Harborline"),
        ("Import clearance", "Buyer"),
        ("Duties and VAT", "Buyer"),
    ],
)
def test_j_fob_row_cells(column: str, expected: str, kb_docs: list[KbDoc]) -> None:
    row = _fob_row(kb_docs)
    assert set(SUMMARY_COLUMNS) <= set(row), f"FOB row columns: {sorted(row)}"
    assert row[column] == expected, f"incoterms-guide.md FOB row, {column}: {row[column]!r}"


def test_j_fob_row_insurance_and_risk(kb_docs: list[KbDoc]) -> None:
    row = _fob_row(kb_docs)
    assert "not required of either party" in row["Insurance"].lower(), row["Insurance"]
    assert "on board" in row["Risk passes to the buyer"].lower(), row["Risk passes to the buyer"]


def test_j_fob_section_states_insurance_and_risk(kb_docs: list[KbDoc]) -> None:
    sec = _norm_body(section_body(_doc(kb_docs, "incoterms-guide").body, "FOB")).lower()
    assert sec, "incoterms-guide.md has no FOB section"
    assert "not required of either party by the rule" in sec, sec
    assert re.search(r"the buyer carries the risk from .{0,40}on board", sec), sec
    assert "shown on your pi" not in sec, "FOB section still defers the split to the PI"
