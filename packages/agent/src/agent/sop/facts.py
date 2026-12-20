"""Policy facts of an SOP from typed tool results (plan §4.3 `sop_decide`, §5; M5.2 part 2b).

Pure: no I/O, no model. Changelog v1.1.15: "ERP facts come only from typed tool results;
buyer-stated parameters come from sop_extract ... never used as policy facts in place of ERP
facts". AGENTS.md: money is int minor units, never float.

- `policy_facts(sop_id, tool_facts, buyer_facts, *, sender_verified)`: exactly the fields of the
  SOP policy's facts model (`policy.facts.FACTS_BY_POLICY`), `Money` for amounts and a
  `Decimal` FX snapshot; None when an input is missing or unusable (the caller says
  `needs_info`) and for an SOP whose policy is `none`.
  - cancellation (SOP-ORD-03, the whole order): `order_status` = order.status, `buyer_flags` =
    buyer_profile.account_flags, `sender_verified` (the message's identity, code),
    `fx_to_usd` = Decimal(fx_rate.rate) (1 for a USD order), `affected_lines_value` =
    sum(qty * unit_price) over the order lines;
  - order_change (SOP-ORD-02, `change_kind` qty): the same plus `change_kind` "qty",
    `value_delta` = sum((new_qty - qty) * unit_price) over the buyer's `change_lines` (valued at
    the ERP unit price; negative when the order shrinks), `destination_country` None.
  The order's currency is that of its totals; lines in more than one currency, a repeated sku
  or an order without a version (the `expected_version` of any write) are refused.
- `missing_policy_facts`: the ERP facts (tool fact names) a run still lacks or cannot use, in
  the order `order`, `buyer_profile`, `fx_rate` (`fx_rate` only for an order not in USD, or
  while the order is unknown).
- `buyer_amount_mismatch`: the buyer's `stated_amount` differs from the order's lines value;
  only a fact (the ERP value is used), nothing fails.
- `change_lines_of`: the buyer's `change_lines`, validated ({"sku", "new_qty"} each, a
  non-negative int quantity, no sku twice), or None.
- `fx_call_matches`: the FX fact is used only when the `get_fx_rate` call the run sent asked
  for (order currency -> USD) at today's rate (orchestrator decision M5.2 part 2b).
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, cast

from pydantic import ValidationError

from common.money import Money
from policy.facts import FACTS_BY_POLICY
from policy.sops.registry import NO_POLICY, default_sop_registry

ORDER, BUYER_PROFILE, FX_RATE = "order", "buyer_profile", "fx_rate"
CHANGE_KIND, CHANGE_LINES = "change_kind", "change_lines"
STATED_AMOUNT = "stated_amount"
QTY = "qty"
USD = "USD"
MAX_NEW_QTY = 1_000_000  # = commerce_mcp LineChangeIn.new_qty bound
# `erp_gateway.models.DocType` (contracts/mcp-tools.md `send_document.doc_type`).
DOCUMENT_TYPES: frozenset[str] = frozenset({"PI", "CI", "PL", "BL_COPY", "COO", "TEST_REPORT"})
DOCUMENT_ALIASES: dict[str, str] = {
    "proforma_invoice": "PI",
    "pro_forma_invoice": "PI",
    "commercial_invoice": "CI",
    "packing_list": "PL",
    "bill_of_lading": "BL_COPY",
    "bill_of_lading_copy": "BL_COPY",
    "bl": "BL_COPY",
    "b/l": "BL_COPY",
    "certificate_of_origin": "COO",
    "test_report": "TEST_REPORT",
}
# The policies whose facts this module derives; the claims facts come with M5.2b.
DERIVED_POLICIES: frozenset[str] = frozenset({"cancellation", "order_change"})


# --- small typed readers (None when the value is not what the tool contract says) ------------
def _mapping(value: object) -> Mapping[str, Any] | None:
    if isinstance(value, Mapping):
        return cast(Mapping[str, Any], value)
    return None


def _strict_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _money(value: object) -> Money | None:
    fields = _mapping(value)
    if fields is None:
        return None
    amount, currency = _strict_int(fields.get("amount_minor")), fields.get("currency")
    if amount is None or not isinstance(currency, str):
        return None
    try:
        return Money(amount_minor=amount, currency=currency)
    except (ValidationError, ValueError, TypeError):
        return None


def _has_version(order: Mapping[str, Any]) -> bool:
    """The order carries the version a write must name (`expected_version`)."""
    version = order.get("version")
    return isinstance(version, str) and bool(version)


def _order_currency(order: Mapping[str, Any]) -> str | None:
    totals = _money(order.get("totals"))
    return totals.currency if totals is not None else None


def _order_lines(order: Mapping[str, Any]) -> list[tuple[str, int, Money]] | None:
    """(sku, qty, unit price) of every line; None when a line is unusable, a sku repeats or the
    lines are in more than one currency."""
    raw = order.get("lines")
    if not isinstance(raw, list):
        return None
    lines: list[tuple[str, int, Money]] = []
    for item in cast(list[object], raw):
        line = _mapping(item)
        if line is None:
            return None
        sku, qty, price = (
            line.get("sku"),
            _strict_int(line.get("qty")),
            _money(line.get("unit_price")),
        )
        if not isinstance(sku, str) or not sku or qty is None or qty < 0 or price is None:
            return None
        lines.append((sku, qty, price))
    if len({sku for sku, _, _ in lines}) != len(lines):
        return None
    if len({price.currency for _, _, price in lines}) > 1:
        return None
    return lines


def _fx_to_usd(currency: str, fx: object) -> Decimal | None:
    if currency == USD:
        return Decimal(1)
    fields = _mapping(fx)
    rate = None if fields is None else fields.get("rate")
    if not isinstance(rate, str):  # an exact decimal string; a float is never accepted
        return None
    try:
        value = Decimal(rate)
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0:
        return None
    return value


def _flags(profile: object) -> list[str] | None:
    fields = _mapping(profile)
    raw = None if fields is None else fields.get("account_flags")
    if not isinstance(raw, list):
        return None
    flags = cast(list[object], raw)
    if not all(isinstance(f, str) for f in flags):
        return None
    return [str(f) for f in flags]


def change_kind_token(value: object) -> str | None:
    """The buyer's `change_kind` as a token (`Ship to` -> `ship_to`), None when not stated."""
    if not isinstance(value, str) or not value.strip():
        return None
    return "_".join(value.strip().lower().replace("-", " ").split())


