"""`agent.plan.plan_subtasks` (M3.4, FR-CLS-03): pure ordering of the intents of one email.

Primary and secondary intents become subtasks ordered by DESCENDING risk tier of their SOP
(the intent map); equal tiers keep the classifier's order (primary before secondaries);
duplicates are removed. The spec names no confidence threshold for secondary intents (FR-CLS-02
speaks only of the primary), so every secondary intent is kept. The BDD scenario "Multi-intent
email is split into ordered subtasks" is deferred to M6 (its last step needs the drafter); this
is the deterministic part, unit-tested now.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.classify_env import INTENT_IDS, classification_payload

plan: Any = importlib.import_module("agent.plan")
Classification: Any = importlib.import_module("agent.classification").Classification
intent_map: Any = importlib.import_module("policy.sops.intent_map")

MAP = intent_map.load_intent_map()


def value(x: Any) -> str:
    return str(getattr(x, "value", x))


def make(primary: str, secondary: tuple[str, ...] = (), *, conf: float = 0.9) -> Any:
    return Classification.model_validate(
        classification_payload(primary, conf, secondary=tuple((s, conf) for s in secondary))
    )


def plan_of(c: Any) -> list[Any]:
    return list(plan.plan_subtasks(c, MAP))


def intents(subtasks: list[Any]) -> list[str]:
    return [value(s.intent) for s in subtasks]


def test_the_multi_intent_example_of_feature_02_is_ordered_by_risk() -> None:
    """ "B/L copy, the ETA, and a refund for 20 broken mugs": refund R3, B/L R1, ETA R0."""
    subtasks = plan_of(make("refund_request", ("shipping_docs_request", "order_status")))
    assert intents(subtasks) == ["refund_request", "shipping_docs_request", "order_status"]
    assert [s.risk_tier for s in subtasks] == [3, 1, 0]
    assert [s.sop_id for s in subtasks] == ["SOP-REF-01", "SOP-DOC-01", "SOP-ORD-01"]


def test_a_damage_claim_primary_is_first_too() -> None:
    subtasks = plan_of(make("damage_claim", ("order_status", "shipping_docs_request")))
    assert intents(subtasks) == ["damage_claim", "shipping_docs_request", "order_status"]


def test_the_order_is_by_risk_not_by_who_is_primary() -> None:
    subtasks = plan_of(make("order_status", ("refund_request", "shipping_docs_request")))
    assert intents(subtasks) == ["refund_request", "shipping_docs_request", "order_status"]


def test_equal_tiers_keep_the_classifier_order() -> None:
    # damage_claim, shortage_wrong_item, refund_request are all R3
    subtasks = plan_of(make("shortage_wrong_item", ("refund_request", "damage_claim")))
    assert intents(subtasks) == ["shortage_wrong_item", "refund_request", "damage_claim"]
    subtasks = plan_of(make("damage_claim", ("refund_request", "shortage_wrong_item")))
    assert intents(subtasks) == ["damage_claim", "refund_request", "shortage_wrong_item"]


def test_a_single_intent_is_one_subtask_with_its_sop() -> None:
    (only,) = plan_of(make("customs_duties_inquiry"))
    assert (value(only.intent), only.sop_id, only.risk_tier) == (
        "customs_duties_inquiry",
        "SOP-KB-01",
        0,
    )


def test_duplicates_are_removed_keeping_the_first_place() -> None:
    subtasks = plan_of(
        make("order_status", ("order_status", "shipping_docs_request", "order_status"))
    )
    assert intents(subtasks) == ["shipping_docs_request", "order_status"]


def test_a_secondary_equal_to_the_primary_is_dropped() -> None:
    assert intents(plan_of(make("refund_request", ("refund_request",)))) == ["refund_request"]


def test_every_secondary_is_kept_whatever_its_confidence() -> None:
    c = Classification.model_validate(
        classification_payload(
            "order_status", 0.9, secondary=(("shipping_docs_request", 0.01), ("other", 0.0))
        )
    )
    assert intents(plan_of(c)) == ["shipping_docs_request", "order_status", "other"]


def test_the_subtasks_carry_the_sop_and_tier_of_the_map() -> None:
    c = make("refund_request", tuple(i for i in INTENT_IDS if i != "refund_request"))
    for s in plan_of(c):
        route = MAP[value(s.intent)]
        assert (s.sop_id, s.risk_tier) == (route.sop_id, route.risk_tier)


def test_every_intent_of_the_taxonomy_can_be_planned() -> None:
    for intent in INTENT_IDS:
        (only,) = plan_of(make(intent))
        assert value(only.intent) == intent


def test_the_input_is_not_modified() -> None:
    c = make("order_status", ("refund_request",))
    before = c.model_dump()
    plan_of(c)
    assert c.model_dump() == before


def test_the_subtask_is_a_plain_serialisable_record() -> None:
    (s,) = plan_of(make("order_status"))
    dumped = s.model_dump(mode="json") if hasattr(s, "model_dump") else dict(vars(s))
    assert set(dumped) == {"intent", "sop_id", "risk_tier"}
    assert dumped["intent"] == "order_status"


def test_an_unmapped_intent_is_an_error_not_a_guess() -> None:
    partial = {k: v for k, v in MAP.items() if k != "refund_request"}
    with pytest.raises((KeyError, ValueError)):
        list(plan.plan_subtasks(make("refund_request"), partial))


@settings(max_examples=200, deadline=None)
@given(
    primary=st.sampled_from(INTENT_IDS),
    secondary=st.lists(st.sampled_from(INTENT_IDS), max_size=8),
    conf=st.floats(min_value=0.0, max_value=1.0, allow_nan=False),
)
def test_property_permutation_of_the_distinct_intents_sorted_by_tier_descending_stable(
    primary: str, secondary: list[str], conf: float
) -> None:
    c = Classification.model_validate(
        classification_payload(primary, 0.9, secondary=tuple((s, conf) for s in secondary))
    )
    out = plan_of(c)
    distinct: list[str] = []
    for i in [primary, *secondary]:  # first appearance wins
        if i not in distinct:
            distinct.append(i)
    assert sorted(intents(out)) == sorted(distinct)  # a permutation of the distinct intents
    assert len(set(intents(out))) == len(out)
    tiers = [s.risk_tier for s in out]
    assert tiers == sorted(tiers, reverse=True)  # descending risk
    expected = sorted(distinct, key=lambda i: -MAP[i].risk_tier)  # Python's sort is stable
    assert intents(out) == expected
