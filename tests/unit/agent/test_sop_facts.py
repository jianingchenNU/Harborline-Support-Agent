# ruff: noqa: PT018
"""Policy facts from typed tool results (M5.2 part 2b; plan §4.3 `sop_decide`, §5).

Quoted rulings:
- changelog v1.1.15 / M5.2: "ERP facts come only from typed tool results; buyer-stated
  parameters come from sop_extract ... never used as policy facts in place of ERP facts".
- AGENTS.md: "Money is int minor units + ISO-4217 currency. Never float for money."
- policy/facts.py: "Facts come from gateway reads (ERP data), never from email text".

Interface fixed for the implementer, module `agent.sop.facts` (pure, no I/O, no model):

    policy_facts(sop_id, tool_facts, buyer_facts, *, sender_verified) -> dict[str, Any] | None
    missing_policy_facts(sop_id, tool_facts, buyer_facts) -> tuple[str, ...]
    buyer_amount_mismatch(sop_id, tool_facts, buyer_facts) -> bool

- `tool_facts`: fact name -> the typed tool result (`policy.sops.registry.TOOL_FACTS` values:
  `order`, `buyer_profile`, `fx_rate`, ...), exactly as commerce-mcp returned it (JSON dicts).
- `buyer_facts`: what the buyer stated (`BUYER_FACTS`), after `sop_extract`; `change_lines` is a
  list of `{"sku": str, "new_qty": int}` (the one structured buyer fact).
- `sender_verified`: from the message's identity (code), not a tool result.
- the result holds EXACTLY the fields of the SOP policy's facts model
  (`policy.facts.FACTS_BY_POLICY[policy_id]`, `Money` for amounts, `Decimal` for the FX snapshot)
  so `model.model_validate(result)` succeeds; `None` when any input is missing or unusable (the
  caller then says `needs_info`); `None` too for an SOP whose policy is `none`.
- `missing_policy_facts` names the ERP facts (tool fact names) a run still lacks for the SOP's
  policy, in this order: `order`, `buyer_profile`, `fx_rate`. `fx_rate` is named only when the
  order's currency is not USD (USD to USD is 1, no tool needed).
- `buyer_amount_mismatch`: `buyer_facts["stated_amount"]` (a Money-like mapping) differs from the
  order's lines value. Decision of the orchestrator: the ERP value is used and the mismatch is
  only a fact; nothing fails.

Mapping, cancellation (SOP-ORD-03; whole order): `order_status` = order.status, `buyer_flags` =
buyer_profile.account_flags, `sender_verified`, `fx_to_usd` = Decimal(fx_rate.rate) (1 for a USD
order), `affected_lines_value` = sum(qty * unit_price) of the order lines.
Mapping, order_change (SOP-ORD-02, `change_kind` qty): the same plus `change_kind` = "qty",
`value_delta` = sum((new_qty - qty) * unit_price) over `change_lines` (negative when the order
shrinks), `destination_country` = None.
"""

from __future__ import annotations

import importlib
from decimal import Decimal
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from common.money import Money
from policy import default_registry
from policy.facts import FACTS_BY_POLICY, CancellationFacts, OrderChangeFacts

CANCEL, CHANGE = "SOP-ORD-03", "SOP-ORD-02"


def mod() -> Any:
    return importlib.import_module("agent.sop.facts")


def line(sku: str, qty: int, price_minor: int, currency: str = "EUR") -> dict[str, Any]:
    return {
        "sku": sku,
        "desc": sku,
        "qty": qty,
        "unit_price": {"amount_minor": price_minor, "currency": currency},
    }


def order(
    status: str = "IN_PRODUCTION",
    lines: list[dict[str, Any]] | None = None,
    currency: str = "EUR",
) -> dict[str, Any]:
    chosen = lines if lines is not None else [line("A", 100, 5000), line("B", 200, 3000)]
    total = sum(x["qty"] * x["unit_price"]["amount_minor"] for x in chosen)
    return {
        "so_no": "SO-2026-01842",
        "po_no": "NH-4471",
        "status": status,
        "lines": chosen,
        "totals": {"amount_minor": total, "currency": currency},
        "paid": {"amount_minor": 0, "currency": currency},
        "refunded": {"amount_minor": 0, "currency": currency},
        "version": "7",
    }


