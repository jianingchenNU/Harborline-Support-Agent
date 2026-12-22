"""Builders of `ReplyEvidence` for the reply-number tests (M6 gate 3, owner ruling 2026-12-22).

The evidence is built here from typed facts and trusted texts, NEVER from the sentence under test.
This is the only place that touches the construction surface of `common.reply_numbers`
(the interface of the implementer's plan, scratchpad/scope-ruling.md):

    reply_evidence_from(facts=, kb=[(text, lang)], buyer_texts=, message_id=) -> ReplyEvidence
    ReplyEvidence.to_json() / from_json()     the snapshot (version 4)
    commitment_number_findings(text, evidence, *, lang, own_domains=()) -> findings whose
                                              `.check` is "untraced_number"

If the implementation names these differently, change THIS file only.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterable, Sequence
from typing import Any

from fakes import real_tools as rt
from fakes.lang import lang_of

CODE = "untraced_number"


def mod() -> Any:
    return importlib.import_module("common.reply_numbers")


class KbText(str):
    """A trusted text that holds a value no real tool field carries (a percentage, a payment term):
    it enters the evidence as a KB chunk does."""


def evidence(
    facts: Iterable[Any] = (),
    texts: Iterable[str] = (),
    buyer: Iterable[str] = (),
    message_id: str | None = None,
    lang: str | None = None,
) -> Any:
    plain: list[Any] = []
    verdicts: list[Any] = []
    kb: list[tuple[str, str]] = []
    for f in facts:
        if isinstance(f, KbText):
            kb.append((str(f), lang_of(str(f))))
        elif isinstance(f, dict) and "policy_id" in f:
            verdicts.append(f)
        else:
            plain.append(f)
    kb += [(t, lang_of(t)) for t in texts]
    buyer = list(buyer)
    guard = importlib.import_module("guards.output").evidence_from(
        verdicts=verdicts, tools=plain, kb=kb, executed=[]
    )
    ev = mod().reply_evidence_from(
        verdicts=verdicts,
        facts=plain,
        kb=kb,
        buyer_texts=buyer,
        lang=lang or (lang_of(buyer[0]) if buyer else "en"),
        message_id=message_id,
    )
    ev.guard = guard  # the amounts, percentages and dates of guards.output, the same facts
    return ev


def findings(text: str, ev: Any, lang: str | None = None) -> list[Any]:
    """The FULL path of the drafter (lead 2026-12-22, b3): the amount, percentage and date checks of
    `guards.output` (authorised amounts, readable forms), the digit numbers of the commitment
    sentences, the web addresses and the bank details of `common.reply_numbers`, and the API's date
    check. `declared_vs_extracted` is a check of the declared commitments, not of the numbers."""
    lg = lang or lang_of(text)
    out = importlib.import_module("guards.output")
    rn = mod()
    got: list[Any] = []
    guard = getattr(ev, "guard", None)
    if guard is not None:
        got += out.commitment_findings(text, [], guard, lang=lg)
    got += out.unreadable_amount_findings(text, lang=lg)
    got += out.unreadable_date_findings(text, lang=lg)
    got += rn.commitment_number_findings(text, ev, lang=lg)
    got += rn.address_findings(text, ev)
    got += rn.bank_detail_findings(text, ev, lang=lg)
    seen = {(f.check, f.detail) for f in got}
    for f in rn.traced_date_findings(text, ev, lang=lg):
        if (f.check, f.detail) not in seen and not got:
            got.append(f)
    return [f for f in got if f.check != "declared_vs_extracted"]


def codes(fs: Sequence[Any]) -> set[str]:
    return {f.check if hasattr(f, "check") else f["check"] for f in fs}


def untraced(text: str, ev: Any) -> bool:
    return CODE in codes(findings(text, ev))


# --- typed facts: built from the REAL models of the tools (U11), see fakes.real_tools ------------
def money(minor: int, cur: str = "EUR") -> dict[str, Any]:
    """The eligible amount of a policy verdict."""
    return rt.verdict(minor, cur)


def goods(n: int, unit: str = "carton") -> dict[str, Any]:
    """An order with one line of `n` pieces whose product name holds the noun `unit`."""
    return rt.order(lines=(("P-24SET", f"Standard {unit}", n, 7),))


def damaged(n: int) -> dict[str, Any]:
    """The claim lines of a proposed `create_claim` (checked against the order by our service)."""
    return rt.claim_action("P-24SET", n)


def days(n: int) -> dict[str, Any]:
    """The only real tool field that counts days: `window_days` of the auto-approved total."""
    return rt.auto_approved(window_days=n)


def weeks(n: int) -> KbText:
    """No tool field counts weeks: a trusted text (KB chunk) states it."""
    return KbText(f"The usual period is {n} weeks.")


def date(iso: str) -> dict[str, Any]:
    """The ETA of the tracking result."""
    return rt.tracking(etd=None, eta=iso)


def ident(value: str) -> dict[str, Any]:
    return rt.order(so_no=value)


def pct_text(p: str) -> str:
    return f"A discount of {p} % applies to this order under the current terms."


def plausible() -> Any:
    """What a recorded order-status run plausibly holds, from the real tool models."""
    ev = evidence(
        facts=[
            rt.order(
                "SO-2026-14903",
                "PO-5120",
                lines=(("P-24SET", "Standard carton", 40, 9583),),
                status="SHIPPED",
                total=115000,
                paid=0,
                milestones=(("DISC", "2027-01-14"),),
            ),
            rt.tracking(
                etd="2027-01-12",
                eta="2027-01-15",
                status="SHIPPED",
                containers=["MSCU1234567"],
                events=[("DISCHARGED", "2027-01-14", "14:00:00")],
            ),
            rt.invoices(number="INV/2026/0012", amount=115000, paid=0, due="2027-01-31"),
            rt.claims("CLM-2026-00001", 96000),
            rt.claim_action("P-24SET", 3),
            rt.verdict(96000),
            rt.auto_approved(window_days=7),
        ],
        texts=[
            "Refunds reach the account within 5 to 10 business days. Payment terms are net 30 "
            "days from the invoice date. The minimum order quantity is 50 cartons per SKU; for "
            "the 24-piece set it is 10 cartons at EUR 12.50 per carton. Orders above EUR 5,000.00 "
            "ship free of charge. 2 % discount (Skonto) for payment within 10 days. Customer "
            "service: +49 40 1234567. HS code 7013.37."
        ],
    )
    return ev


def stamped(snapshot: dict[str, Any], message_id: Any) -> dict[str, Any]:
    """The snapshot as the product writes it, with the id of its message. An id the test set
    (another message's) is kept; a missing or null one is filled (null tests use stamp=False)."""
    return snapshot if snapshot.get("message_id") else {**snapshot, "message_id": str(message_id)}
