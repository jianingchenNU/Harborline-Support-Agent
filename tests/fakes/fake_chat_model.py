"""Deterministic chat model for tests (AGENTS.md: never call a real LLM in default runs).

`FakeChatModel` replays recorded responses from `tests/fixtures/llm/<name>.json`
(`{"responses": [FakeResponse, ...]}`). `RecordingChatModel` wraps a real model in `@live`
runs and writes the same format, so a live run can become a deterministic fixture.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal, TypeVar

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.messages.tool import ToolCall
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableLambda
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError

M = TypeVar("M", bound=BaseModel)

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "llm"


class FakeModelError(Exception):
    """Base for simulated provider failures."""


class FakeModelUnavailable(FakeModelError):
    """Simulated outage (e.g. HTTP 529/503)."""


class FakeRateLimited(FakeModelError):
    """Simulated HTTP 429."""


class FakeExhaustedError(AssertionError):
    """The test made more model calls than were recorded."""


class FakeResponse(BaseModel):
    content: str = ""
    tool_calls: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])
    structured: dict[str, Any] | None = None
    raw: str | None = None
    usage: dict[str, int] | None = None
    error: Literal["unavailable", "rate_limited"] | None = None


def _to_message(resp: FakeResponse) -> AIMessage:
    if resp.structured is not None:
        content = json.dumps(resp.structured)
    elif resp.raw is not None:
        content = resp.raw
    else:
        content = resp.content
    tool_calls = [
        ToolCall(name=c["name"], args=c.get("args", {}), id=c.get("id"), type="tool_call")
        for c in resp.tool_calls
    ]
    usage: UsageMetadata | None = None
    if resp.usage is not None:
        i, o = resp.usage.get("input_tokens", 0), resp.usage.get("output_tokens", 0)
        usage = UsageMetadata(input_tokens=i, output_tokens=o, total_tokens=i + o)
    return AIMessage(content=content, tool_calls=tool_calls, usage_metadata=usage)


def _tool_name(t: dict[str, Any] | type | Callable[..., Any] | BaseTool) -> str:
    if isinstance(t, BaseTool):
        return t.name
    return str(convert_to_openai_tool(t)["function"]["name"])


class FakeChatModel(BaseChatModel):
    responses: list[FakeResponse]
    calls: list[list[BaseMessage]] = Field(default_factory=list[list[BaseMessage]])
    bound_tool_names: list[str] = Field(default_factory=list[str])
    cursor: int = 0

    @classmethod
    def from_fixture(cls, name: str, fixtures_dir: Path = FIXTURES_DIR) -> FakeChatModel:
        path = fixtures_dir / f"{name}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(responses=[FakeResponse.model_validate(r) for r in data["responses"]])

    @property
    def _llm_type(self) -> str:
        return "harborline-fake"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.calls.append(list(messages))
        if self.cursor >= len(self.responses):
            raise FakeExhaustedError(
                f"no recorded response for call #{self.cursor + 1} ({len(self.responses)} recorded)"
            )
        resp = self.responses[self.cursor]
        self.cursor += 1
        if resp.error == "unavailable":
            raise FakeModelUnavailable("simulated provider outage")
        if resp.error == "rate_limited":
            raise FakeRateLimited("simulated rate limit")
        return ChatResult(generations=[ChatGeneration(message=_to_message(resp))])

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[LanguageModelInput, AIMessage]:
        self.bound_tool_names = [_tool_name(t) for t in tools]
        return self

    def with_structured_output(  # type: ignore[override]  # pyright: ignore[reportIncompatibleMethodOverride]
        self, schema: type[M], *, include_raw: bool = False, **kwargs: Any
    ) -> Runnable[LanguageModelInput, M]:
        def parse(value: LanguageModelInput) -> M:
            msg = self.invoke(value)
            text = msg.content if isinstance(msg.content, str) else json.dumps(msg.content)
            try:
                return schema.model_validate(json.loads(text))
            except (json.JSONDecodeError, PydanticValidationError) as exc:
                raise OutputParserException(f"invalid structured output: {exc}") from exc

        return RunnableLambda(parse)


class RecordingChatModel:
    """Delegates to a real model and records its outputs as FakeResponses."""

    def __init__(self, inner: BaseChatModel) -> None:
        self.inner = inner
        self.recorded: list[FakeResponse] = []

    def invoke(self, messages: LanguageModelInput, **kwargs: Any) -> AIMessage:
        msg = self.inner.invoke(messages, **kwargs)
        if not isinstance(msg, AIMessage):
            raise TypeError(f"expected AIMessage, got {type(msg).__name__}")
        usage = None
        if msg.usage_metadata is not None:
            usage = {
                "input_tokens": msg.usage_metadata["input_tokens"],
                "output_tokens": msg.usage_metadata["output_tokens"],
            }
        self.recorded.append(
            FakeResponse(
                content=msg.content if isinstance(msg.content, str) else json.dumps(msg.content),
                tool_calls=[
                    {"name": c["name"], "args": c["args"], "id": c.get("id")}
                    for c in msg.tool_calls
                ],
                usage=usage,
            )
        )
        return msg

    def save(self, path: Path) -> None:
        payload = {"responses": [r.model_dump(exclude_defaults=True) for r in self.recorded]}
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
