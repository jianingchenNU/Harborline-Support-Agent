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

from fakes import real_tools as rt
from fakes.lang import lang_of

REPO = Path(__file__).resolve().parents[2]


def M(a: int, c: str = "EUR") -> dict[str, Any]:
    return {"amount_minor": a, "currency": c}


# U11: every tool result is dumped from the REAL model (fakes.real_tools)
ORDER: dict[str, Any] = rt.order(
    version="4",
    lines=(
        ("P-100", "Oak side table", 40, 4800),
        ("22423", "Regency Cakestand 3 Tier", 120, 1250),
        ("P-300", "Set of 6 glass tumblers", 15, 960),
    ),
    total=356400,
    paid=356400,
)
PROFILE: dict[str, Any] = rt.profile("41")
TRACK: dict[str, Any] = rt.tracking(etd="2026-11-05", eta="2026-12-08")
INV: dict[str, Any] = rt.invoices()
DOCS: dict[str, Any] = rt.documents((("318", "CI"),))
VERD: dict[str, Any] = rt.verdict(9600)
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
    lang: str = "en",
) -> Any:
    from common.reply_numbers import ReplyEvidence, reply_evidence_from

    e = reply_evidence_from(
        verdicts=list(verdicts),
        facts=[*tools, *extra],
        kb=[(t, lang_of(t)) for t in (kb_texts() if kbt is None else kbt)],
        buyer_texts=buyer,
        lang=lang,
    )
    return ReplyEvidence.from_json(json.loads(json.dumps(e.to_json())))


def both(s: str, lang: str | None = None, *, declared: Sequence[dict[str, Any]] = (), tools: Sequence[Any] = TOOLS, verdicts: Sequence[Any] = (VERD,), kbt: Sequence[str] | None = None, buyer: Sequence[str] = (BUYER,), extra: Sequence[Any] = (), amount: int = 9600, cur: str = "EUR", restricted: bool = False, actions: Sequence[dict[str, Any]] | None = None, snapshot_extra: Sequence[Any] | None = None, handoff: str | None = None) -> tuple[list[Any], list[Any]]:  # fmt: skip
    """(findings of the drafter's code check, findings of the approval API's text check). The reply
    language is the one given, else the language of the sentence (lead 2026-12-22, b1)."""
    lang = lang or lang_of(s)
    from agent.drafting.guard import code_findings
    from agent.drafting.models import Commitment, DraftOutput, Paragraph
    from api.approvals.service import DEFAULT_OWN_DOMAINS, reply_text_findings
    from guards.output import evidence_from

    kbt = kb_texts() if kbt is None else kbt
    e = ev(tools, verdicts, kbt, buyer, extra, lang)
    if not declared and ("96.00" in s or "96,00" in s):
        declared = [{"kind": "refund", "amount_minor": 9600, "currency": "EUR"}]
    o = DraftOutput(
        language=lang,
        paragraphs=[Paragraph(subtask="x", text=s, citations=[], decline=None)],
        commitments=[Commitment(**c) for c in declared],
        handoff=handoff,  # type: ignore[arg-type]
    )
    f = code_findings(output=o, body=s, target_language=lang, subtasks=["x"], known_ids=[], evidence=evidence_from(verdicts=verdicts, tools=tools, kb=[(t, lang_of(t)) for t in kbt], derived=extra), source_text="\n".join([*buyer, *(json.dumps(v) for v in (*verdicts, *tools, *extra)), *kbt]), recipient=RECIPIENT, own_domains=DEFAULT_OWN_DOMAINS, restricted=restricted, number_evidence=e)  # fmt: skip
    snap = e if snapshot_extra is None else ev(tools, verdicts, kbt, buyer, snapshot_extra)
    acts = [{"payload": {"amount": M(amount, cur)}}] if actions is None else list(actions)
    r = reply_text_findings(s, acts, verdicts=list(verdicts), recipient=RECIPIENT, evidence_snapshot=snap.to_json(), language=lang)  # fmt: skip  # lang: the language of the latest draft (owner ruling 2026-12-22, L2)
    return list(f), list(r)


NUMBER_CHECKS = {
    "amount_mismatch", "unauthorized_discount", "untraced_commitment", "superseded_amount",
    "declared_vs_extracted", "other_party_pii", "account_data", "internal_data",
    "unreadable_amount", "unreadable_date", "untraced_number", "bank_detail",
}  # fmt: skip


def _check(f: Any) -> str:
    return str(f.check if hasattr(f, "check") else f["check"])


def held_by_both(s: str, lang: str | None = None, **k: Any) -> bool:
    """Held on both paths by a number, date, amount or address check: a text that only gives
    `wrong_language` (or another check that is not about the numbers) is not held for the right
    reason (lead 2026-12-22, item 5)."""
    a, b = both(s, lang, **k)
    return any(_check(f) in NUMBER_CHECKS for f in a) and any(_check(f) in NUMBER_CHECKS for f in b)


def clean_in_both(s: str, lang: str | None = None, **k: Any) -> bool:
    a, b = both(s, lang, **k)
    return not a and not b


def detail(f: Any) -> str:
    return str(getattr(f, "detail", None) or (f.get("detail") if isinstance(f, dict) else f))
