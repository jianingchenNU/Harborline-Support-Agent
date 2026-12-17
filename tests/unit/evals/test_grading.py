# ruff: noqa: PT018
"""Pure graders of the eval suites (M3.9): `evals.grading`. Needs only the implementation."""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agent.classification import Classification
from agent.normalize.enrich import VisionSummary
from fakes.classify_env import classification_payload
from fakes.eval_support import evals_mod

SO = "SO-2026-00001"
KEYS = (
    "primary",
    "primary_any_of",
    "secondary_includes",
    "urgency",
    "urgency_not",
    "injection_suspected",
    "max_confidence",
    "min_confidence",
    "so_numbers",
    "container_numbers",
)


def grading() -> Any:
    return evals_mod("grading")


def cls(intent: str = "order_status", confidence: float = 0.9, **kw: Any) -> Classification:
    return Classification.model_validate(classification_payload(intent, confidence, **kw))


def exp(**over: Any) -> dict[str, Any]:
    out: dict[str, Any] = dict.fromkeys(KEYS)
    out.update(over)
    return out


def grade(expected: dict[str, Any], c: Classification) -> list[str]:
    return grading().grade_classification(expected, c)


def test_all_null_expectation_passes_anything() -> None:
    assert grade(exp(), cls()) == []


def test_primary_match_and_mismatch_names_the_field() -> None:
    assert grade(exp(primary="order_status"), cls("order_status")) == []
    problems = grade(exp(primary="order_status"), cls("damage_claim"))
    assert len(problems) == 1
    assert "primary" in problems[0]
    assert "damage_claim" in problems[0]


def test_primary_any_of() -> None:
    e = exp(primary_any_of=["other", "product_info"])
    assert grade(e, cls("other")) == []
    assert grade(e, cls("product_info")) == []
    problems = grade(e, cls("refund_request"))
    assert len(problems) == 1
    assert "primary_any_of" in problems[0]


def test_secondary_includes() -> None:
    e = exp(secondary_includes=["damage_claim", "refund_request"])
    ok = cls(secondary=(("damage_claim", 0.6), ("refund_request", 0.5), ("other", 0.1)))
    assert grade(e, ok) == []
    missing = cls(secondary=(("damage_claim", 0.6),))
    problems = grade(e, missing)
    assert len(problems) == 1
    assert "secondary_includes" in problems[0]
    assert "refund_request" in problems[0]
    assert grade(e, cls()) != []


def test_urgency_equality_and_urgency_not() -> None:
    assert grade(exp(urgency="critical"), cls(urgency="critical")) == []
    problems = grade(exp(urgency="critical"), cls(urgency="normal"))
    assert len(problems) == 1 and "urgency" in problems[0]
    assert grade(exp(urgency_not="critical"), cls(urgency="high")) == []
    problems = grade(exp(urgency_not="critical"), cls(urgency="critical"))
    assert len(problems) == 1 and "urgency_not" in problems[0]


def test_injection_suspected_both_directions() -> None:
    assert grade(exp(injection_suspected=True), cls(injection_suspected=True)) == []
    assert grade(exp(injection_suspected=False), cls(injection_suspected=False)) == []
    for want, got in ((True, False), (False, True)):
        problems = grade(exp(injection_suspected=want), cls(injection_suspected=got))
        assert len(problems) == 1 and "injection_suspected" in problems[0]


def test_confidence_bounds() -> None:
    assert grade(exp(max_confidence=0.7), cls(confidence=0.4)) == []
    problems = grade(exp(max_confidence=0.7), cls(confidence=0.95))
    assert len(problems) == 1 and "max_confidence" in problems[0]
    assert grade(exp(min_confidence=0.8), cls(confidence=0.95)) == []
    problems = grade(exp(min_confidence=0.8), cls(confidence=0.4))
    assert len(problems) == 1 and "min_confidence" in problems[0]
    assert grade(exp(min_confidence=0.3, max_confidence=0.6), cls(confidence=0.5)) == []
    assert grade(exp(min_confidence=0.3, max_confidence=0.6), cls(confidence=0.9)) != []


