from collections.abc import Sequence

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from common import telemetry
from common.telemetry import setup_telemetry


def test_returns_provider_with_service_name() -> None:
    p = setup_telemetry("svc-a", "none")
    assert isinstance(p, TracerProvider)
    assert p.resource.attributes["service.name"] == "svc-a"


def test_does_not_set_global() -> None:
    before = trace.get_tracer_provider()
    p = setup_telemetry("svc", "none")
    assert trace.get_tracer_provider() is before
    assert trace.get_tracer_provider() is not p


def test_extra_exporter_receives_span() -> None:
    mem = InMemorySpanExporter()
    p = setup_telemetry("svc-b", "none", extra_exporters=[mem])
    with p.get_tracer("t").start_as_current_span("x"):
        pass
    spans = mem.get_finished_spans()
    assert [s.name for s in spans] == ["x"]
    assert spans[0].resource.attributes["service.name"] == "svc-b"


def test_multiple_extra_exporters() -> None:
    a, b = InMemorySpanExporter(), InMemorySpanExporter()
    p = setup_telemetry("svc", "none", extra_exporters=(a, b))
    with p.get_tracer("t").start_as_current_span("y"):
        pass
    assert len(a.get_finished_spans()) == 1
    assert len(b.get_finished_spans()) == 1


def test_otlp_requires_endpoint() -> None:
    with pytest.raises(ValueError, match=r".*"):
        setup_telemetry("svc", "otlp")


def test_otlp_with_endpoint_builds() -> None:
    p = setup_telemetry("svc", "otlp", endpoint="http://localhost:4318")
    assert isinstance(p, TracerProvider)


def test_console_exporter_builds() -> None:
    assert isinstance(setup_telemetry("svc", "console"), TracerProvider)


# --- M0.7: redaction hook ------------------------------------------------------------------
def _with_attrs(span: ReadableSpan, attrs: dict[str, str]) -> ReadableSpan:
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=attrs,
        events=span.events,
        links=span.links,
        kind=span.kind,
        status=span.status,
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


def test_noop_redactor_returns_same_span() -> None:
    mem = InMemorySpanExporter()
    p = setup_telemetry("svc", "none", extra_exporters=[mem])
    with p.get_tracer("t").start_as_current_span("x"):
        pass
    span = mem.get_finished_spans()[0]
    assert telemetry.noop_redactor(span) is span


def test_redactor_runs_before_every_exporter() -> None:
    seen: list[str] = []

    def redact(span: ReadableSpan) -> ReadableSpan:
        seen.append(span.name)
        return _with_attrs(span, {"email": "[redacted]"})

    a, b = InMemorySpanExporter(), InMemorySpanExporter()
    p = setup_telemetry("svc", "none", extra_exporters=[a, b], redactor=redact)  # pyright: ignore[reportCallIssue]
    with p.get_tracer("t").start_as_current_span("op") as sp:
        sp.set_attribute("email", "jo@example.com")
    assert seen
    for mem in (a, b):
        (out,) = mem.get_finished_spans()
        assert out.name == "op"
        assert dict(out.attributes or {}) == {"email": "[redacted]"}


def test_default_redactor_leaves_attributes() -> None:
    mem = InMemorySpanExporter()
    p = setup_telemetry("svc", "none", extra_exporters=[mem])
    with p.get_tracer("t").start_as_current_span("op") as sp:
        sp.set_attribute("k", "v")
    assert dict(mem.get_finished_spans()[0].attributes or {}) == {"k": "v"}


def test_redactor_wraps_console_and_otlp_exporters(monkeypatch: pytest.MonkeyPatch) -> None:
    from opentelemetry.sdk.trace import export as sdk_export

    received: list[ReadableSpan] = []

    class Capture(sdk_export.SpanExporter):
        def export(self, spans: Sequence[ReadableSpan]) -> sdk_export.SpanExportResult:
            received.extend(spans)
            return sdk_export.SpanExportResult.SUCCESS

    monkeypatch.setattr(telemetry, "ConsoleSpanExporter", Capture)
    p = setup_telemetry("svc", "console", redactor=lambda s: _with_attrs(s, {"redacted": "yes"}))
    with p.get_tracer("t").start_as_current_span("op") as sp:
        sp.set_attribute("secret", "s")
    p.force_flush()
    assert [dict(s.attributes or {}) for s in received] == [{"redacted": "yes"}]
