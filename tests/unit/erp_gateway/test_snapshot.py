"""Unit tests for the Odoo field snapshot helpers (M1.3). Pure logic."""

from __future__ import annotations

import json
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from erp_gateway.snapshot import (
    KEPT_ATTRIBUTES,
    build_snapshot,
    dump_snapshot,
    missing_fields,
    normalize_fields,
)

RAW: dict[str, dict[str, Any]] = {
    "state": {
        "type": "selection",
        "string": "Status",
        "help": "h",
        "selection": [["sale", "Sales Order"], ["cancel", "Cancelled"], ["draft", "Quotation"]],
        "required": False,
        "readonly": True,
        "store": True,
        "sortable": True,
    },
    "partner_id": {
        "type": "many2one",
        "relation": "res.partner",
        "required": True,
        "string": "Customer",
        "domain": [],
    },
    "amount": {"type": "monetary", "digits": [16, 2]},
}


def test_kept_attributes() -> None:
    assert KEPT_ATTRIBUTES == ("type", "relation", "required", "readonly", "store", "selection")


def test_normalize_filters_attributes() -> None:
    out = normalize_fields(RAW)
    assert out["partner_id"] == {"type": "many2one", "relation": "res.partner", "required": True}
    assert out["amount"] == {"type": "monetary"}
    for attrs in out.values():
        assert set(attrs) <= set(KEPT_ATTRIBUTES)


def test_normalize_selection_sorted_values_only() -> None:
    out = normalize_fields(RAW)
    assert out["state"]["selection"] == ["cancel", "draft", "sale"]
    assert out["state"]["readonly"] is True
    assert out["state"]["store"] is True


def test_normalize_sorts_fields_by_name() -> None:
    out = normalize_fields(RAW)
    assert list(out) == sorted(RAW)


def test_normalize_does_not_mutate_input() -> None:
    before = json.dumps(RAW, sort_keys=True)
    normalize_fields(RAW)
    assert json.dumps(RAW, sort_keys=True) == before


def test_normalize_empty() -> None:
    assert normalize_fields({}) == {}


def test_build_snapshot_shape_and_sorted_models() -> None:
    snap = build_snapshot("19.0", {"sale.order": RAW, "account.move": {"name": {"type": "char"}}})
    assert snap["odoo_version"] == "19.0"
    assert list(snap["models"]) == ["account.move", "sale.order"]
    assert snap["models"]["sale.order"] == normalize_fields(RAW)


def test_dump_stable_across_dict_order() -> None:
    a = build_snapshot("19.0", {"b.m": RAW, "a.m": {"x": {"type": "char"}, "y": {"type": "int"}}})
    b = build_snapshot(
        "19.0",
        {"a.m": {"y": {"type": "int"}, "x": {"type": "char"}}, "b.m": dict(reversed(RAW.items()))},
    )
    assert dump_snapshot(a) == dump_snapshot(b)


def test_dump_format() -> None:
    s = dump_snapshot({"b": 1, "a": [1]})
    assert s.endswith("\n")
    assert not s.endswith("\n\n")
    assert s == json.dumps({"b": 1, "a": [1]}, sort_keys=True, indent=2) + "\n"
    assert json.loads(s) == {"a": [1], "b": 1}


def test_missing_fields() -> None:
    snap = build_snapshot("19.0", {"sale.order": RAW})
    assert missing_fields(snap, "sale.order", ["state", "zzz", "aaa", "partner_id"]) == [
        "aaa",
        "zzz",
    ]
    assert missing_fields(snap, "sale.order", ["state"]) == []
    assert missing_fields(snap, "sale.order", []) == []


def test_missing_fields_unknown_model_returns_all_sorted() -> None:
    snap = build_snapshot("19.0", {"sale.order": RAW})
    assert missing_fields(snap, "nope.model", ["b", "a"]) == ["a", "b"]


def test_missing_fields_accepts_iterables() -> None:
    snap = build_snapshot("19.0", {"m": {"a": {"type": "char"}}})
    assert missing_fields(snap, "m", (f for f in ["a", "q"])) == ["q"]


_attr = st.fixed_dictionaries(
    {"type": st.sampled_from(["char", "integer", "selection"])},
    optional={
        "required": st.booleans(),
        "string": st.text(max_size=5),
        "selection": st.lists(st.tuples(st.text(min_size=1, max_size=4), st.text(max_size=4))),
    },
)


@given(st.dictionaries(st.text(min_size=1, max_size=6), _attr, max_size=6), st.randoms())
def test_dump_independent_of_insertion_order(fields: dict[str, dict[str, Any]], rnd: Any) -> None:
    items = list(fields.items())
    rnd.shuffle(items)
    s1 = dump_snapshot(build_snapshot("19.0", {"m": fields}))
    s2 = dump_snapshot(build_snapshot("19.0", {"m": dict(items)}))
    assert s1 == s2
