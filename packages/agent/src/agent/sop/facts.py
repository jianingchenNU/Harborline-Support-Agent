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
- `buyer_amount_mismatch`: the buyer's `stated_amount` differs from the order's lines value (a
  claim: the claim lines' value); only a fact (the ERP value is used), nothing fails.
- `change_lines_of`: the buyer's `change_lines`, validated ({"sku", "new_qty"} each, a
  non-negative int quantity, no sku twice), or None.
- `fx_call_matches`: the FX fact is used only when the `get_fx_rate` call the run sent asked
  for (order currency -> USD) at today's rate (orchestrator decision M5.2 part 2b).

claims_refunds (M5.2b; SOP-CLM-01/02/03, SOP-REF-01), `policy_facts(..., evidence_photos_count,
reported_on)`: the cancellation facts plus
  - `claim_type`: SOP-CLM-01 `damage`, SOP-CLM-03 `quality`, SOP-CLM-02 / SOP-REF-01 the buyer's
    `claim_type` as a token (damage | shortage | wrong_item | quality), else no facts;
  - `affected_lines_value` = `requested_amount` = sum(qty_affected * ERP unit price) over the
    buyer's `claim_lines` ({"sku", "qty_affected"}: an int 1..ordered quantity, every sku on the
    order, none twice); a price or amount the buyer states is never used;
  - `paid_amount` = order.paid, `already_refunded_or_credited` = order.refunded (both in the
    order's currency, else the order is unusable);
  - `delivered_at` = UTC date of the latest ACT EQUIPMENT GTOT event at the shipment's `pod`
    (`delivered_on`; none -> `shipment` is missing);
  - the claim being paid out is the latest-opened claim of the `get_claims` result with the
    claim type (`existing_claim`): `claim_status` its status, `reported_at` the UTC date of its
    `opened_at`; without one, `claim_status` None and `reported_at` = `reported_on` (the run's
    date);
  - `evidence_photos_count` = the argument, counted by code from stored attachments
    (`agent.sop.evidence`), never model text;
  - `auto_approved_last_30d`: the buyer's auto-approved 30-day total that `sop_decide` and
    `revalidate` read by code (`get_auto_approved_total`, M6.1c, owner decision 3) when it is a
    `Money` in the order's currency and not negative; without it (no read, any failure) it is
    set fail closed (orchestrator decision M5.2b) to the smallest amount in the order's currency
    worth more than USD 600 (the cap of CLM-AUTO-BAND-USD200), so the claim is never
    `auto_approve`.
  `missing_policy_facts` then names `order`, `buyer_profile`, `fx_rate`, `claims`, `shipment`.
- An order whose lines are not all in its totals' currency is unusable for every policy
  (decision 3 of part 2b, strict).

REF-01 overpayment (M5.4e, m5b-plan §4.7 D-OVERPAY): SOP-REF-01 also takes the buyer's
`claim_type` `overpayment`. Its facts need no claim lines, no claim and no delivery: the eligible
value is the ERP's overpaid amount `policy.money.overpaid(order, invoices)` (the one formula
commerce-mcp applies), `requested_amount` = `affected_lines_value` = that amount (a buyer-stated
amount is logged only, decision 22), `delivered_at` None, `reported_at` the run's date,
`evidence_photos_count` 0, `claim_status` None. The invoices are the `get_invoice` result READ BY
CODE (`invoices`, never offered to a model for this). A CANCELLED order gives no facts (`order`
is asked for: the settlement path stays human).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import ROUND_FLOOR, Decimal, InvalidOperation
from typing import Any, Literal, cast

from pydantic import ValidationError

from common.money import CurrencyMismatchError, Money, minor_units
from policy.facts import FACTS_BY_POLICY
from policy.money import CANCELLED, overpaid
from policy.sops.registry import NO_POLICY, default_sop_registry

