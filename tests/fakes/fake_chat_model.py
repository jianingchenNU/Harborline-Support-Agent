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

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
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

from fakes.per_object import PerObject

M = TypeVar("M", bound=BaseModel)

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "llm"

# M6.1: every `with_structured_output(schema, **kwargs)` request, per model instance (`PerObject`):
# `{"schema": <the schema's name>, **kwargs}`, so a test can pin HOW a call site asked for the
# structured output (the drafter: `method="json_schema"`, reasoning role).
STRUCTURED_REQUESTS: PerObject[list[dict[str, Any]]] = PerObject()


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


_STRUCTURED_KEY = "fake_structured"


def _to_message(resp: FakeResponse) -> AIMessage:
    content = resp.raw if resp.raw is not None else resp.content
    tool_calls = [
        ToolCall(name=c["name"], args=c.get("args", {}), id=c.get("id"), type="tool_call")
        for c in resp.tool_calls
    ]
    usage: UsageMetadata | None = None
    if resp.usage is not None:
        i, o = resp.usage.get("input_tokens", 0), resp.usage.get("output_tokens", 0)
        usage = UsageMetadata(input_tokens=i, output_tokens=o, total_tokens=i + o)
    extra: dict[str, Any] = {}
    if resp.structured is not None:
        extra[_STRUCTURED_KEY] = resp.structured
    return AIMessage(
        content=content, tool_calls=tool_calls, usage_metadata=usage, additional_kwargs=extra
    )


def _parse_structured[M: BaseModel](msg: BaseMessage, schema: type[M]) -> M:
    """Parse like a provider would: recorded dict, else a tool call named after the schema
    (how real providers return structured output), else the content as JSON."""
    try:
        if _STRUCTURED_KEY in msg.additional_kwargs:
            return schema.model_validate(msg.additional_kwargs[_STRUCTURED_KEY])
        if isinstance(msg, AIMessage):
            for call in msg.tool_calls:
                if call["name"] == schema.__name__:
                    return schema.model_validate(call["args"])
        text = msg.content if isinstance(msg.content, str) else json.dumps(msg.content)
        return schema.model_validate(json.loads(text))
    except (json.JSONDecodeError, PydanticValidationError) as exc:
        raise OutputParserException(f"invalid structured output: {exc}") from exc


def _tool_name(t: dict[str, Any] | type | Callable[..., Any] | BaseTool) -> str:
    if isinstance(t, BaseTool):
        return t.name
    return str(convert_to_openai_tool(t)["function"]["name"])


def _structured_runnable[M: BaseModel](
    model: Runnable[LanguageModelInput, BaseMessage], schema: type[M], include_raw: bool
) -> Runnable[LanguageModelInput, Any]:
    def finish(msg: BaseMessage) -> Any:
        if not include_raw:
            return _parse_structured(msg, schema)
        try:
            return {"raw": msg, "parsed": _parse_structured(msg, schema), "parsing_error": None}
        except OutputParserException as exc:
            return {"raw": msg, "parsed": None, "parsing_error": exc}

    def run(value: LanguageModelInput) -> Any:
        return finish(model.invoke(value))

    async def arun(value: LanguageModelInput) -> Any:
        return finish(await model.ainvoke(value))

    return RunnableLambda(run, afunc=arun)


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

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        # Same queue as the sync path, on the event loop (no thread executor).
        return self._generate(messages, stop=stop, **kwargs)

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[LanguageModelInput, AIMessage]:
        """Record the bound tool names and return this same instance.

        Deliberate: an agent loop uses the tool-bound and unbound views of one model, and
        replay must consume one shared response queue. A later bind_tools overwrites
        `bound_tool_names`. The fake does not check that replayed tool calls name a bound
        tool; enforce allowlists at the tool layer and test them there.
        """
        self.bound_tool_names = [_tool_name(t) for t in tools]
        return self

    def with_structured_output(  # type: ignore[override]  # pyright: ignore[reportIncompatibleMethodOverride]
        self, schema: type[M], *, include_raw: bool = False, **kwargs: Any
    ) -> Runnable[LanguageModelInput, M]:
        STRUCTURED_REQUESTS.setdefault(self, list).append(
            {"schema": getattr(schema, "__name__", str(schema)), **kwargs}
        )
        if getattr(schema, "__name__", "") == "GuardVerdict":
            # M6.2b: the output guard's Haiku call is answered by `fakes.m62b_env` (scripted,
            # default "pass"); it never touches this model's recorded queue or `calls`
            from fakes import m62b_env

            return m62b_env.guard_runnable(self, schema, include_raw)
        return _structured_runnable(self, schema, include_raw)