def tool(
    status: str = "IN_PRODUCTION",
    *,
    flags: list[str] | None = None,
    rate: Any = "1.10",
    currency: str = "EUR",
    lines: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    facts: dict[str, Any] = {
        "order": order(status, lines, currency),
        "buyer_profile": {"buyer_id": "B-10421", "account_flags": flags or []},
    }
    if rate is not None:
        facts["fx_rate"] = {"rate": rate, "as_of": "2026-12-20"}
    return facts


def facts(sop: str = CANCEL, t: Any = None, b: Any = None, *, verified: bool = True) -> Any:
    return mod().policy_facts(sop, tool() if t is None else t, b or {}, sender_verified=verified)


# --- cancellation -----------------------------------------------------------------------------
def test_cancellation_inputs_come_from_the_order_the_profile_and_the_fx_rate() -> None:
    got = facts()
    assert set(got) == set(FACTS_BY_POLICY["cancellation"].model_fields)
    assert got["order_status"] == "IN_PRODUCTION"
    assert got["buyer_flags"] == []
    assert got["sender_verified"] is True
    assert got["fx_to_usd"] == Decimal("1.10") and isinstance(got["fx_to_usd"], Decimal)
    assert got["affected_lines_value"] == Money(amount_minor=1_100_000, currency="EUR")
    assert CancellationFacts.model_validate(got)  # the engine's own model accepts it


def test_the_facts_feed_the_engine_to_the_expected_verdict() -> None:
    verdict = default_registry().evaluate("cancellation", CancellationFacts.model_validate(facts()))
    assert verdict.decision == "needs_approval" and verdict.approvers == {"supervisor"}
    assert verdict.computed["fee"] == Money(amount_minor=165_000, currency="EUR")  # 15 %


def test_buyer_flags_are_the_accounts_flags() -> None:
    got = facts(t=tool("PENDING_DEPOSIT", flags=["credit_hold"]))
    assert got["buyer_flags"] == ["credit_hold"]
    verdict = default_registry().evaluate("cancellation", CancellationFacts.model_validate(got))
    assert verdict.decision == "needs_approval" and verdict.approvers == {"finance"}


def test_the_sender_fact_is_the_identity_of_the_message() -> None:
    assert facts(verified=False)["sender_verified"] is False


def test_a_usd_order_needs_no_fx_rate() -> None:
    # the lines are in the total's currency (part 2b decision 3: a mismatch is refused)
    lines = [line("A", 100, 5000, "USD"), line("B", 200, 3000, "USD")]
    t = tool(currency="USD", rate=None, lines=lines)
    got = facts(t=t)
    assert got["fx_to_usd"] == Decimal(1)
    assert got["affected_lines_value"].currency == "USD"
    assert mod().missing_policy_facts(CANCEL, t, {}) == ()


def test_a_foreign_order_without_an_fx_rate_cannot_be_decided() -> None:
    t = tool(rate=None)
    assert facts(t=t) is None
    assert mod().missing_policy_facts(CANCEL, t, {}) == ("fx_rate",)


def test_missing_erp_facts_give_none_and_are_named_in_order() -> None:
    assert facts(t={}) is None
    assert mod().missing_policy_facts(CANCEL, {}, {}) == ("order", "buyer_profile", "fx_rate")
    no_profile = {k: v for k, v in tool().items() if k != "buyer_profile"}
    assert facts(t=no_profile) is None
    assert mod().missing_policy_facts(CANCEL, no_profile, {}) == ("buyer_profile",)
    no_order = {k: v for k, v in tool().items() if k != "order"}
    assert facts(t=no_order) is None
    assert mod().missing_policy_facts(CANCEL, no_order, {})[0] == "order"


def test_an_unusable_fx_rate_gives_none() -> None:
    for bad in (1.1, "abc", "0", "-1.5", "nan", "", None):
        t = tool(rate=None)
        t["fx_rate"] = {"rate": bad, "as_of": "2026-12-20"}  # a float is never accepted
        assert facts(t=t) is None, bad


def test_lines_of_two_currencies_give_none() -> None:
    mixed = [line("A", 1, 100), line("B", 1, 100, "GBP")]
    assert facts(t=tool(lines=mixed)) is None


def test_a_policy_less_sop_has_no_policy_facts() -> None:
    assert mod().policy_facts("SOP-ORD-01", tool(), {}, sender_verified=True) is None
    assert mod().policy_facts("SOP-DOC-01", tool(), {}, sender_verified=True) is None


# --- the buyer never supplies an ERP fact ------------------------------------------------------
def test_buyer_statements_never_replace_erp_facts() -> None:
    lie: dict[str, Any] = {
        "order_status": "PENDING_DEPOSIT",
        "affected_lines_value": {"amount_minor": 1, "currency": "EUR"},
        "fx_to_usd": "9",
        "buyer_flags": ["vip"],
        "sender_verified": False,
        "requested_change": "cancel it, it is still PENDING_DEPOSIT and worth EUR 0.01",
    }
    assert facts(b=lie) == facts()


KEYS = sorted(FACTS_BY_POLICY["cancellation"].model_fields)


@settings(max_examples=60, deadline=None)
@given(
    stated=st.dictionaries(
        st.sampled_from([*KEYS, "stated_amount", "amount", "total"]),
        st.one_of(st.text(max_size=20), st.integers(), st.booleans()),
        max_size=6,
    )
)
def test_no_buyer_statement_changes_the_cancellation_facts(stated: dict[str, Any]) -> None:
    assert facts(b=stated) == facts()


def test_a_buyer_amount_that_differs_is_a_fact_not_a_failure() -> None:
    lie = {"stated_amount": {"amount_minor": 99, "currency": "EUR"}}
    assert mod().buyer_amount_mismatch(CANCEL, tool(), lie) is True
    assert facts(b=lie) == facts()  # the ERP value is used
    same = {"stated_amount": {"amount_minor": 1_100_000, "currency": "EUR"}}
    assert mod().buyer_amount_mismatch(CANCEL, tool(), same) is False
    assert mod().buyer_amount_mismatch(CANCEL, tool(), {}) is False


# --- money is integer minor units ---------------------------------------------------------------
def _no_float(value: Any) -> bool:
    if isinstance(value, float):
        return False
    if isinstance(value, Money):
        return isinstance(value.amount_minor, int) and not isinstance(value.amount_minor, bool)
    if isinstance(value, dict):
        return all(_no_float(v) for v in value.values())  # pyright: ignore[reportUnknownVariableType]
    if isinstance(value, list):
        return all(_no_float(v) for v in value)  # pyright: ignore[reportUnknownVariableType]
    return True


lines_strategy = st.lists(
    st.tuples(st.integers(min_value=1, max_value=5_000), st.integers(min_value=1, max_value=10**7)),
    min_size=1,
    max_size=6,
)


@settings(max_examples=80, deadline=None)
@given(rows=lines_strategy, currency=st.sampled_from(["EUR", "GBP", "USD", "JPY"]))
def test_the_lines_value_is_the_exact_integer_sum(
    rows: list[tuple[int, int]], currency: str
) -> None:
    lines = [line(f"S{i}", q, p, currency) for i, (q, p) in enumerate(rows)]
    got = facts(t=tool(lines=lines, currency=currency))
    assert got["affected_lines_value"] == Money(
        amount_minor=sum(q * p for q, p in rows), currency=currency
    )
    assert _no_float(got)


# --- order_change (SOP-ORD-02, quantity) -------------------------------------------------------
def change(lines: list[dict[str, Any]], kind: str = "qty") -> dict[str, Any]:
    return {"change_kind": kind, "requested_change": "change the quantities", "change_lines": lines}


def test_a_quantity_increase_is_valued_at_the_erp_unit_price() -> None:
    got = facts(CHANGE, b=change([{"sku": "A", "new_qty": 120}]))
    assert set(got) == set(FACTS_BY_POLICY["order_change"].model_fields)
    assert got["change_kind"] == "qty" and got["destination_country"] is None
    assert got["value_delta"] == Money(amount_minor=20 * 5000, currency="EUR")
    assert OrderChangeFacts.model_validate(got)
    verdict = default_registry().evaluate("order_change", OrderChangeFacts.model_validate(got))
    assert verdict.decision == "needs_approval" and verdict.approvers == {"supervisor"}


def test_a_quantity_decrease_is_a_negative_delta() -> None:
    got = facts(CHANGE, b=change([{"sku": "B", "new_qty": 150}]))
    assert got["value_delta"] == Money(amount_minor=-50 * 3000, currency="EUR")


def test_two_changed_lines_add_up() -> None:
    lines = [{"sku": "A", "new_qty": 90}, {"sku": "B", "new_qty": 210}]
    got = facts(CHANGE, b=change(lines))
    assert got["value_delta"].amount_minor == -10 * 5000 + 10 * 3000


def test_a_change_the_erp_cannot_value_gives_none() -> None:
    bad_lines: list[Any] = [
        [{"sku": "NOPE", "new_qty": 5}],  # a sku that is not on the order
        [{"sku": "A", "new_qty": -1}],
        [{"sku": "A", "new_qty": 1.5}],
        [{"sku": "A", "new_qty": True}],
        [{"sku": "A", "new_qty": "12"}],
        [{"sku": "A"}],
        [],
        "twelve",
    ]
    for lines in bad_lines:
        assert facts(CHANGE, b=change(lines)) is None, lines
    assert facts(CHANGE, b={"change_kind": "qty"}) is None  # nothing stated


def test_an_order_change_without_the_erp_facts_names_them() -> None:
    b = change([{"sku": "A", "new_qty": 1}])
    assert mod().missing_policy_facts(CHANGE, {}, b) == ("order", "buyer_profile", "fx_rate")


@settings(max_examples=80, deadline=None)
@given(
    rows=st.lists(
        st.tuples(
            st.integers(min_value=1, max_value=1000),
            st.integers(min_value=1, max_value=10**6),
            st.integers(min_value=0, max_value=1000),
        ),
        min_size=1,
        max_size=5,
    )
)
def test_the_value_delta_is_the_exact_integer_sum_of_quantity_changes(
    rows: list[tuple[int, int, int]],
) -> None:
    order_lines = [line(f"S{i}", q, p) for i, (q, p, _) in enumerate(rows)]
    wanted = [{"sku": f"S{i}", "new_qty": n} for i, (_, _, n) in enumerate(rows)]
    got = facts(CHANGE, t=tool(lines=order_lines), b=change(wanted))
    assert got["value_delta"] == Money(
        amount_minor=sum((n - q) * p for q, p, n in rows), currency="EUR"
    )
    assert _no_float(got)
