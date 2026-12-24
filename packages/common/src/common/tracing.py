"""Traces of the worker's work (M8.2, owner 2026-12-24): one trace per message, whose id is the
message's own id, so an approval days later continues the same trace.

No text of a person leaves through a trace. Nothing but the fields of `ALLOWED` is exported;
`allowed_only` drops every other attribute, every event (an exception's message may quote a mail)
and the status text of a span. Off by default: then every span here is a no-op and no event stores
a trace id. The exporter runs in its own thread, so no run waits for it."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator
from opentelemetry.trace import Span, Status, Tracer
from opentelemetry.util.types import AttributeValue

OUTCOME = "harborline.outcome"
STEP, TOOL = "harborline.step", "harborline.tool"
KIND = "langfuse.observation.type"
MODEL, COST = "gen_ai.request.model", "langfuse.observation.cost_details"
TOKENS_IN, TOKENS_OUT = "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens"
ALLOWED: frozenset[str] = frozenset(
    {
        "langfuse.trace.name",
        "ticket.id",
        "session.id",  # the ticket again: Langfuse groups its messages
        "langfuse.trace.metadata.ticket_id",
        "langfuse.trace.metadata.message_id",
        KIND, STEP, TOOL, OUTCOME, MODEL, TOKENS_IN, TOKENS_OUT, COST,
        "gen_ai.operation.name",
        "retrieval.status", "retrieval.reason", "retrieval.error", "retrieval.hits",
        "retrieval.candidates", "retrieval.count", "retrieval.k", "retrieval.rrf_k",
        "retrieval.top_score", "retrieval.threshold",
        "retrieval.embedding_model", "retrieval.rerank_model",
    }
)  # fmt: skip
MAX_CHARS = 200

_message: ContextVar[UUID | None] = ContextVar("traced_message", default=None)
_provider: TracerProvider | None = None


class MessageTraceIds(RandomIdGenerator):
    def generate_trace_id(self) -> int:
        message_id = _message.get()
        return super().generate_trace_id() if message_id is None else message_id.int


def allowed_only(span: ReadableSpan) -> ReadableSpan:
    """The redactor of `common.telemetry`: what may leave the process."""
    kept = {
        k: v[:MAX_CHARS] if isinstance(v, str) else v
        for k, v in (span.attributes or {}).items()
        if k in ALLOWED and isinstance(v, (str, bool, int, float))
    }
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=kept,
        kind=span.kind,
        status=Status(span.status.status_code),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


def use(provider: TracerProvider | None) -> None:
    """Trace with this provider; None: off again. It is never the process-wide one: the MCP client
    would add spans of its own and send trace headers with every tool call."""
    global _provider
    _provider = provider


def tracer(name: str) -> Tracer:
    """Ours while tracing is on, else the process-wide one (none, unless a test sets it)."""
    return trace.get_tracer(name) if _provider is None else _provider.get_tracer(name)


def current_trace_id() -> str | None:
    """Of the message being worked on, for its audit events; None while tracing is off."""
    message_id = _message.get()
    return None if message_id is None else message_id.hex


@contextmanager
def message_trace(ticket_id: UUID, message_id: UUID, name: str) -> Generator[None]:
    """One piece of work on a message: a top span in the message's trace."""
    if _provider is None:
        yield
        return
    token = _message.set(message_id)
    fields: dict[str, AttributeValue] = {
        "langfuse.trace.name": "message",
        "ticket.id": str(ticket_id),
        "session.id": str(ticket_id),
        "langfuse.trace.metadata.ticket_id": str(ticket_id),
        "langfuse.trace.metadata.message_id": str(message_id),
    }
    try:
        with _span(name, fields, context=Context()):
            yield
    finally:
        _message.reset(token)


@contextmanager
def _span(
    name: str, attributes: dict[str, AttributeValue], *, context: Context | None = None
) -> Generator[Span]:
    with tracer("harborline").start_as_current_span(
        name,
        context=context,
        attributes=attributes,
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except BaseException as err:
            kind = type(err).__name__
            span.set_attribute(OUTCOME, "waiting" if kind == "GraphInterrupt" else kind)
            raise


@contextmanager
def step(name: str) -> Generator[None]:
    with _span(f"step {name}", {STEP: name}):
        yield


@contextmanager
def tool_call(name: str) -> Generator[Span]:
    with _span(f"tool {name}", {KIND: "tool", TOOL: name}) as span:
        yield span


@contextmanager
def model_call(model: str) -> Generator[None]:
    fields: dict[str, AttributeValue] = {
        KIND: "generation",
        "gen_ai.operation.name": "chat",
        MODEL: model,
    }
    with _span(f"model {model}", fields):
        yield


def model_used(*, input_tokens: int, output_tokens: int, cost_micro_usd: int) -> None:
    """What the model call of the current span used."""
    span = trace.get_current_span()
    span.set_attribute(TOKENS_IN, input_tokens)
    span.set_attribute(TOKENS_OUT, output_tokens)
    span.set_attribute(COST, f'{{"total": {cost_micro_usd / 1_000_000:.6f}}}')


__all__ = [
    "ALLOWED",
    "MessageTraceIds",
    "allowed_only",
    "current_trace_id",
    "message_trace",
    "model_call",
    "model_used",
    "step",
    "tool_call",
    "tracer",
    "use",
]
