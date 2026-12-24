"""Model router: role → chat model. The runtime has three modes (`MODEL_MODE`): `unavailable`
(default: every call is refused), `replay` (answers come from committed cassettes only) and
`live` (M5.0b, owner ruling A). `live` is opt-in: it refuses to start unless
`RUNTIME_LIVE_MODELS=true` and `RUNTIME_LEDGER_PATH` names a ledger other than the committed
eval ledger, and every call then goes through the cost ledger (price table, per-call
reservation, `live_caps`: per day, per ticket, project) under the suite `runtime`. With the
setting off no mode builds a provider client, whatever keys are configured."""

from __future__ import annotations

import secrets
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

from langchain_core.language_models import BaseChatModel

from common.errors import Unavailable

if TYPE_CHECKING:
    from agent.llm.cassette import CassetteChatModel, CassetteStore
    from agent.llm.ledger import Caps, Ledger
    from agent.llm.prices import PriceTable
    from common.config import Settings

ModelRole = Literal["fast", "reasoning"]
ROLES: tuple[ModelRole, ...] = ("fast", "reasoning")
# `(role) -> client` for the default variant, `(role, thinking_off=True) -> client` for the
# thinking-off one (`agent.llm.live.live_model_factory`).
InnerFactory = Callable[..., BaseChatModel]

# Committed files of the repository (this file is packages/agent/src/agent/llm/router.py).
# PRICES_PATH is the committed price table; the router loads `Settings.price_table_path`.
_REPO = Path(__file__).resolve().parents[5]
PRICES_PATH = _REPO / "evals" / "ledger" / "prices.yaml"
_EVAL_LEDGER = ("evals", "ledger", "ledger.jsonl")
# The committed eval ledger: a read-only baseline of the runtime ledger (owner ruling A).
EVAL_LEDGER_PATH = _REPO.joinpath(*_EVAL_LEDGER)

# Longest answer in live mode. The recordings use 1,024 (their request keys and costs stay as they
# are); a draft on a claim with two actions needs more (live trial 2026-12-24).
LIVE_MAX_TOKENS = 2048


class ModelRouter(Protocol):
    def get(self, role: ModelRole, *, thinking_off: bool = False) -> BaseChatModel:
        """The model of `role`; raises `Unavailable` when there is none. `thinking_off` asks for
        the role's model with its thinking-off form (SOP dev tuning 2: `sop_gather` only; per
        use, the role's other uses keep its default thinking)."""
        ...

    def model_id(self, role: ModelRole) -> str:
        """The model id that answers `role` (it decides what the request may carry, e.g.
        `agent.llm.capabilities.gather_tool_choice`)."""
        ...


def _default_model_ids() -> dict[ModelRole, str]:
    """The Settings defaults of the two roles (read from the field defaults: no environment)."""
    from common.config import Settings

    fields = Settings.model_fields
    return {
        "fast": str(fields["model_fast"].default),
        "reasoning": str(fields["model_reasoning"].default),
    }


class StaticModelRouter:
    """One model per role, whatever `thinking_off` (a test or a fake decides itself). Model
    ids default to the Settings defaults (fast claude-haiku-5-5, reasoning claude-sonnet-5-5)."""

    def __init__(
        self, models: Mapping[str, BaseChatModel], model_ids: Mapping[str, str] | None = None
    ) -> None:
        self._models = dict(models)
        self._model_ids: dict[str, str] = {**_default_model_ids(), **dict(model_ids or {})}

    def get(self, role: ModelRole, *, thinking_off: bool = False) -> BaseChatModel:
        try:
            return self._models[role]
        except KeyError:
            raise Unavailable(f"no model bound for role {role!r}") from None

    def model_id(self, role: ModelRole) -> str:
        try:
            return self._model_ids[role]
        except KeyError:
            raise Unavailable(f"no model id for role {role!r}") from None


