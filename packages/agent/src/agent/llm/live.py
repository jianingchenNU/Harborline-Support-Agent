"""The only module that builds a real model client (M3.7; owner decisions "budget" and D).

Two callers, both behind the cost ledger: `evals.run --record` (`make test-live`), wrapped in a
recording `CassetteChatModel`, and the runtime router in `MODEL_MODE=live`, which exists only
with `RUNTIME_LIVE_MODELS=true` (M5.0b, owner ruling A) and wraps each model in a
`MeteredChatModel` (suite `runtime`). The API key is the owner's to place (`ANTHROPIC_API_KEY`,
read through `common.config`); without it the build stops and says so.
"""

from __future__ import annotations

from typing import Any, Protocol

from langchain_core.language_models import BaseChatModel

from agent.llm.capabilities import thinking_off_param
from agent.llm.router import ModelRole
from agent.runs.lease import MODEL_CALL_TIMEOUT_S
from common.config import Settings

LIVE_TIMEOUT_SECONDS = float(MODEL_CALL_TIMEOUT_S)  # the run lease outlasts it (M5.1b)


class LiveKeyMissing(Exception):
    """`ANTHROPIC_API_KEY` is not set."""


def role_model_id(settings: Settings, role: ModelRole) -> str:
    """The configured model id of `role`."""
    return settings.model_fast if role == "fast" else settings.model_reasoning


def default_thinking(role: ModelRole) -> dict[str, str] | None:
    """The `thinking` field a role's client sends when no thinking-off form is asked for.

    Thinking (owner ruling 2, 2026-12-17): disabled for the "fast" role. Its calls are short
    structured-output tasks (classify, translate, describe) and every thinking token is billed
    as an output token. Effort is not set: the fast model accepts disabled thinking at its
    default effort. The "reasoning" role stays at the model's default (no field); thinking
    tokens count toward max_tokens, so the reservation (input estimate + max_tokens) bounds the
    cost."""
    return {"type": "disabled"} if role == "fast" else None


def request_thinking(
    role: ModelRole, model_id: str, *, thinking_off: bool
) -> dict[str, str] | None:
    """The `thinking` field of a request of `role` on `model_id`: the role's default, or with
    `thinking_off` the model's thinking-off form (SOP dev tuning 2: per use, not a change to the
    role; `UnknownModelCapabilities` for a model without a known form)."""
    return thinking_off_param(model_id) if thinking_off else default_thinking(role)


def build_live_model(
    settings: Settings, *, role: ModelRole, max_tokens: int, thinking_off: bool = False
) -> BaseChatModel:
    """The real client of `role`. With `thinking_off` its `thinking` is the configured model
    id's thinking-off form (`agent.llm.capabilities.thinking_off_param`: "between_tools" on
    claude-sonnet-5-5, where "disabled" is rejected; "disabled" on claude-haiku-5-5); an
    unknown model id raises `UnknownModelCapabilities` before any client is built."""
    model = role_model_id(settings, role)
    thinking = request_thinking(role, model, thinking_off=thinking_off)  # may refuse: first
    key = settings.anthropic_api_key
    if key is None or not key.get_secret_value():
        raise LiveKeyMissing(
            "ANTHROPIC_API_KEY is not set: the owner places it in .env; only `make test-live` "
            "and the opt-in runtime live mode (RUNTIME_LIVE_MODELS=true) use it"
        )
    from langchain_anthropic import ChatAnthropic

    # Parameter names checked against the installed langchain-anthropic 1.9.1 (2026-12-16).
    # max_retries=0: one ledger reservation covers exactly one request. No sampling parameter
    # is sent (non-default values are rejected by the API). Thinking: `request_thinking`.
    # langchain-anthropic 1.9.1 `bind_tools` drops a forced tool_choice only when thinking is
    # "enabled"/"adaptive" (chat_models.py 3202-3216): "between_tools" keeps the tool choice
    # `sop_gather` binds ("auto" on sonnet), checked against the request payload.
    params: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "api_key": key,
        "timeout": LIVE_TIMEOUT_SECONDS,
        "max_retries": 0,
    }
    if thinking is not None:
        params["thinking"] = thinking
    return ChatAnthropic(**params)


class LiveModelFactory(Protocol):
    def __call__(self, role: ModelRole, *, thinking_off: bool = False) -> BaseChatModel: ...


def live_model_factory(settings: Settings, *, max_tokens: int) -> LiveModelFactory:
    """`(role, *, thinking_off=False) -> real client` for the runtime router's live mode.
    Looks the builder up at each call, so the model it returns is always this module's."""

    def build(role: ModelRole, *, thinking_off: bool = False) -> BaseChatModel:
        return build_live_model(
            settings, role=role, max_tokens=max_tokens, thinking_off=thinking_off
        )

    return build


__all__ = [
    "LiveKeyMissing",
    "LiveModelFactory",
    "build_live_model",
    "default_thinking",
    "live_model_factory",
    "request_thinking",
    "role_model_id",
]