def change_lines_of(value: object) -> list[dict[str, Any]] | None:
    """The buyer's `change_lines` as [{"sku", "new_qty"}], or None when unusable."""
    if not isinstance(value, list) or not value:
        return None
    lines: list[dict[str, Any]] = []
    for item in cast(list[object], value):
        line = _mapping(item)
        if line is None or set(line) != {"sku", "new_qty"}:
            return None
        sku, qty = line["sku"], _strict_int(line["new_qty"])
        if not isinstance(sku, str) or not sku.strip() or qty is None:
            return None
        if not 0 <= qty <= MAX_NEW_QTY:
            return None
        lines.append({"sku": sku.strip(), "new_qty": qty})
    if len({line["sku"] for line in lines}) != len(lines):
        return None
    return lines


def _policy_of(sop_id: str) -> str:
    return default_sop_registry().get(sop_id).policy_id


def _base(
    tool_facts: Mapping[str, Any],
) -> tuple[dict[str, Any], list[tuple[str, int, Money]], str] | None:
    """The ERP inputs every derived policy shares (the sender fact is added by the model)."""
    order = _mapping(tool_facts.get(ORDER))
    if order is None:
        return None
    status, currency, lines = order.get("status"), _order_currency(order), _order_lines(order)
    flags = _flags(tool_facts.get(BUYER_PROFILE))
    if not isinstance(status, str) or not status or currency is None or lines is None:
        return None
    if flags is None or not _has_version(order):
        return None
    fx = _fx_to_usd(currency, tool_facts.get(FX_RATE))
    if fx is None:
        return None
    base: dict[str, Any] = {
        "order_status": status,
        "buyer_flags": flags,
        "fx_to_usd": fx,
    }
    return base, lines, currency


def lines_value(tool_facts: Mapping[str, Any]) -> Money | None:
    """sum(qty * unit_price) of the order's lines, in the order's currency (exact integers)."""
    order = _mapping(tool_facts.get(ORDER))
    if order is None:
        return None
    currency, lines = _order_currency(order), _order_lines(order)
    if currency is None or lines is None:
        return None
    return Money(
        amount_minor=sum(qty * price.amount_minor for _, qty, price in lines), currency=currency
    )


