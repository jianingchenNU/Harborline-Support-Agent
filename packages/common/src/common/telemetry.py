"""OpenTelemetry bootstrap with a switchable exporter (none | console | otlp)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
)

Exporter = Literal["none", "console", "otlp"]


def setup_telemetry(
    service_name: str,
    exporter: Exporter,
    endpoint: str | None = None,
    extra_exporters: Sequence[SpanExporter] = (),
    headers: dict[str, str] | None = None,
) -> TracerProvider:
    """Build a TracerProvider. Callers decide whether to install it globally.

    `endpoint` is the full OTLP/HTTP traces URL (e.g. Langfuse's OTel endpoint).
    """
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    if exporter == "console":
        provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
    elif exporter == "otlp":
        if not endpoint:
            raise ValueError("otlp exporter requires an endpoint")
        provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, headers=headers))
        )
    for extra in extra_exporters:
        provider.add_span_processor(SimpleSpanProcessor(extra))
    return provider


__all__ = ["Exporter", "setup_telemetry"]
