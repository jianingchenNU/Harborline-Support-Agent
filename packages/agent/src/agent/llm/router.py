"""Model router: role → chat model. The runtime has two modes (`MODEL_MODE`): `unavailable`
(default: every call is refused) and `replay` (answers come from committed cassettes only).
There is no live runtime mode: real models are reached only by `make test-live` (M3.7)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

from langchain_core.language_models import BaseChatModel

from common.errors import Unavailable

if TYPE_CHECKING:
    from common.config import Settings

ModelRole = Literal["fast", "reasoning"]


class ModelRouter(Protocol):
    def get(self, role: ModelRole) -> BaseChatModel:
        """The model of `role`; raises `Unavailable` when there is none."""
        ...


class StaticModelRouter:
    def __init__(self, models: Mapping[str, BaseChatModel]) -> None:
        self._models = dict(models)

    def get(self, role: ModelRole) -> BaseChatModel:
        try:
            return self._models[role]
        except KeyError:
            raise Unavailable(f"no model bound for role {role!r}") from None


class UnavailableModelRouter:
    """No model at all: every model-dependent step takes its failure path (constitution VIII)."""

    def get(self, role: ModelRole) -> BaseChatModel:
        raise Unavailable(f"no model bound for role {role!r} (MODEL_MODE=unavailable)")


def build_runtime_router(settings: Settings, *, cassette_root: Path) -> ModelRouter:
    """The router of a running service. `replay` binds replay-only cassette models (no inner
    model, whatever keys are configured) and refuses to start without the cassette directory."""
    if settings.model_mode == "unavailable":
        return UnavailableModelRouter()
    from agent.llm.cassette import CassetteChatModel, CassetteStore

    if not cassette_root.is_dir():
        raise RuntimeError(
            f"MODEL_MODE=replay needs the cassette directory {cassette_root} (CASSETTE_DIR); "
            "it does not exist"
        )
    store = CassetteStore(cassette_root)
    return StaticModelRouter(
        {
            "fast": CassetteChatModel(settings.model_fast, store, mode="replay"),
            "reasoning": CassetteChatModel(settings.model_reasoning, store, mode="replay"),
        }
    )


__all__ = [
    "ModelRole",
    "ModelRouter",
    "StaticModelRouter",
    "UnavailableModelRouter",
    "build_runtime_router",
]