ORDER, BUYER_PROFILE, FX_RATE = "order", "buyer_profile", "fx_rate"
CLAIMS, SHIPMENT, INVOICES = "claims", "shipment", "invoices"
CLAIM_LINES, CLAIM_TYPE, REQUESTED_RESOLUTION = "claim_lines", "claim_type", "requested_resolution"
CLAIMS_POLICY = "claims_refunds"
# claim types of claims_refunds a claims SOP proposes (overpayment is not a claim of the buyer)
CLAIM_TYPES: frozenset[str] = frozenset({"damage", "shortage", "wrong_item", "quality"})
# REF-01 overpayment (M5.4e, D-OVERPAY): the claim type whose facts come from the order and its
# invoices (read by code), not from claim lines
OVERPAYMENT = "overpayment"
OVERPAYMENT_SOPS: frozenset[str] = frozenset({"SOP-REF-01"})
# the claim type a claims SOP fixes; the others take the buyer's statement
SOP_CLAIM_TYPES: dict[str, str] = {"SOP-CLM-01": "damage", "SOP-CLM-03": "quality"}
# the anti-splitting cap of CLM-AUTO-BAND-USD200 (USD major units)
AUTO_BAND_30D_CAP_USD = Decimal(600)
REFUND, CREDIT_NOTE = "refund", "credit_note"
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
DERIVED_POLICIES: frozenset[str] = frozenset({"cancellation", "order_change", CLAIMS_POLICY})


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


def order_currency_of(tool_facts: Mapping[str, Any]) -> str | None:
    """The currency of the order's totals in the `get_order` fact, or None."""
    order = _mapping(tool_facts.get(ORDER))
    return None if order is None else _order_currency(order)


def _order_lines(order: Mapping[str, Any]) -> list[tuple[str, int, Money]] | None:
    """(sku, qty, unit price) of every line; None when a line is unusable, a sku repeats or a
    line is not in the currency of the order's totals."""
    raw = order.get("lines")
    currency = _order_currency(order)
    if not isinstance(raw, list) or currency is None:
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
    if any(price.currency != currency for _, _, price in lines):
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


def claim_lines_of(value: object) -> list[dict[str, Any]] | None:
    """The buyer's `claim_lines` as [{"sku", "qty_affected"}] (a positive int quantity, no sku
    twice), or None when unusable. Whether the order has the sku and the quantity is checked
    against the ERP order by `policy_facts`."""
    if not isinstance(value, list) or not value:
        return None
    lines: list[dict[str, Any]] = []
    for item in cast(list[object], value):
        line = _mapping(item)
        if line is None or set(line) != {"sku", "qty_affected"}:
            return None
        sku, qty = line["sku"], _strict_int(line["qty_affected"])
        if not isinstance(sku, str) or not sku.strip() or qty is None:
            return None
        if not 1 <= qty <= MAX_NEW_QTY:
            return None
        lines.append({"sku": sku.strip(), "qty_affected": qty})
    if len({line["sku"] for line in lines}) != len(lines):
        return None
    return lines


def claim_type_of(sop_id: str, buyer_facts: Mapping[str, Any]) -> str | None:
    """The claim type of a claims SOP: fixed by SOP-CLM-01 (damage) and SOP-CLM-03 (quality),
    else the buyer's `claim_type` as a token of `CLAIM_TYPES`; None otherwise."""
    fixed = SOP_CLAIM_TYPES.get(sop_id)
    if fixed is not None:
        return fixed
    token = change_kind_token(buyer_facts.get(CLAIM_TYPE))
    return token if token in CLAIM_TYPES else None


def is_overpayment(sop_id: str, buyer_facts: Mapping[str, Any]) -> bool:
    """REF-01 with the buyer's claim type `overpayment` (D-OVERPAY). Not a claim type of a claim
    the buyer opens (`claim_type_of` stays None for it): its facts come from the order and its
    invoices."""
    token = change_kind_token(buyer_facts.get(CLAIM_TYPE))
    return sop_id in OVERPAYMENT_SOPS and token == OVERPAYMENT


def order_cancelled(tool_facts: Mapping[str, Any]) -> bool:
    order = _mapping(tool_facts.get(ORDER))
    return order is not None and order.get("status") == CANCELLED


class _OrderView:
    """The order fields `policy.money.overpaid` reads."""

    def __init__(
        self, status: str, currency: str, total: Money, paid: Money, refunded: Money
    ) -> None:
        self.status, self.currency = status, currency
        self.total, self.paid, self.refunded = total, paid, refunded


class _InvoiceView:
    """One `get_invoice` row as `policy.money.overpaid` reads it. The read tool does not say
    what an invoice is for, so every one is a sale invoice: that matters only for a CANCELLED
    order, which never gets overpayment facts here."""

    def __init__(self, kind: str, amount: Money) -> None:
        self.kind, self.amount, self.purpose = kind, amount, "sale"


def _invoices(value: object) -> list[_InvoiceView] | None:
    """The rows of the `get_invoice` result (CI -> invoice, CN -> credit note), or None."""
    result = _mapping(value)
    raw = None if result is None else result.get("invoices")
    if not isinstance(raw, list):
        return None
    out: list[_InvoiceView] = []
    for item in cast(list[object], raw):
        row = _mapping(item)
        amount = None if row is None else _money(row.get("amount"))
        if row is None or amount is None or row.get("type") not in ("CI", "CN"):
            return None
        out.append(_InvoiceView("invoice" if row["type"] == "CI" else "credit_note", amount))
    return out


