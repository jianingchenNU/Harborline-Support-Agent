"""`common.tickets.priority` (owner ruling 3, 2026-12-17): the model proposes an urgency, code sets
`tickets.priority`. The urgency values come from contracts/agent-state.md
(`low | normal | high | critical`); the same four words are the priority values, so the mapping
is the identity. A priority only ever goes up (ruling 4)."""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

URGENCIES = ["low", "normal", "high", "critical"]  # contracts/agent-state.md, in order


def _mod() -> Any:
    return importlib.import_module("common.tickets.priority")


def test_every_urgency_of_the_contract_maps_to_the_same_word() -> None:
    mapping = _mod().PRIORITY_BY_URGENCY
    assert set(mapping) == set(URGENCIES)
    assert dict(mapping) == {u: u for u in URGENCIES}


def test_the_rank_is_a_total_order_low_normal_high_critical() -> None:
    ranks = [_mod().priority_rank(p) for p in URGENCIES]
    assert ranks == sorted(ranks)
    assert len(set(ranks)) == 4


def test_an_unknown_priority_has_no_rank() -> None:
    with pytest.raises((KeyError, ValueError)):
        _mod().priority_rank("urgent")


def test_no_current_priority_takes_the_proposed_one() -> None:
    for p in URGENCIES:
        assert _mod().raise_priority(None, p) == p


@pytest.mark.parametrize(
    ("current", "proposed", "expected"),
    [
        ("low", "high", "high"),
        ("normal", "critical", "critical"),
        ("high", "low", "high"),
        ("critical", "normal", "critical"),
        ("normal", "normal", "normal"),
    ],
)
def test_raise_priority_examples(current: str, proposed: str, expected: str) -> None:
    assert _mod().raise_priority(current, proposed) == expected


@given(st.sampled_from(URGENCIES), st.sampled_from(URGENCIES))
def test_raise_priority_returns_the_one_of_the_higher_rank(current: str, proposed: str) -> None:
    mod = _mod()
    result = mod.raise_priority(current, proposed)
    assert mod.priority_rank(result) == max(mod.priority_rank(current), mod.priority_rank(proposed))
    assert mod.priority_rank(result) >= mod.priority_rank(current)  # never lowered
    assert result in (current, proposed)


@given(st.sampled_from(URGENCIES), st.sampled_from(URGENCIES), st.sampled_from(URGENCIES))
def test_raise_priority_is_associative_commutative_and_idempotent(a: str, b: str, c: str) -> None:
    raise_ = _mod().raise_priority
    assert raise_(a, b) == raise_(b, a)
    assert raise_(raise_(a, b), c) == raise_(a, raise_(b, c))
    assert raise_(a, a) == a
