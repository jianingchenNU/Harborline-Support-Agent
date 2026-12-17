"""Model router: role → chat model. M3.2 ships the port, a static mapping (tests) and the
default that refuses every call until the real binding and the cost ledger exist (M3.7)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, Protocol

from langchain_core.language_models import BaseChatModel

from common.errors import Unavailable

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
        raise Unavailable(f"no model bound for role {role!r} (model binding arrives in M3.7)")


__all__ = ["ModelRole", "ModelRouter", "StaticModelRouter", "UnavailableModelRouter"]
