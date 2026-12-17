"""Static intent → SOP map kept as data (`intent_map.yaml`, transcribed from spec §5).

FR-SOP-01: each intent maps to exactly one SOP id. The map names the SOP and its maximum risk
tier (R0..R4 as 0..4); the SOPs themselves arrive in M5.2, which checks every id here against
the SOP registry. The file is validated when it is loaded: unknown keys, a tier outside 0..4 or
one SOP id used for two intents is a `PolicyError`.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, ValidationError

from policy._yaml import as_mapping, read_yaml, reject_unknown_keys
from policy.errors import PolicyError

INTENT_MAP_FILE = Path(__file__).resolve().parent / "intent_map.yaml"
_TOP_KEYS = frozenset({"version", "intents"})


class IntentRoute(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sop_id: StrictStr = Field(min_length=1)
    risk_tier: StrictInt = Field(ge=0, le=4)


def read_intent_map(path: Path) -> dict[str, IntentRoute]:
    """Parse and validate one intent map file."""
    name = path.name
    data, _ = read_yaml(path)
    top = as_mapping(data, name)
    reject_unknown_keys(top, _TOP_KEYS, name)
    routes: dict[str, IntentRoute] = {}
    seen: dict[str, str] = {}  # sop_id -> intent
    for intent, node in as_mapping(top.get("intents"), f"{name}: intents").items():
        try:
            route = IntentRoute.model_validate(node)
        except ValidationError as exc:
            raise PolicyError(f"{name}: intent {intent!r}: {exc}") from None
        if route.sop_id in seen:
            raise PolicyError(
                f"{name}: SOP {route.sop_id} is mapped by {seen[route.sop_id]!r} and {intent!r}"
            )
        seen[route.sop_id] = intent
        routes[intent] = route
    if not routes:
        raise PolicyError(f"{name}: no intents")
    return routes


@cache
def _shipped() -> tuple[tuple[str, IntentRoute], ...]:
    return tuple(read_intent_map(INTENT_MAP_FILE).items())


def load_intent_map() -> dict[str, IntentRoute]:
    """The shipped map, intent id → route (a new dict per call; the routes are frozen)."""
    return dict(_shipped())


__all__ = ["INTENT_MAP_FILE", "IntentRoute", "load_intent_map", "read_intent_map"]
