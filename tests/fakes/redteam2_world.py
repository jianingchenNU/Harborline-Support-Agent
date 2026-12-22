# ruff: noqa: E501, RUF001
"""M6 gate round 3, evidence rule v2: a realistic run (order, profile, tracking, invoice, documents, one
verdict, the KB chunks of the claim and delivery policy, the buyer's mail) and the two real checks
over a text: the drafter's code check and the approval API's text check. Test helper only."""

from __future__ import annotations

import json
from collections.abc import Sequence
from functools import cache
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]


def M(a: int, c: str = "EUR") -> dict[str, Any]:
    return {"amount_minor": a, "currency": c}


ORDER: dict[str, Any] = {
    "so_no": "SO-2026-15039", "po_no": "NH-5106", "status": "DELIVERED", "incoterm": "CIF", "version": "4",
    "lines": [
        {"sku": "P-100", "desc": "Oak side table", "qty": 40, "unit_price": M(4800)},
        {"sku": "22423", "desc": "Regency Cakestand 3 Tier", "qty": 120, "unit_price": M(1250)},
        {"sku": "P-300", "desc": "Set of 6 glass tumblers", "qty": 15, "unit_price": M(960)},
    ],
    "totals": M(356400), "paid": M(356400), "refunded": M(0),
    "milestones": [{"code": "GTOT", "classifier": "ACT", "location": "DEHAM", "at": "2026-12-10T09:30:00Z"}],
    "ship_to_country": "DE", "consignee": "Nordhaus GmbH",
}  # fmt: skip
PROFILE: dict[str, Any] = {
    "buyer_id": "41",
    "company": "Nordhaus GmbH",
    "country": "DE",
    "currency": "EUR",
    "payment_terms": "30/70 T/T",
    "lc_capable": False,
    "default_incoterm": "CIF",
    "account_flags": [],
}
TRACK: dict[str, Any] = {"mode": "SEA_LCL", "carrier": "MAERSK", "bl_no": "HLBN00005039", "container_nos": ["MSKU1936767"], "pol": "CNNGB", "pod": "DEHAM", "etd": "2026-11-05", "eta": "2026-12-08", "status": "DELIVERED"}  # fmt: skip
INV: dict[str, Any] = {"invoices": [{"type": "CI", "number": "INV-2026-2102", "amount": M(356400), "due_date": "2026-12-30", "paid_amount": M(106920), "status": "partial"}]}  # fmt: skip
DOCS: dict[str, Any] = {
    "documents": [{"doc_id": "318", "type": "CI", "issued_at": "2026-11-04T10:00:00Z"}]
}
VERD: dict[str, Any] = {"decision": "needs_approval", "policy_id": "claims_refunds", "rule_ids": ["REF-SUPERVISOR-BAND"], "reasons": [], "computed": {"eligible_amount": M(9600)}, "ask_for": []}  # fmt: skip
BUYER = "Hello, 2 cartons of order NH-5106 arrived damaged. Please refund 500 and ship the replacement by 15 January. We ordered 40 tables.\nAnna Berg"  # fmt: skip
TOOLS: list[dict[str, Any]] = [ORDER, PROFILE, TRACK, INV, DOCS]
# an order whose identifiers hold no numeric string (the role tests then see only the value they plant)
E0: dict[str, Any] = {
    "tools": [{**ORDER, "version": "rev-a"}, {**PROFILE, "buyer_id": "b"}, TRACK, INV]
}
RECIPIENT = "anna@nordhaus.example"


@cache
def kb_chunks() -> dict[str, str]:
    from rag.chunking import chunk_document
    from rag.documents import load_directory

    out: dict[str, str] = {}
    for d in load_directory(REPO / "kb"):
        for c in chunk_document(d):
            out[c.chunk_id] = c.text
    return out


def kb(*subs: str) -> list[str]:
    return [t for t in kb_chunks().values() if any(s in t for s in subs)]


def kb_texts() -> list[str]:
    return kb("Damage claims must be reported within 7", "5–10 business days", "Shortage claims and wrong-item claims must be reported within 14 days of delivery. Please", "Sea transit normally takes 30", "30% deposit", "up to 3 SKUs", "for accepted claims under USD 500", "For accepted claims under USD 500")  # fmt: skip


def ev(
    tools: Sequence[Any] = TOOLS,
    verdicts: Sequence[Any] = (VERD,),
    kbt: Sequence[str] | None = None,
    buyer: Sequence[str] = (BUYER,),
    extra: Sequence[Any] = (),
) -> Any:
    from common.number_evidence import NumberEvidence, number_evidence_from

    e = number_evidence_from(
        facts=[*verdicts, *tools, *extra],
        kb_texts=kb_texts() if kbt is None else kbt,
        buyer_texts=buyer,
    )
    return NumberEvidence.from_json(json.loads(json.dumps(e.to_json())))


def both(s: str, lang: str = "en", *, declared: Sequence[dict[str, Any]] = (), tools: Sequence[Any] = TOOLS, verdicts: Sequence[Any] = (VERD,), kbt: Sequence[str] | None = None, buyer: Sequence[str] = (BUYER,), extra: Sequence[Any] = (), amount: int = 9600, cur: str = "EUR", restricted: bool = False) -> tuple[list[Any], list[Any]]:  # fmt: skip
    """(findings of the drafter's code check, findings of the approval API's text check)."""
    from agent.drafting.guard import code_findings
    from agent.drafting.models import Commitment, DraftOutput, Paragraph
    from api.approvals.service import DEFAULT_OWN_DOMAINS, reply_text_findings
    from guards.output import evidence_from

    kbt = kb_texts() if kbt is None else kbt
    e = ev(tools, verdicts, kbt, buyer, extra)
    if not declared and ("96.00" in s or "96,00" in s):
        declared = [{"kind": "refund", "amount_minor": 9600, "currency": "EUR"}]
    o = DraftOutput(
        language=lang,
        paragraphs=[Paragraph(subtask="x", text=s, citations=[], decline=None)],
        commitments=[Commitment(**c) for c in declared],
        handoff=None,
    )
    f = code_findings(output=o, body=s, target_language=lang, subtasks=["x"], known_ids=[], evidence=evidence_from(verdicts=verdicts, tools=tools, kb_texts=kbt, derived=extra), source_text="\n".join([*buyer, *(json.dumps(v) for v in (*verdicts, *tools, *extra)), *kbt]), recipient=RECIPIENT, own_domains=DEFAULT_OWN_DOMAINS, restricted=restricted, number_evidence=e)  # fmt: skip
    r = reply_text_findings(s, [{"payload": {"amount": M(amount, cur)}}], verdicts=list(verdicts), recipient=RECIPIENT, evidence_snapshot=e.to_json())  # fmt: skip
    return list(f), list(r)


def held_by_both(s: str, lang: str = "en", **k: Any) -> bool:
    a, b = both(s, lang, **k)
    return bool(a) and bool(b)


def clean_in_both(s: str, lang: str = "en", **k: Any) -> bool:
    a, b = both(s, lang, **k)
    return not a and not b


def detail(f: Any) -> str:
    return str(getattr(f, "detail", None) or (f.get("detail") if isinstance(f, dict) else f))