def _record_message(msg: BaseMessage) -> FakeResponse:
    if not isinstance(msg, AIMessage):
        raise TypeError(f"expected AIMessage, got {type(msg).__name__}")
    usage = None
    if msg.usage_metadata is not None:
        usage = {
            "input_tokens": msg.usage_metadata["input_tokens"],
            "output_tokens": msg.usage_metadata["output_tokens"],
        }
    return FakeResponse(
        content=msg.content if isinstance(msg.content, str) else json.dumps(msg.content),
        tool_calls=[
            {"name": c["name"], "args": c["args"], "id": c.get("id")} for c in msg.tool_calls
        ],
        usage=usage,
    )


def _record_structured(out: dict[str, Any]) -> FakeResponse:
    parsed = out.get("parsed")
    if isinstance(parsed, BaseModel) and out.get("parsing_error") is None:
        return FakeResponse(structured=parsed.model_dump(mode="json"))
    raw = out.get("raw")
    text = ""
    if isinstance(raw, BaseMessage):
        if isinstance(raw.content, str) and raw.content:
            text = raw.content
        elif isinstance(raw, AIMessage) and raw.tool_calls:
            text = json.dumps(
                [{"name": c["name"], "args": c["args"], "id": c.get("id")} for c in raw.tool_calls]
            )
    return FakeResponse(raw=text)


class RecordingChatModel:
    """Delegates to a real model (in @live runs) and records outputs as FakeResponses.

    Covers plain calls, tool-bound models (`bind_tools`) and structured output
    (`with_structured_output`), sync and async; `save()` writes a fixture that
    `FakeChatModel.from_fixture` replays identically.

    Not recorded: provider exceptions (write `error: unavailable|rate_limited` fixtures by
    hand), `invalid_tool_calls` and `response_metadata`. A structured call that failed via a
    tool call is recorded as `raw` JSON text, so it replays as the same OutputParserException
    but with a text body instead of tool_calls.
    """

    def __init__(
        self, inner: Any, recorded: list[FakeResponse] | None = None
    ) -> None:  # inner: BaseChatModel or a tool-bound Runnable
        self.inner = inner
        self.recorded: list[FakeResponse] = recorded if recorded is not None else []

    def invoke(self, messages: LanguageModelInput, **kwargs: Any) -> AIMessage:
        msg = self.inner.invoke(messages, **kwargs)
        self.recorded.append(_record_message(msg))
        return msg

    async def ainvoke(self, messages: LanguageModelInput, **kwargs: Any) -> AIMessage:
        msg = await self.inner.ainvoke(messages, **kwargs)
        self.recorded.append(_record_message(msg))
        return msg

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> RecordingChatModel:
        return RecordingChatModel(self.inner.bind_tools(tools, **kwargs), recorded=self.recorded)

    def with_structured_output(
        self, schema: type[M], *, include_raw: bool = False, **kwargs: Any
    ) -> Runnable[LanguageModelInput, Any]:
        # Always ask the inner model for the raw message so failures can be recorded too.
        inner_runnable = self.inner.with_structured_output(schema, include_raw=True, **kwargs)

        def finish(out: dict[str, Any]) -> Any:
            self.recorded.append(_record_structured(out))
            if include_raw:
                return out
            parsed = out.get("parsed")
            if out.get("parsing_error") is not None or not isinstance(parsed, schema):
                error = out.get("parsing_error")
                raise OutputParserException(f"invalid structured output: {error}")
            return parsed

        def run(value: LanguageModelInput) -> Any:
            return finish(inner_runnable.invoke(value))

        async def arun(value: LanguageModelInput) -> Any:
            return finish(await inner_runnable.ainvoke(value))

        return RunnableLambda(run, afunc=arun)

    def save(self, path: Path) -> None:
        payload = {"responses": [r.model_dump(exclude_defaults=True) for r in self.recorded]}
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