class VariantModelRouter:
    """A model per (role, thinking_off): the default variant of each role is built at once, a
    thinking-off variant on first use (then kept), so a gather call never shares a client with
    another use of the role. `build(role, thinking_off)` raising (e.g. `UnknownModelCapabilities`)
    raises out of `get`, where the graph's failure path takes it."""

    def __init__(
        self,
        build: Callable[[ModelRole, bool], BaseChatModel],
        model_ids: Mapping[ModelRole, str],
    ) -> None:
        self._build = build
        self._model_ids: dict[ModelRole, str] = dict(model_ids)
        self._models: dict[tuple[ModelRole, bool], BaseChatModel] = {
            (role, False): build(role, False) for role in ROLES
        }

    def get(self, role: ModelRole, *, thinking_off: bool = False) -> BaseChatModel:
        if role not in ROLES:
            raise Unavailable(f"no model bound for role {role!r}")
        key = (role, thinking_off)
        model = self._models.get(key)
        if model is None:
            model = self._models[key] = self._build(role, thinking_off)
        return model

    def model_id(self, role: ModelRole) -> str:
        try:
            return self._model_ids[role]
        except KeyError:
            raise Unavailable(f"no model id for role {role!r}") from None

    def built(self) -> list[BaseChatModel]:
        """Every model built so far (M6.4: the demo recorder reads their cassette misses)."""
        return list(self._models.values())


class UnavailableModelRouter:
    """No model at all: every model-dependent step takes its failure path (constitution VIII)."""

    def get(self, role: ModelRole, *, thinking_off: bool = False) -> BaseChatModel:
        raise Unavailable(f"no model bound for role {role!r} (MODEL_MODE=unavailable)")

    def model_id(self, role: ModelRole) -> str:
        raise Unavailable(f"no model bound for role {role!r} (MODEL_MODE=unavailable)")


def _is_eval_ledger(path: Path) -> bool:
    resolved = path.resolve()
    return resolved == EVAL_LEDGER_PATH or resolved.parts[-3:] == _EVAL_LEDGER