def overpaid_amount(tool_facts: Mapping[str, Any]) -> Money | None:
    """The ERP's overpaid amount of the order (`policy.money.overpaid`), or None when the order
    or its invoices are unusable (an invoice in another currency fails closed)."""
    order = _mapping(tool_facts.get(ORDER))
    invoices = _invoices(tool_facts.get(INVOICES))
    if order is None or invoices is None:
        return None
    status, currency = order.get("status"), _order_currency(order)
    if not isinstance(status, str) or currency is None:
        return None
    total = _order_money(order, "totals", currency)
    paid = _order_money(order, "paid", currency)
    refunded = _order_money(order, "refunded", currency)
    if total is None or paid is None or refunded is None:
        return None
    try:
        return overpaid(_OrderView(status, currency, total, paid, refunded), invoices)
    except CurrencyMismatchError:
        return None


def _aware(value: object) -> datetime | None:
    """An ISO-8601 timestamp WITH a zone, in UTC; None for anything else (a naive time)."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _claim_rows(tool_facts: Mapping[str, Any]) -> list[Mapping[str, Any]] | None:
    """The rows of the `get_claims` result, or None when there is no usable result."""
    result = _mapping(tool_facts.get(CLAIMS))
    raw = None if result is None else result.get("claims")
    if not isinstance(raw, list):
        return None
    rows: list[Mapping[str, Any]] = []
    for item in cast(list[object], raw):
        row = _mapping(item)
        if row is None:
            return None
        rows.append(row)
    return rows


def existing_claim(
    tool_facts: Mapping[str, Any], claim_type: str | None
) -> Mapping[str, Any] | None:
    """The latest-opened claim of `claim_type` in the `get_claims` result, whatever its status
    (a rejected one included, so the engine rejects); None when there is none."""
    rows = _claim_rows(tool_facts)
    if rows is None or claim_type is None:
        return None
    same = [r for r in rows if r.get("type") == claim_type]
    if not same:
        return None
    oldest = datetime.min.replace(tzinfo=UTC)
    return max(same, key=lambda r: _aware(r.get("opened_at")) or oldest)


def delivered_on(shipment: object) -> date | None:
    """UTC date of the latest actual gate-out (ACT EQUIPMENT GTOT) at the shipment's port of
    discharge, or None."""
    fields = _mapping(shipment)
    if fields is None:
        return None
    pod, events = fields.get("pod"), fields.get("events")
    if not isinstance(pod, str) or not pod or not isinstance(events, list):
        return None
    latest: datetime | None = None
    for item in cast(list[object], events):
        event = _mapping(item)
        if event is None:
            continue
        if (
            event.get("eventType") != "EQUIPMENT"
            or event.get("eventCode") != "GTOT"
            or event.get("classifier") != "ACT"
            or event.get("location") != pod
        ):
            continue
        at = _aware(event.get("at"))
        if at is not None and (latest is None or at > latest):
            latest = at
    return None if latest is None else latest.date()


def requested_resolution(value: object) -> Literal["refund", "credit_note"]:
    """What the buyer asked for as a token: `refund` only when the statement says refund and
    not credit; anything else (a credit note, nothing, both) is the credit-note default."""
    if not isinstance(value, str):
        return CREDIT_NOTE
    text = value.lower()
    if REFUND in text and "credit" not in text:
        return REFUND
    return CREDIT_NOTE


def _order_money(order: Mapping[str, Any], name: str, currency: str) -> Money | None:
    value = _money(order.get(name))
    return value if value is not None and value.currency == currency else None


def _claims_order_ok(order: Mapping[str, Any], currency: str) -> bool:
    """The order's paid and refunded amounts are in its currency."""
    return (
        _order_money(order, "paid", currency) is not None
        and _order_money(order, "refunded", currency) is not None
    )