def policy_facts(
    sop_id: str,
    tool_facts: Mapping[str, Any],
    buyer_facts: Mapping[str, Any],
    *,
    sender_verified: bool,
) -> dict[str, Any] | None:
    """The SOP policy's facts (see the module doc), or None."""
    policy_id = _policy_of(sop_id)
    if policy_id == NO_POLICY or policy_id not in DERIVED_POLICIES:
        return None
    built = _base(tool_facts)
    value = lines_value(tool_facts)
    if built is None or value is None:
        return None
    facts, lines, currency = built
    if policy_id == "cancellation":
        facts["affected_lines_value"] = value
    else:  # order_change: a quantity change, valued at the ERP's unit prices
        if change_kind_token(buyer_facts.get(CHANGE_KIND)) != QTY:
            return None
        wanted = change_lines_of(buyer_facts.get(CHANGE_LINES))
        if wanted is None:
            return None
        on_order = {sku: (qty, price) for sku, qty, price in lines}
        delta = 0
        for line in wanted:
            if line["sku"] not in on_order:
                return None
            qty, price = on_order[line["sku"]]
            delta += (line["new_qty"] - qty) * price.amount_minor
        facts.update(
            change_kind=QTY,
            value_delta=Money(amount_minor=delta, currency=currency),
            destination_country=None,
        )
    model = FACTS_BY_POLICY[policy_id]
    try:  # the engine's own facts model checks the result (the sender fact is its field)
        typed = model(**facts, sender_verified=bool(sender_verified))
    except ValidationError:
        return None
    return {name: getattr(typed, name) for name in model.model_fields}


def missing_policy_facts(
    sop_id: str, tool_facts: Mapping[str, Any], buyer_facts: Mapping[str, Any]
) -> tuple[str, ...]:
    """The ERP facts the SOP's policy still lacks or cannot use (see the module doc)."""
    if _policy_of(sop_id) not in DERIVED_POLICIES:
        return ()
    missing: list[str] = []
    order = _mapping(tool_facts.get(ORDER))
    currency = None if order is None else _order_currency(order)
    order_ok = (
        order is not None
        and isinstance(order.get("status"), str)
        and bool(order.get("status"))
        and currency is not None
        and _order_lines(order) is not None
        and _has_version(order)
    )
    if not order_ok:
        missing.append(ORDER)
    if _flags(tool_facts.get(BUYER_PROFILE)) is None:
        missing.append(BUYER_PROFILE)
    if currency is None or _fx_to_usd(currency, tool_facts.get(FX_RATE)) is None:
        missing.append(FX_RATE)
    return tuple(missing)


def buyer_amount_mismatch(
    sop_id: str, tool_facts: Mapping[str, Any], buyer_facts: Mapping[str, Any]
) -> bool:
    """The amount the buyer states differs from the order's lines value (a fact only)."""
    if _policy_of(sop_id) not in DERIVED_POLICIES:
        return False
    stated = _money(buyer_facts.get(STATED_AMOUNT))
    value = lines_value(tool_facts)
    if stated is None or value is None:
        return False
    return (stated.amount_minor, stated.currency) != (value.amount_minor, value.currency)


def fx_call_matches(arguments: Mapping[str, Any] | None, tool_facts: Mapping[str, Any]) -> bool:
    """The `get_fx_rate` call asked for (order currency -> USD) at today's rate."""
    order = _mapping(tool_facts.get(ORDER))
    currency = None if order is None else _order_currency(order)
    if arguments is None or currency is None:
        return False
    if arguments.get("date") is not None or set(arguments) - {"from", "to", "date"}:
        return False
    return arguments.get("from") == currency and arguments.get("to") == USD


def documents_issued(documents: object) -> frozenset[str]:
    """Types of the documents the `list_documents` result says were issued."""
    fields = _mapping(documents)
    raw = None if fields is None else fields.get("documents")
    if not isinstance(raw, list):
        return frozenset()
    issued: set[str] = set()
    for item in cast(list[object], raw):
        doc = _mapping(item)
        if doc is not None and isinstance(doc.get("type"), str) and doc.get("issued_at"):
            issued.add(str(doc["type"]))
    return frozenset(issued)


def document_type_of(value: object) -> str | None:
    """The buyer's `document_type` as the tool's code (`ci`, `Commercial invoice` -> `CI`), or
    None when it names no document type the tools know."""
    token = change_kind_token(value)
    if token is None:
        return None
    code = DOCUMENT_ALIASES.get(token, token.upper())
    return code if code in DOCUMENT_TYPES else None


__all__ = [
    "DERIVED_POLICIES",
    "DOCUMENT_TYPES",
    "buyer_amount_mismatch",
    "change_kind_token",
    "change_lines_of",
    "document_type_of",
    "documents_issued",
    "fx_call_matches",
    "lines_value",
    "missing_policy_facts",
    "policy_facts",
]
