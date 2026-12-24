"""Ledger-metered chat model of the runtime live mode (M5.0b; owner ruling A, changelog v1.1.15).

`MeteredChatModel(model_id, inner, ledger, max_tokens=...)` makes exactly one inner call per
request, between a ledger reservation (worst case: input estimate + `max_tokens` output) and the
usage line, under the suite `runtime` (the case id is the ticket named by `calls_for_ticket`, else
the one of `case_context`, `-` outside both).
A refused reservation raises `BudgetRefused` before the inner model is called. The reservation
and settlement are the cassette module's (`reserve_call`, `settle_call`); nothing is cached and
no cassette is written. A call that fails after its reservation is closed with a ledger
`failure` line (the exception's type name only; the reserved worst case counts as spent, SOP dev
tuning 2) and the exception propagates.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableLambda
from pydantic import BaseModel, ConfigDict

from agent.llm.cassette import (
    DEFAULT_MAX_TOKENS,
    STRUCTURED_METHOD,
    acall_reserved,
    call_reserved,
    current_case,
    reserve_call,
    settle_call,
    tool_definitions,
)
from agent.llm.ledger import Ledger
from common import tracing

RUNTIME_SUITE = "runtime"

_ticket: ContextVar[str | None] = ContextVar("metered_ticket", default=None)


@contextmanager
def calls_for_ticket(ticket_id: str) -> Generator[None]:
    """The live calls inside the block count for this ticket (the cap per ticket)."""
    token = _ticket.set(ticket_id)
    try:
        yield
    finally:
        _ticket.reset(token)


class MeteredChatModel(BaseChatModel):
    model_config = ConfigDict(arbitrary_types_allowed=True, protected_namespaces=())

    model_id: str
    inner: BaseChatModel
    ledger: Ledger
    max_tokens: int = DEFAULT_MAX_TOKENS
    suite: str = RUNTIME_SUITE

    def __init__(
        self,
        model_id: str,
        inner: BaseChatModel,
        ledger: Ledger,
        *,
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ) -> None:
        fields: dict[str, Any] = {
            "model_id": model_id,
            "inner": inner,
            "ledger": ledger,
            "max_tokens": max_tokens,
        }
        super().__init__(**fields)

    @property
    def _llm_type(self) -> str:
        return "harborline-metered"

    def _reserve(
        self,
        messages: Sequence[BaseMessage],
        schema: Mapping[str, Any] | None,
        tools: Sequence[Mapping[str, Any]] | None = None,
    ) -> tuple[str, int]:
        return reserve_call(
            self.ledger,
            model=self.model_id,
            messages=messages,
            schema=schema,
            max_tokens=self.max_tokens,
            suite=self.suite,
            case_id=_ticket.get() or current_case()[1],
            tools=tools,
        )

    def _settle(self, reserved: tuple[str, int], raw: Any) -> None:
        used = settle_call(self.ledger, reserved, raw, max_tokens=self.max_tokens)
        cached = used.cache_write_tokens + used.cache_read_tokens
        tracing.model_used(
            input_tokens=used.input_tokens + cached,
            output_tokens=used.output_tokens,
            cost_micro_usd=self.ledger.prices.cost_micro_usd(
                self.model_id,
                input_tokens=used.input_tokens,
                output_tokens=used.output_tokens,
                cache_write_tokens=used.cache_write_tokens,
                cache_read_tokens=used.cache_read_tokens,
            ),
        )

    # --- plain calls ----------------------------------------------------------------------

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        reserved = self._reserve(messages, None)
        raw = call_reserved(self.ledger, reserved, lambda: self.inner.invoke(messages, stop=stop))
        self._settle(reserved, raw)
        return ChatResult(generations=[ChatGeneration(message=raw)])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        with tracing.model_call(self.model_id):
            reserved = self._reserve(messages, None)
            raw = await acall_reserved(
                self.ledger, reserved, lambda: self.inner.ainvoke(messages, stop=stop)
            )
            self._settle(reserved, raw)
        return ChatResult(generations=[ChatGeneration(message=raw)])

    # --- tools ----------------------------------------------------------------------------

    def bind_tools(  # type: ignore[override]  # pyright: ignore[reportIncompatibleMethodOverride]
        self, tools: Sequence[Any], *, tool_choice: str | None = None, **kwargs: Any
    ) -> Runnable[LanguageModelInput, AIMessage]:
        """A tool-bound view, accounted like every other call; the definitions count as
        input in the reservation."""
        definitions = tool_definitions(tools)

        def bound() -> Runnable[LanguageModelInput, Any]:
            return self.inner.bind_tools(definitions, tool_choice=tool_choice)

        def run(value: LanguageModelInput) -> AIMessage:
            messages = self._convert_input(value).to_messages()
            reserved = self._reserve(messages, None, definitions)
            raw = call_reserved(self.ledger, reserved, lambda: bound().invoke(messages))
            self._settle(reserved, raw)
            return raw

        async def arun(value: LanguageModelInput) -> AIMessage:
            messages = self._convert_input(value).to_messages()
            with tracing.model_call(self.model_id):
                reserved = self._reserve(messages, None, definitions)
                raw = await acall_reserved(self.ledger, reserved, lambda: bound().ainvoke(messages))
                self._settle(reserved, raw)
            return raw

        return RunnableLambda(run, afunc=arun)

    # --- structured output ----------------------------------------------------------------

    def with_structured_output[S: BaseModel](  # type: ignore[override]  # pyright: ignore[reportIncompatibleMethodOverride]
        self, schema: type[S], *, include_raw: bool = False, **kwargs: Any
    ) -> Runnable[LanguageModelInput, Any]:
        """Structured output for a Pydantic class; the JSON schema counts in the reservation.
        The inner call always returns the raw message (for the usage line); without
        `include_raw` a parsing error is raised after the call was booked."""
        schema_json = schema.model_json_schema()

        def inner_runnable() -> Runnable[LanguageModelInput, Any]:
            return self.inner.with_structured_output(
                schema, include_raw=True, method=STRUCTURED_METHOD
            )

        def finish(out: Any) -> Any:
            if include_raw:
                return out
            error = out.get("parsing_error")
            if error is not None:
                raise error
            return out.get("parsed")

        def run(value: LanguageModelInput) -> Any:
            messages = self._convert_input(value).to_messages()
            reserved = self._reserve(messages, schema_json)
            out = call_reserved(self.ledger, reserved, lambda: inner_runnable().invoke(messages))
            self._settle(reserved, out.get("raw"))
            return finish(out)

        async def arun(value: LanguageModelInput) -> Any:
            messages = self._convert_input(value).to_messages()
            with tracing.model_call(self.model_id):
                reserved = self._reserve(messages, schema_json)
                out = await acall_reserved(
                    self.ledger, reserved, lambda: inner_runnable().ainvoke(messages)
                )
                self._settle(reserved, out.get("raw"))
            return finish(out)

        return RunnableLambda(run, afunc=arun)


__all__ = ["RUNTIME_SUITE", "MeteredChatModel", "calls_for_ticket"]
