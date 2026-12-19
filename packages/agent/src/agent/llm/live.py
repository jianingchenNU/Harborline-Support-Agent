"""The only module that builds a real model client (M3.7; owner decisions "budget" and D).

Two callers, both behind the cost ledger: `evals.run --record` (`make test-live`), wrapped in a
recording `CassetteChatModel`, and the runtime router in `MODEL_MODE=live`, which exists only
with `RUNTIME_LIVE_MODELS=true` (M5.0b, owner ruling A) and wraps each model in a
`MeteredChatModel` (suite `runtime`). The API key is the owner's to place (`ANTHROPIC_API_KEY`,
read through `common.config`); without it the build stops and says so.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langchain_core.language_models import BaseChatModel

from agent.llm.router import ModelRole
from agent.runs.lease import MODEL_CALL_TIMEOUT_S
from common.config import Settings

LIVE_TIMEOUT_SECONDS = float(MODEL_CALL_TIMEOUT_S)  # the run lease outlasts it (M5.1b)


class LiveKeyMissing(Exception):
    """`ANTHROPIC_API_KEY` is not set."""


def build_live_model(settings: Settings, *, role: ModelRole, max_tokens: int) -> BaseChatModel:
    key = settings.anthropic_api_key
    if key is None or not key.get_secret_value():
        raise LiveKeyMissing(
            "ANTHROPIC_API_KEY is not set: the owner places it in .env; only `make test-live` "
            "and the opt-in runtime live mode (RUNTIME_LIVE_MODELS=true) use it"
        )
    from langchain_anthropic import ChatAnthropic

    # Parameter names checked against the installed langchain-anthropic 1.9.1 (2026-12-16).
    # max_retries=0: one ledger reservation covers exactly one request. No sampling parameter
    # is sent (non-default values are rejected by the API).
    # Thinking (owner ruling 2, 2026-12-17): disabled for the "fast" role. Its calls are short
    # structured-output tasks (classify, translate, describe) and every thinking token is
    # billed as an output token. Effort is not set: the fast model accepts disabled thinking at
    # its default effort. The "reasoning" role stays at the model's default; thinking tokens
    # count toward max_tokens, so the reservation (input estimate + max_tokens) bounds the cost.
    model = settings.model_fast if role == "fast" else settings.model_reasoning
    params: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "api_key": key,
        "timeout": LIVE_TIMEOUT_SECONDS,
        "max_retries": 0,
    }
    if role == "fast":
        params["thinking"] = {"type": "disabled"}
    return ChatAnthropic(**params)


def live_model_factory(
    settings: Settings, *, max_tokens: int
) -> Callable[[ModelRole], BaseChatModel]:
    """`role -> real client` for the runtime router's live mode. Looks the builder up at each
    call, so the model it returns is always this module's."""

    def build(role: ModelRole) -> BaseChatModel:
        return build_live_model(settings, role=role, max_tokens=max_tokens)

    return build


__all__ = ["LiveKeyMissing", "build_live_model", "live_model_factory"]