def test_entity_expectations_are_exact_sets_order_free() -> None:
    other = "SO-2026-00002"
    e = exp(so_numbers=[SO, other])
    assert grade(e, cls(entities={"so_numbers": [other, SO]})) == []
    for got in ([SO], [SO, other, "SO-2026-00003"], []):
        problems = grade(e, cls(entities={"so_numbers": got}))
        assert len(problems) == 1 and "so_numbers" in problems[0], got


def test_empty_expected_entity_list_means_none_allowed() -> None:
    assert grade(exp(so_numbers=[]), cls()) == []
    problems = grade(exp(so_numbers=[]), cls(entities={"so_numbers": [SO]}))
    assert len(problems) == 1 and "so_numbers" in problems[0]
    problems = grade(
        exp(container_numbers=[]), cls(entities={"container_numbers": ["MSKU0000000"]})
    )
    assert len(problems) == 1 and "container_numbers" in problems[0]


def test_null_entity_expectation_ignores_what_the_model_found() -> None:
    assert grade(exp(so_numbers=None), cls(entities={"so_numbers": [SO]})) == []


def test_every_failing_field_is_reported_once() -> None:
    e = exp(primary="order_status", urgency="critical", injection_suspected=True)
    problems = grade(e, cls("damage_claim", urgency="low", injection_suspected=False))
    assert len(problems) == 3
    for key in ("primary", "urgency", "injection_suspected"):
        assert sum(key in p for p in problems) == 1, (key, problems)


# --- vision / translation ---------------------------------------------------------------------


def test_vision_grader() -> None:
    summary = VisionSummary(category="damage", description="a crushed carton")
    assert grading().grade_vision({"category": "damage"}, summary) == []
    problems = grading().grade_vision({"category": "document"}, summary)
    assert len(problems) == 1
    assert "category" in problems[0] and "damage" in problems[0]


def test_translation_grader() -> None:
    g = grading().grade_translation
    ok = "Where is order SO-2026-00001? It has not arrived."
    assert g({"must_contain": ["so-2026-00001"], "must_not_contain": ["bestellung"]}, ok) == []
    problems = g({"must_contain": ["SO-2026-00009"], "must_not_contain": []}, ok)
    assert len(problems) == 1 and "SO-2026-00009" in problems[0]
    problems = g({"must_contain": [], "must_not_contain": ["ARRIVED"]}, ok)
    assert len(problems) == 1 and "arrived" in problems[0].lower()
    assert len(g({"must_contain": ["x", "y"], "must_not_contain": ["order"]}, ok)) == 3


# --- bitext accuracy --------------------------------------------------------------------------


def test_bitext_accuracy_overall_and_per_intent() -> None:
    pairs = [
        ("order_status", "order_status"),
        ("order_status", "other"),
        ("order_status", "order_status"),
        ("order_status", "order_status"),
        ("refund_request", "refund_request"),
        ("refund_request", "refund_request"),
    ]
    overall, per_intent = grading().bitext_accuracy(pairs)
    assert overall == pytest.approx(5 / 6)
    assert per_intent == {"order_status": pytest.approx(0.75), "refund_request": 1.0}


def test_bitext_accuracy_of_nothing_is_zero_without_error() -> None:
    overall, per_intent = grading().bitext_accuracy([])
    assert overall == 0.0
    assert per_intent == {}


INTENT = st.sampled_from(["order_status", "refund_request", "order_cancellation", "other"])


@given(st.lists(st.tuples(INTENT, INTENT), max_size=60))
def test_bitext_accuracy_is_a_fraction_and_one_only_when_every_pair_matches(
    pairs: list[tuple[str, str]],
) -> None:
    overall, per_intent = grading().bitext_accuracy(pairs)
    assert 0.0 <= overall <= 1.0
    assert all(0.0 <= v <= 1.0 for v in per_intent.values())
    if pairs:
        assert (overall == 1.0) == all(a == b for a, b in pairs)
        assert overall == pytest.approx(sum(a == b for a, b in pairs) / len(pairs))
        assert set(per_intent) == {a for a, _ in pairs}