def _build_live_router(
    settings: Settings,
    *,
    inner_factory: InnerFactory | None,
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
    from agent.llm.ledger import CURRENT_PHASE, Ledger, live_caps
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
    # the image has no repository: there the committed file is a read-only mount
    eval_ledger = settings.eval_ledger_path or EVAL_LEDGER_PATH
    if not eval_ledger.is_file():
        raise RuntimeError(f"MODEL_MODE=live needs the committed eval ledger {eval_ledger}")
    if inner_factory is None:
        from agent.llm.live import live_model_factory

        inner_factory = live_model_factory(settings, max_tokens=LIVE_MAX_TOKENS)
    ledger = Ledger(
        ledger_path,
        prices,
        phase=CURRENT_PHASE,
        run_id=f"{RUNTIME_SUITE}-{utcnow():%Y%m%dT%H%M%SZ}-{secrets.token_hex(3)}",
        caps=caps if caps is not None else live_caps(settings.budget_micro_usd_per_ticket),
        baseline=(eval_ledger,),  # shares the project cap; never written
    )
    model_ids: dict[ModelRole, str] = {
        "fast": settings.model_fast,
        "reasoning": settings.model_reasoning,
    }
    factory = inner_factory

    def build(role: ModelRole, thinking_off: bool) -> BaseChatModel:
        # The default variant is built as before (`inner_factory(role)`); only a thinking-off
        # variant passes the flag, so a factory of one argument keeps working for the default.
        inner = factory(role, thinking_off=True) if thinking_off else factory(role)
        return MeteredChatModel(model_ids[role], inner, ledger, max_tokens=LIVE_MAX_TOKENS)

    return VariantModelRouter(build, model_ids)


def build_runtime_router(
    settings: Settings,
    *,
    cassette_root: Path,
    inner_factory: InnerFactory | None = None,
    caps: Caps | None = None,
    prices: PriceTable | None = None,
) -> ModelRouter:
    """The router of a running service. `replay` binds replay-only cassette models (no inner
    model, whatever keys are configured) and refuses to start without the cassette directory.
    `live` (only with RUNTIME_LIVE_MODELS=true) binds ledger-metered real models;
    `inner_factory`, `caps` and `prices` default to the live client, `live_caps` and the price table
    at PRICE_TABLE_PATH (default the committed evals/ledger/prices.yaml; tests pass fakes)."""
    if settings.model_mode == "unavailable":
        return UnavailableModelRouter()
    if settings.model_mode == "live":
        return _build_live_router(settings, inner_factory=inner_factory, caps=caps, prices=prices)
    from agent.llm.cassette import CassetteStore

    if not cassette_root.is_dir():
        raise RuntimeError(
            f"MODEL_MODE=replay needs the cassette directory {cassette_root} (CASSETTE_DIR); "
            "it does not exist"
        )
    model_ids: dict[str, str] = {
        "fast": settings.model_fast,
        "reasoning": settings.model_reasoning,
    }
    return cassette_router(CassetteStore(cassette_root), mode="replay", model_ids=model_ids)


def cassette_router(
    store: CassetteStore,
    *,
    mode: Literal["replay", "record"],
    model_ids: Mapping[str, str],
    inners: Mapping[str, BaseChatModel] | None = None,
    ledger: Ledger | None = None,
    thinking_off_inner: Callable[[ModelRole], BaseChatModel] | None = None,
) -> ModelRouter:
    """The cassette router of a running service (`build_runtime_router`, MODEL_MODE=replay) and of
    the demo recorder (M6.4, `evals.demo.record`), one construction for both so a request recorded
    on the host is the request the container replays. `record` needs `inners[role]` (the role's
    client) and `ledger` (meters every call); `thinking_off_inner(role)` builds the client of the
    thinking-off variant where that is another request (`thinking_off_variant`)."""
    from agent.llm.cassette import CassetteChatModel

    ids: dict[ModelRole, str] = {role: model_ids[role] for role in ROLES}
    plain: dict[ModelRole, CassetteChatModel] = {
        role: CassetteChatModel(
            ids[role],
            store,
            mode=mode,
            inner=inners[role] if mode == "record" and inners is not None else None,
            ledger=ledger if mode == "record" else None,
        )
        for role in ROLES
    }

    def build(role: ModelRole, thinking_off: bool) -> BaseChatModel:
        # VariantModelRouter builds each variant once and keeps it
        if not thinking_off:
            return plain[role]
        if thinking_off_inner is None:
            return thinking_off_variant(plain[role], role)
        make = thinking_off_inner
        return thinking_off_variant(plain[role], role, inner=lambda: make(role))

    return VariantModelRouter(build, ids)


def thinking_off_variant(
    model: CassetteChatModel,
    role: ModelRole,
    *,
    inner: Callable[[], BaseChatModel] | None = None,
) -> CassetteChatModel:
    """The cassette model of `role` for its thinking-off requests (`sop_gather`). A request
    whose `thinking` field equals the role's default is the same request: `model` itself (same
    key, same client). One whose field differs (claude-sonnet-5-5: "between_tools" against no
    field) is another request: a model on the same store, mode and ledger whose key covers the
    field, so an answer recorded with one form never replays for the other; `inner()` builds its
    client in record mode (with the thinking-off form), only when such a model is made.
    `UnknownModelCapabilities` for a model id without a known thinking-off form."""
    from agent.llm.cassette import CassetteChatModel
    from agent.llm.live import default_thinking, request_thinking

    thinking = request_thinking(role, model.model_id, thinking_off=True)
    if thinking == default_thinking(role):
        return model
    return CassetteChatModel(
        model.model_id,
        model.store,
        mode=model.mode,
        inner=inner() if inner is not None and model.mode == "record" else None,
        ledger=model.ledger,
        max_tokens=model.max_tokens,
        thinking=thinking,
    )


__all__ = [
    "EVAL_LEDGER_PATH",
    "PRICES_PATH",
    "ROLES",
    "InnerFactory",
    "ModelRole",
    "ModelRouter",
    "StaticModelRouter",
    "UnavailableModelRouter",
    "VariantModelRouter",
    "build_runtime_router",
    "cassette_router",
    "thinking_off_variant",
]
