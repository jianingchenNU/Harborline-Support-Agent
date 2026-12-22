"""Builders of `NumberEvidence` for the evidence-rule tests (M6 gate round 3, "every number in a
reply comes from the evidence").

The evidence is built here from typed facts and trusted texts, NEVER from the sentence under test.
This is the only place that touches the construction surface of `common.number_evidence`; the
assumed surface is:

    NumberEvidence()                      an empty evidence
    .add_facts(obj)                       typed tool/verdict/order JSON (types come from the field)
    .add_text(text)                       a trusted text (policy, KB chunk): amounts, percentages,
                                          dates, quantities, verbatim runs, with short context
    .add_buyer_text(text)                 the buyer's message (untrusted: identifiers and
                                          quantities only, never an amount, percentage or date)
    .to_json() -> dict                    the snapshot (JSON-safe)
    NumberEvidence.from_json(dict)        its inverse
    untraced_numbers(text, evidence) -> list of findings with `.check == "untraced_number"`

If the implementation names these differently, change THIS file only.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterable, Sequence
from typing import Any

from fakes import real_tools as rt

CODE = "untraced_number"


def mod() -> Any:
    return importlib.import_module("common.number_evidence")


class KbText(str):
    """A trusted text that holds a value no real tool field carries (a duration in weeks, a
    percentage, a payment term): it enters the evidence as a KB chunk does."""


def evidence(
    facts: Iterable[Any] = (), texts: Iterable[str] = (), buyer: Iterable[str] = ()
) -> Any:
    ev = mod().NumberEvidence()
    for f in facts:
        if isinstance(f, KbText):
            ev.add_text(str(f))
        else:
            ev.add_facts(f)
    for t in texts:
        ev.add_text(t)
    for b in buyer:
        ev.add_buyer_text(b)
    return ev


def findings(text: str, ev: Any) -> list[Any]:
    return list(mod().untraced_numbers(text, ev))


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
