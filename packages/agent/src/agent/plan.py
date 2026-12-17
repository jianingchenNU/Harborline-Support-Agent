"""`plan_subtasks` (FR-CLS-03): the intents of one email as subtasks in risk-descending order.

Pure function. Primary and secondary intents are taken once each (first appearance wins) and
sorted by the risk tier of their SOP, highest first; equal tiers keep the classifier's order.
Every secondary intent is kept: FR-CLS-02 names a confidence threshold for the primary only.
An intent that the map does not know is an error, never a guess.
"""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict

from agent.classification import Classification, IntentId
from policy.sops.intent_map import IntentRoute


class Subtask(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    intent: IntentId
    sop_id: str
    risk_tier: int


def plan_subtasks(
    classification: Classification, intent_map: Mapping[str, IntentRoute]
) -> list[Subtask]:
    subtasks: list[Subtask] = []
    seen: set[IntentId] = set()
    for score in (classification.primary, *classification.secondary):
        if score.intent in seen:
            continue
        seen.add(score.intent)
        route = intent_map.get(score.intent.value)
        if route is None:
            raise ValueError(f"intent {score.intent.value!r} has no SOP in the intent map")
        subtasks.append(
            Subtask(intent=score.intent, sop_id=route.sop_id, risk_tier=route.risk_tier)
        )
    subtasks.sort(key=lambda s: -s.risk_tier)  # stable: equal tiers keep the classifier's order
    return subtasks


__all__ = ["Subtask", "plan_subtasks"]