def claim_value(tool_facts: Mapping[str, Any], buyer_facts: Mapping[str, Any]) -> Money | None:
    """sum(qty_affected * ERP unit price) over the buyer's claim lines, or None when a line is
    unusable, not on the order or more than ordered."""
    order = _mapping(tool_facts.get(ORDER))
    wanted = claim_lines_of(buyer_facts.get(CLAIM_LINES))
    if order is None or wanted is None:
        return None
    currency, lines = _order_currency(order), _order_lines(order)
    if currency is None or lines is None:
        return None
    on_order = {sku: (qty, price) for sku, qty, price in lines}
    total = 0
    for line in wanted:
        if line["sku"] not in on_order:
            return None
        qty, price = on_order[line["sku"]]
        if line["qty_affected"] > qty:
            return None
        total += line["qty_affected"] * price.amount_minor
    return Money(amount_minor=total, currency=currency)


def fail_closed_auto_total(currency: str, fx_to_usd: Decimal) -> Money:
    """The smallest amount in `currency` worth more than USD 600 at `fx_to_usd`."""
    scale = Decimal(10) ** minor_units(currency)
    minor = (AUTO_BAND_30D_CAP_USD * scale / fx_to_usd).to_integral_value(ROUND_FLOOR) + 1
    return Money(amount_minor=int(minor), currency=currency)


def _claims_facts(
    sop_id: str,
    tool_facts: Mapping[str, Any],
    buyer_facts: Mapping[str, Any],
    base: dict[str, Any],
    currency: str,
    *,
    evidence_photos_count: object,
    reported_on: date | None,
) -> dict[str, Any] | None:
    if is_overpayment(sop_id, buyer_facts):
        return _overpayment_facts(tool_facts, base, currency, reported_on=reported_on)
    order = _mapping(tool_facts.get(ORDER)) or {}
    claim_type = claim_type_of(sop_id, buyer_facts)
    value = claim_value(tool_facts, buyer_facts)
    paid = _order_money(order, "paid", currency)
    refunded = _order_money(order, "refunded", currency)
    delivered = delivered_on(tool_facts.get(SHIPMENT))
    photos = _strict_int(evidence_photos_count)
    if claim_type is None or value is None or paid is None or refunded is None:
        return None
    if delivered is None or photos is None or photos < 0 or _claim_rows(tool_facts) is None:
        return None
    claim = existing_claim(tool_facts, claim_type)
    if claim is None:
        status, reported = None, reported_on
    else:
        raw_status, opened = claim.get("status"), _aware(claim.get("opened_at"))
        if not isinstance(raw_status, str) or not raw_status or opened is None:
            return None
        status, reported = raw_status, opened.date()
    if reported is None:
        return None
    fx = cast(Decimal, base["fx_to_usd"])
    return {
        **base,
        "claim_type": claim_type,
        "delivered_at": delivered,
        "reported_at": reported,
        "evidence_photos_count": photos,
        "requested_amount": value,
        "affected_lines_value": value,
        "claim_status": status,
        "paid_amount": paid,
        "already_refunded_or_credited": refunded,
        "auto_approved_last_30d": fail_closed_auto_total(currency, fx),
    }


def _overpayment_facts(
    tool_facts: Mapping[str, Any],
    base: dict[str, Any],
    currency: str,
    *,
    reported_on: date | None,
) -> dict[str, Any] | None:
    """REF-01 overpayment facts (D-OVERPAY, see the module doc); None for a CANCELLED order."""
    order = _mapping(tool_facts.get(ORDER)) or {}
    if order_cancelled(tool_facts) or reported_on is None:
        return None
    value = overpaid_amount(tool_facts)
    paid = _order_money(order, "paid", currency)
    refunded = _order_money(order, "refunded", currency)
    if value is None or paid is None or refunded is None:
        return None
    fx = cast(Decimal, base["fx_to_usd"])
    return {
        **base,
        "claim_type": OVERPAYMENT,
        "delivered_at": None,
        "reported_at": reported_on,
        "evidence_photos_count": 0,
        "requested_amount": value,
        "affected_lines_value": value,
        "claim_status": None,
        "paid_amount": paid,
        "already_refunded_or_credited": refunded,
        "auto_approved_last_30d": fail_closed_auto_total(currency, fx),
    }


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


def _trusted_total(total: object, currency: str) -> bool:
    """A code-read total that may replace the fail-closed one (M6.1c)."""
    return (
        isinstance(total, Money)
        and total.currency == currency
        and type(total.amount_minor) is int
        and total.amount_minor >= 0
    )


