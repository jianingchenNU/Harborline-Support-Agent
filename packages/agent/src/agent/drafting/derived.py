"""Facts code builds for the drafter (M6.5b, owner rulings 2 and 3); pure, no model.

- Open balance (ruling 2): for every customer invoice (`type == "CI"`) of an OK `get_invoice`
  result, `amount - paid_amount` in integer minor units, only when both are typed money in the
  same currency, paid <= amount and the invoice number is a plain id. Its own citation id
  `derived:open_balance:<number>` lets the reply state it and the commitments check trace it; the
  model still does no arithmetic on money.
- Not found (ruling 3): for every `get_order` call that answered NotFound for a plain reference
  the buyer wrote, a fixed statement naming the reference as the buyer wrote it. The fact is the
  same whether the reference does not exist or belongs to another buyer: it holds nothing but the
  reference and the statement.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from agent.drafting.context import ToolBlock

PLAIN_ID = re.compile(r"[A-Za-z0-9._-]{1,40}")
_CURRENCY = re.compile(r"[A-Z]{3}")
OPEN_BALANCE = "open_balance"
ORDER_NOT_FOUND = "order_not_found"
NOT_FOUND_STATEMENT = "could not be found for your account"
CUSTOMER_INVOICE = "CI"


@dataclass(frozen=True)
class DerivedFact:
    tag: str  # the citation id, `derived:open_balance:<invoice number>`
    content: Mapping[str, Any]


@dataclass(frozen=True)
class NotFoundFact:
    tag: str  # the citation id, `not_found:<reference as written>`
    content: Mapping[str, Any]


def _money(value: object) -> tuple[int, str] | None:
    if not isinstance(value, Mapping):
        return None
    fields = cast(Mapping[str, Any], value)
    minor: object = fields.get("amount_minor")
    currency: object = fields.get("currency")
    if not isinstance(minor, int) or isinstance(minor, bool):
        return None
    if not isinstance(currency, str) or not _CURRENCY.fullmatch(currency):
        return None
    return minor, currency


def _invoices(content: object) -> list[Mapping[str, Any]]:
    if not isinstance(content, Mapping):
        return []
    found: object = cast(Mapping[str, Any], content).get("invoices")
    if not isinstance(found, list | tuple):
        return []
    items = cast(Sequence[object], found)
    return [cast(Mapping[str, Any], i) for i in items if isinstance(i, Mapping)]


def derived_facts(tools: Sequence[ToolBlock]) -> list[DerivedFact]:
    """The open balance of every fully typed customer invoice, one per number, in call order."""
    facts: list[DerivedFact] = []
    seen: set[str] = set()
    for block in tools:
        for invoice in _invoices(block.content):
            number: object = invoice.get("number")
            if invoice.get("type") != CUSTOMER_INVOICE or not isinstance(number, str):
                continue
            if not PLAIN_ID.fullmatch(number) or number in seen:
                continue
            total, paid = _money(invoice.get("amount")), _money(invoice.get("paid_amount"))
            if total is None or paid is None or total[1] != paid[1] or paid[0] > total[0]:
                continue
            seen.add(number)
            facts.append(
                DerivedFact(
                    tag=f"derived:{OPEN_BALANCE}:{number}",
                    content={
                        "kind": OPEN_BALANCE,
                        "invoice": number,
                        "amount_minor": total[0] - paid[0],
                        "currency": total[1],
                        "basis": "amount minus paid_amount",
                    },
                )
            )
    return facts


def _as_written(reference: str, message_text: str) -> str | None:
    """The reference as the buyer wrote it (one token, case-insensitive), or None."""
    pattern = re.compile(
        r"(?<![A-Za-z0-9._-])" + re.escape(reference) + r"(?![A-Za-z0-9_-])", re.IGNORECASE
    )
    found = pattern.search(message_text)
    return None if found is None else found.group(0)


def not_found_facts(
    sop_results: Sequence[Mapping[str, Any]], *, message_text: str
) -> list[NotFoundFact]:
    """One fixed statement per `get_order` NotFound reference the buyer wrote, in call order."""
    facts: list[NotFoundFact] = []
    seen: set[str] = set()
    for result in sop_results:
        calls: object = result.get("calls") or []
        if not isinstance(calls, list | tuple):
            continue
        for item in cast(Sequence[object], calls):
            if not isinstance(item, Mapping):
                continue
            call = cast(Mapping[str, Any], item)
            if call.get("name") != "get_order" or call.get("outcome") != "error":
                continue
            reference: object = call.get("reference")
            if call.get("error_type") != "NotFound" or not isinstance(reference, str):
                continue
            if not PLAIN_ID.fullmatch(reference):
                continue
            written = _as_written(reference, message_text)
            if written is None or written.lower() in seen:
                continue
            seen.add(written.lower())
            facts.append(
                NotFoundFact(
                    tag=f"not_found:{written}",
                    content={
                        "kind": ORDER_NOT_FOUND,
                        "reference": written,
                        "statement": NOT_FOUND_STATEMENT,
                    },
                )
            )
    return facts


__all__ = [
    "NOT_FOUND_STATEMENT",
    "PLAIN_ID",
    "DerivedFact",
    "NotFoundFact",
    "derived_facts",
    "not_found_facts",
]
