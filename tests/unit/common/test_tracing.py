"""M8.2: what may leave the process in a trace, and nothing while tracing is off."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from common import tracing
from common.telemetry import setup_telemetry

SECRET = "Dear Anna, our IBAN is DE89"


@pytest.fixture
def exported() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = setup_telemetry(
        "t", "none", extra_exporters=[exporter],
        redactor=tracing.allowed_only, id_generator=tracing.MessageTraceIds(),
    )  # fmt: skip
    tracing.use(provider)
    yield exporter
    tracing.use(None)


def test_only_allowed_fields_are_exported_and_two_runs_share_the_trace(
    exported: InMemorySpanExporter,
) -> None:
    ticket, message = uuid.uuid4(), uuid.uuid4()
    with pytest.raises(ValueError), tracing.message_trace(ticket, message, "run"):  # noqa: PT011, PT012
        with tracing.tool_call("get_order") as span:
            span.set_attribute("arguments", SECRET)
            span.add_event("result", {"text": SECRET})
            assert tracing.current_trace_id() == message.hex
        raise ValueError(SECRET)
    with tracing.message_trace(ticket, message, "resume"):
        pass
    spans = exported.get_finished_spans()
    assert [s.name for s in spans] == ["tool get_order", "run", "resume"]
    assert {f"{s.context.trace_id:032x}" for s in spans if s.context} == {message.hex}
    assert SECRET not in "".join(s.to_json() for s in spans)
    assert dict(spans[1].attributes or {})[tracing.OUTCOME] == "ValueError"


def test_nothing_is_traced_while_tracing_is_off() -> None:
    with tracing.message_trace(uuid.uuid4(), uuid.uuid4(), "run"), tracing.step("classify"):
        assert tracing.current_trace_id() is None