def policy_facts(
    sop_id: str,
    tool_facts: Mapping[str, Any],
    buyer_facts: Mapping[str, Any],
    *,
    sender_verified: bool,
    evidence_photos_count: int = 0,
    reported_on: date | None = None,
    auto_approved_total: Money | None = None,
) -> dict[str, Any] | None:
    """The SOP policy's facts (see the module doc), or None. `auto_approved_total` (M6.1c): the
    buyer's auto-approved 30-day total read by code (`agent.sop.auto_total`); it becomes
    `auto_approved_last_30d` of the claims facts when it is a `Money` in the order's currency
    and not negative, else the fail-closed total stays."""
    policy_id = _policy_of(sop_id)
    if policy_id == NO_POLICY or policy_id not in DERIVED_POLICIES:
        return None
    built = _base(tool_facts)
    value = lines_value(tool_facts)
    if built is None or value is None:
        return None
    facts, lines, currency = built
    if policy_id == CLAIMS_POLICY:
        claims = _claims_facts(
            sop_id,
            tool_facts,
            buyer_facts,
            facts,
            currency,
            evidence_photos_count=evidence_photos_count,
            reported_on=reported_on,
        )
        if claims is None:
            return None
        if _trusted_total(auto_approved_total, currency):
            claims["auto_approved_last_30d"] = auto_approved_total
        facts = claims
    elif policy_id == "cancellation":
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
    policy_id = _policy_of(sop_id)
    if policy_id not in DERIVED_POLICIES:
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
    if order_ok and policy_id == CLAIMS_POLICY and order is not None and currency is not None:
        order_ok = _claims_order_ok(order, currency)
    overpayment = policy_id == CLAIMS_POLICY and is_overpayment(sop_id, buyer_facts)
    if overpayment and order_cancelled(tool_facts):
        order_ok = False  # the settlement of a cancelled order stays human (D-OVERPAY)
    if not order_ok:
        missing.append(ORDER)
    if _flags(tool_facts.get(BUYER_PROFILE)) is None:
        missing.append(BUYER_PROFILE)
    if currency is None or _fx_to_usd(currency, tool_facts.get(FX_RATE)) is None:
        missing.append(FX_RATE)
    if overpayment:
        if _invoices(tool_facts.get(INVOICES)) is None:
            missing.append(INVOICES)
    elif policy_id == CLAIMS_POLICY:
        if _claim_rows(tool_facts) is None:
            missing.append(CLAIMS)
        if delivered_on(tool_facts.get(SHIPMENT)) is None:
            missing.append(SHIPMENT)
    return tuple(missing)


def buyer_amount_mismatch(
    sop_id: str, tool_facts: Mapping[str, Any], buyer_facts: Mapping[str, Any]
) -> bool:
    """The amount the buyer states differs from the order's lines value (a fact only)."""
    if _policy_of(sop_id) not in DERIVED_POLICIES:
        return False
    stated = _money(buyer_facts.get(STATED_AMOUNT))
    value = (
        claim_value(tool_facts, buyer_facts)
        if _policy_of(sop_id) == CLAIMS_POLICY
        else lines_value(tool_facts)
    )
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


_DOCUMENT_LIST_SEPARATORS = re.compile(r"\s*(?:,|&|\band\b)\s*", re.IGNORECASE)


def document_types_of(value: object) -> list[str]:
    """M6.3: the document codes the buyer's `document_type` names (one code, or several
    separated by commas, `and`, `&` or whitespace), in order, once each; unknown tokens are
    dropped (features/05 L2: "BL_COPY" and "PL"). A whole value or a part that is one name
    (`packing list`, `Commercial invoice`) counts as that code. The SOP proposes one
    `send_document` per code."""
    if not isinstance(value, str) or not value.strip():
        return []
    whole = document_type_of(value)
    if whole is not None:
        return [whole]
    found: list[str] = []
    for part in _DOCUMENT_LIST_SEPARATORS.split(value):
        code = document_type_of(part)
        codes = [code] if code is not None else [document_type_of(t) for t in part.split()]
        for c in codes:
            if c is not None and c not in found:
                found.append(c)
    return found


__all__ = [
    "CLAIM_TYPES",
    "DERIVED_POLICIES",
    "DOCUMENT_TYPES",
    "INVOICES",
    "OVERPAYMENT",
    "OVERPAYMENT_SOPS",
    "buyer_amount_mismatch",
    "change_kind_token",
    "change_lines_of",
    "claim_lines_of",
    "claim_type_of",
    "claim_value",
    "delivered_on",
    "document_type_of",
    "document_types_of",
    "documents_issued",
    "existing_claim",
    "fail_closed_auto_total",
    "fx_call_matches",
    "is_overpayment",
    "lines_value",
    "missing_policy_facts",
    "order_cancelled",
    "order_currency_of",
    "overpaid_amount",
    "policy_facts",
    "requested_resolution",
]
