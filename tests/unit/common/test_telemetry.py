import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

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
