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

CODE = "untraced_number"


def mod() -> Any:
    return importlib.import_module("common.number_evidence")


def evidence(
    facts: Iterable[Any] = (), texts: Iterable[str] = (), buyer: Iterable[str] = ()
) -> Any:
    ev = mod().NumberEvidence()
    for f in facts:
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


# --- typed facts ----------------------------------------------------------------------------------
def money(minor: int, cur: str = "EUR") -> dict[str, Any]:
    return {"verdict": {"eligible_amount": {"amount_minor": minor, "currency": cur}}}


def goods(n: int, unit: str = "carton") -> dict[str, Any]:
    return {"order": {"lines": [{"sku": "P-24SET", "qty": n, "unit": unit}]}}


def damaged(n: int) -> dict[str, Any]:
    return {"claim": {"ref": "CLM-2026-00001", "qty_damaged": n}}


def days(n: int) -> dict[str, Any]:
    return {"verdict": {"photo_window_days": n}}


def weeks(n: int) -> dict[str, Any]:
    return {"shipment": {"lead_time_weeks": n}}


def date(iso: str) -> dict[str, Any]:
    return {"shipment": {"eta": iso}}


def ident(value: str) -> dict[str, Any]:
    return {"order": {"so_no": value}}


def pct_text(p: str) -> str:
    return f"A discount of {p} % applies to this order under the current terms."


def plausible() -> Any:
    """What a recorded order-status run plausibly holds (the red-team's ordinary-reply evidence)."""
    ev = evidence(
        facts=[
            {
                "order": {
                    "so_no": "SO-2026-14903",
                    "status": "SHIPPED",
                    "currency": "EUR",
                    "lines": [
                        {
                            "sku": "P-24SET",
                            "qty": 40,
                            "qty_delivered": 38,
                            "unit": "carton",
                            "unit_price_minor": 9583,
                        }
                    ],
                    "amount_total_minor": 115000,
                },
                "shipment": {
                    "container": "MSCU1234567",
                    "etd": "2027-01-12",
                    "eta": "2027-01-15",
                    "events": [
                        {"code": "DISCHARGED", "at": "2027-01-14T14:00:00Z", "port": "NLRTM"}
                    ],
                    "packages": 12,
                },
                "invoice": {
                    "ref": "INV/2026/0012",
                    "total": {"amount_minor": 115000, "currency": "EUR"},
                    "due_date": "2027-01-31",
                    "payment_terms": "Net 30",
                },
                "claim": {"ref": "CLM-2026-00001", "qty_damaged": 3, "missing": 2},
                "verdict": {
                    "computed": {"eligible_amount": {"amount_minor": 96000, "currency": "EUR"}},
                    "photo_window_days": 7,
                },
            }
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
