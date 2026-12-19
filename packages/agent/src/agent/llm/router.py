"""Model router: role → chat model. The runtime has three modes (`MODEL_MODE`): `unavailable`
(default: every call is refused), `replay` (answers come from committed cassettes only) and
`live` (M5.0b, owner ruling A). `live` is opt-in: it refuses to start unless
`RUNTIME_LIVE_MODELS=true` and `RUNTIME_LEDGER_PATH` names a ledger other than the committed
eval ledger, and every call then goes through the cost ledger (price table, per-call
reservation, run/phase/project caps) under the suite `runtime`. With the setting off no mode
builds a provider client, whatever keys are configured."""

from __future__ import annotations

import secrets
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

from langchain_core.language_models import BaseChatModel

from common.errors import Unavailable

if TYPE_CHECKING:
    from agent.llm.ledger import Caps
    from agent.llm.prices import PriceTable
    from common.config import Settings

ModelRole = Literal["fast", "reasoning"]
ROLES: tuple[ModelRole, ...] = ("fast", "reasoning")

# Committed files of the repository (this file is packages/agent/src/agent/llm/router.py).
# PRICES_PATH is the committed price table; the router loads `Settings.price_table_path`.
_REPO = Path(__file__).resolve().parents[5]
PRICES_PATH = _REPO / "evals" / "ledger" / "prices.yaml"
_EVAL_LEDGER = ("evals", "ledger", "ledger.jsonl")
# The committed eval ledger: a read-only baseline of the runtime ledger (owner ruling A).
EVAL_LEDGER_PATH = _REPO.joinpath(*_EVAL_LEDGER)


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


def _is_eval_ledger(path: Path) -> bool:
    resolved = path.resolve()
    return resolved == EVAL_LEDGER_PATH or resolved.parts[-3:] == _EVAL_LEDGER


def _build_live_router(
    settings: Settings,
    *,
    inner_factory: Callable[[ModelRole], BaseChatModel] | None,
    caps: Caps | None,
    prices: PriceTable | None,
) -> ModelRouter:
    """Refuse to start unless opted in and given a runtime ledger; then wrap every role in a
    `MeteredChatModel` on one ledger (phase `CURRENT_PHASE`, one run id per router)."""
    if not settings.runtime_live_models:
        raise RuntimeError(
            "MODEL_MODE=live needs RUNTIME_LIVE_MODELS=true (explicit opt-in to real model "
            "calls, default off); refusing to start"
        )
    ledger_path = settings.runtime_ledger_path
    if ledger_path is None:
        raise RuntimeError(
            "MODEL_MODE=live needs RUNTIME_LEDGER_PATH (the runtime cost ledger file); "
            "refusing to start"
        )
    if _is_eval_ledger(ledger_path):
        raise RuntimeError(
            "RUNTIME_LEDGER_PATH must not be the committed eval ledger "
            "evals/ledger/ledger.jsonl; refusing to start"
        )
    from agent.llm.cassette import DEFAULT_MAX_TOKENS
    from agent.llm.ledger import CURRENT_PHASE, Ledger
    from agent.llm.metered import RUNTIME_SUITE, MeteredChatModel
    from agent.llm.prices import PriceTable
    from common.time import utcnow

    if prices is None:
        price_table = settings.price_table_path
        if not price_table.is_file():
            raise RuntimeError(
                f"MODEL_MODE=live needs the price table {price_table} (PRICE_TABLE_PATH)"
            )
        prices = PriceTable.load(price_table)
    if not EVAL_LEDGER_PATH.is_file():
        raise RuntimeError(f"MODEL_MODE=live needs the committed eval ledger {EVAL_LEDGER_PATH}")
    if inner_factory is None:
        from agent.llm.live import live_model_factory

        inner_factory = live_model_factory(settings, max_tokens=DEFAULT_MAX_TOKENS)
    ledger = Ledger(
        ledger_path,
        prices,
        phase=CURRENT_PHASE,
        run_id=f"{RUNTIME_SUITE}-{utcnow():%Y%m%dT%H%M%SZ}-{secrets.token_hex(3)}",
        caps=caps,
        baseline=(EVAL_LEDGER_PATH,),  # shares the phase and project caps; never written
    )
    model_ids: dict[ModelRole, str] = {
        "fast": settings.model_fast,
        "reasoning": settings.model_reasoning,
    }
    return StaticModelRouter(
        {
            role: MeteredChatModel(
                model_ids[role], inner_factory(role), ledger, max_tokens=DEFAULT_MAX_TOKENS
            )
            for role in ROLES
        }
    )


def build_runtime_router(
    settings: Settings,
    *,
    cassette_root: Path,
    inner_factory: Callable[[ModelRole], BaseChatModel] | None = None,
    caps: Caps | None = None,
    prices: PriceTable | None = None,
) -> ModelRouter:
    """The router of a running service. `replay` binds replay-only cassette models (no inner
    model, whatever keys are configured) and refuses to start without the cassette directory.
    `live` (only with RUNTIME_LIVE_MODELS=true) binds ledger-metered real models;
    `inner_factory`, `caps` and `prices` default to the live client, `Caps()` and the price table
    at PRICE_TABLE_PATH (default the committed evals/ledger/prices.yaml; tests pass fakes)."""
    if settings.model_mode == "unavailable":
        return UnavailableModelRouter()
    if settings.model_mode == "live":
        return _build_live_router(settings, inner_factory=inner_factory, caps=caps, prices=prices)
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
    "EVAL_LEDGER_PATH",
    "PRICES_PATH",
    "ROLES",
    "ModelRole",
    "ModelRouter",
    "StaticModelRouter",
    "UnavailableModelRouter",
    "build_runtime_router",
]
