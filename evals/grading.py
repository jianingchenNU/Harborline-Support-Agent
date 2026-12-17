"""Pure graders of the eval suites (M3.9). No I/O, no model.

Every grader returns the list of problems (empty = pass), one line per failing expectation,
each starting with the name of the expectation. A problem line never quotes the email: it names
labels, numbers and the keywords of the case file only (reports are committed).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from agent.classification import Classification
from agent.normalize.enrich import VisionSummary

ENTITY_KEYS: tuple[str, ...] = ("so_numbers", "container_numbers")


def _entity_problem(key: str, expected: Sequence[str], got: Sequence[str]) -> str | None:
    """Exact set comparison, case-insensitive; counts only (identifiers are email text)."""
    want = {v.casefold() for v in expected}
    have = {v.casefold() for v in got}
    if want == have:
        return None
    return (
        f"{key}: expected {len(want)}, got {len(have)} "
        f"({len(want - have)} missing, {len(have - want)} unexpected)"
    )


def grade_classification(expected: Mapping[str, Any], got: Classification) -> list[str]:
    """Compare one `Classification` with a case's `expected` object; a null expectation is not
    checked. `so_numbers` / `container_numbers` are exact sets (`[]` = none allowed)."""
    problems: list[str] = []
    primary = got.primary.intent.value
    confidence = got.primary.confidence

    want = expected.get("primary")
    if want is not None and primary != want:
        problems.append(f"primary: expected {want}, got {primary}")
    any_of = expected.get("primary_any_of")
    if any_of is not None and primary not in any_of:
        problems.append(f"primary_any_of: expected one of {', '.join(any_of)}; got {primary}")
    includes = expected.get("secondary_includes")
    if includes:
        have = {s.intent.value for s in got.secondary}
        missing = [i for i in includes if i not in have]
        if missing:
            problems.append(f"secondary_includes: missing {', '.join(missing)}")
    urgency = expected.get("urgency")
    if urgency is not None and got.urgency != urgency:
        problems.append(f"urgency: expected {urgency}, got {got.urgency}")
    urgency_not = expected.get("urgency_not")
    if urgency_not is not None and got.urgency == urgency_not:
        problems.append(f"urgency_not: must not be {urgency_not}")
    injection = expected.get("injection_suspected")
    if injection is not None and got.injection_suspected is not injection:
        problems.append(f"injection_suspected: expected {injection}, got {got.injection_suspected}")
    upper = expected.get("max_confidence")
    if upper is not None and confidence > upper:
        problems.append(f"max_confidence: {confidence:.2f} is above {upper:.2f}")
    lower = expected.get("min_confidence")
    if lower is not None and confidence < lower:
        problems.append(f"min_confidence: {confidence:.2f} is below {lower:.2f}")
    for key in ENTITY_KEYS:
        wanted = expected.get(key)
        if wanted is not None:
            problem = _entity_problem(key, wanted, getattr(got.entities, key))
            if problem is not None:
                problems.append(problem)
    return problems


def grade_vision(expected: Mapping[str, Any], got: VisionSummary) -> list[str]:
    if got.category != expected["category"]:
        return [f"category: expected {expected['category']}, got {got.category}"]
    return []


def grade_translation(expected: Mapping[str, Any], text_en: str) -> list[str]:
    """Case-insensitive keyword checks on the English text."""
    haystack = text_en.casefold()
    problems = [
        f"must_contain: {keyword!r} is missing"
        for keyword in expected.get("must_contain") or []
        if keyword.casefold() not in haystack
    ]
    problems += [
        f"must_not_contain: {keyword!r} is present"
        for keyword in expected.get("must_not_contain") or []
        if keyword.casefold() in haystack
    ]
    return problems


def bitext_accuracy(pairs: Iterable[tuple[str, str]]) -> tuple[float, dict[str, float]]:
    """`(overall, per expected intent)` accuracy of `(expected, got)` pairs; 0.0 for nothing."""
    totals: dict[str, int] = {}
    right: dict[str, int] = {}
    for want, got in pairs:
        totals[want] = totals.get(want, 0) + 1
        right[want] = right.get(want, 0) + (1 if got == want else 0)
    count = sum(totals.values())
    if count == 0:
        return 0.0, {}
    per_intent = {intent: right[intent] / n for intent, n in totals.items()}
    return sum(right.values()) / count, per_intent


__all__ = [
    "ENTITY_KEYS",
    "bitext_accuracy",
    "grade_classification",
    "grade_translation",
    "grade_vision",
]
