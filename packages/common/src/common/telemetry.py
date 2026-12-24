"""OpenTelemetry bootstrap with a switchable exporter (none | console | otlp)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Literal

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.sdk.trace.id_generator import IdGenerator

Exporter = Literal["none", "console", "otlp"]

# Runs on every span before any exporter sees it. PII redaction (Constitution VII,
# risks A9; Presidio in M8.2) plugs in here.
SpanRedactor = Callable[[ReadableSpan], ReadableSpan]


def noop_redactor(span: ReadableSpan) -> ReadableSpan:
    return span


class RedactingExporter(SpanExporter):
    """Applies a SpanRedactor to each span, then delegates to the wrapped exporter."""

    def __init__(self, inner: SpanExporter, redactor: SpanRedactor) -> None:
        self._inner = inner
        self._redactor = redactor

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self._inner.export([self._redactor(s) for s in spans])

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)


def setup_telemetry(
    service_name: str,
    exporter: Exporter,
    endpoint: str | None = None,
    extra_exporters: Sequence[SpanExporter] = (),
    headers: dict[str, str] | None = None,
    redactor: SpanRedactor | None = None,
    id_generator: IdGenerator | None = None,
) -> TracerProvider:
    """Build a TracerProvider. Callers decide whether to install it globally.

    `endpoint` is the full OTLP/HTTP traces URL (e.g. Langfuse's OTel endpoint).
    """
    redact = redactor or noop_redactor
    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name}), id_generator=id_generator
    )
    if exporter == "console":
        provider.add_span_processor(
            BatchSpanProcessor(RedactingExporter(ConsoleSpanExporter(), redact))
        )
    elif exporter == "otlp":
        if not endpoint:
            raise ValueError("otlp exporter requires an endpoint")
        otlp = OTLPSpanExporter(endpoint=endpoint, headers=headers)
        provider.add_span_processor(BatchSpanProcessor(RedactingExporter(otlp, redact)))
    for extra in extra_exporters:
        provider.add_span_processor(SimpleSpanProcessor(RedactingExporter(extra, redact)))
    return provider


__all__ = ["Exporter", "RedactingExporter", "SpanRedactor", "noop_redactor", "setup_telemetry"]
