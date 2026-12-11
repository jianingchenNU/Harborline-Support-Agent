"""FakeChatModel / RecordingChatModel behaviour (module under test not yet implemented)."""

from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from pydantic import BaseModel

from fakes.fake_chat_model import (
    FakeChatModel,
    FakeExhaustedError,
    FakeModelError,
    FakeModelUnavailable,
    FakeRateLimited,
    FakeResponse,
    RecordingChatModel,
)


class Classification(BaseModel):
    intent: str
    confidence: float


class LookupOrder(BaseModel):
    """Look up an order."""

    order_id: str


@tool
def get_status(order_id: str) -> str:
    """Get status."""
    return order_id


def _msgs(text: str = "hi") -> list[HumanMessage]:
    return [HumanMessage(content=text)]


def test_replays_in_order_with_content_and_usage() -> None:
    model = FakeChatModel(
        responses=[
            FakeResponse(content="one", usage={"input_tokens": 3, "output_tokens": 4}),
            FakeResponse(content="two"),
        ]
    )
    first = model.invoke(_msgs())
    second = model.invoke(_msgs())
    assert isinstance(first, AIMessage)
    assert first.content == "one"
    assert first.usage_metadata is not None
    assert first.usage_metadata["input_tokens"] == 3
    assert first.usage_metadata["output_tokens"] == 4
    assert first.usage_metadata["total_tokens"] == 7
    assert second.content == "two"


def test_tool_calls_are_returned() -> None:
    call = {"name": "get_order", "args": {"order_id": "SO-1"}, "id": "c1"}
    model = FakeChatModel(responses=[FakeResponse(tool_calls=[call])])
    msg = model.invoke(_msgs())
    assert isinstance(msg, AIMessage)
    assert [(c["name"], c["args"], c["id"]) for c in msg.tool_calls] == [
        ("get_order", {"order_id": "SO-1"}, "c1")
    ]


def test_records_inputs_per_call() -> None:
    model = FakeChatModel(responses=[FakeResponse(content="a"), FakeResponse(content="b")])
    model.invoke(_msgs("x"))
    model.invoke(_msgs("y"))
    assert len(model.calls) == 2
    assert model.calls[0][0].content == "x"
    assert model.calls[1][0].content == "y"


def test_exhausted_raises_assertion_error() -> None:
    model = FakeChatModel(responses=[])
    with pytest.raises(FakeExhaustedError, match="no recorded response") as exc:
        model.invoke(_msgs())
    assert isinstance(exc.value, AssertionError)


@pytest.mark.parametrize(
    ("error", "exc_type"),
    [("unavailable", FakeModelUnavailable), ("rate_limited", FakeRateLimited)],
)
def test_error_responses_raise_and_are_consumed(error: str, exc_type: type[FakeModelError]) -> None:
    model = FakeChatModel(
        responses=[
            FakeResponse(error=error),  # type: ignore[arg-type]
            FakeResponse(content="ok"),
        ]
    )
    with pytest.raises(exc_type) as exc:
        model.invoke(_msgs())
    assert isinstance(exc.value, FakeModelError)
    assert model.invoke(_msgs()).content == "ok"


def test_bind_tools_replays_and_lists_names() -> None:
    model = FakeChatModel(responses=[FakeResponse(content="bound")])
    bound = model.bind_tools([LookupOrder, {"name": "refund", "description": "d"}, get_status])
    assert bound.invoke(_msgs()).content == "bound"
    names = getattr(bound, "bound_tool_names", None) or model.bound_tool_names
    assert list(names) == ["LookupOrder", "refund", "get_status"]


def test_structured_output_returns_schema_instance() -> None:
    model = FakeChatModel(
        responses=[FakeResponse(structured={"intent": "refund", "confidence": 0.8})]
    )
    result = model.with_structured_output(Classification).invoke(_msgs())
    assert result == Classification(intent="refund", confidence=0.8)


def test_structured_output_raw_raises_parser_exception() -> None:
    model = FakeChatModel(responses=[FakeResponse(raw="not json {")])
    with pytest.raises(OutputParserException):
        model.with_structured_output(Classification).invoke(_msgs())


def test_structured_output_validation_failure_raises_parser_exception() -> None:
    model = FakeChatModel(responses=[FakeResponse(structured={"intent": "refund"})])
    with pytest.raises(OutputParserException):
        model.with_structured_output(Classification).invoke(_msgs())


def test_invalid_output_twice_consumes_two_responses() -> None:
    model = FakeChatModel(
        responses=[
            FakeResponse(raw="bad"),
            FakeResponse(raw="still bad"),
            FakeResponse(structured={"intent": "ok", "confidence": 1.0}),
        ]
    )
    structured = model.with_structured_output(Classification)
    for _ in range(2):
        with pytest.raises(OutputParserException):
            structured.invoke(_msgs())
    assert len(model.calls) == 2
    assert structured.invoke(_msgs()) == Classification(intent="ok", confidence=1.0)


def test_from_fixture_example_classification() -> None:
    model = FakeChatModel.from_fixture("example_classification")
    result = model.with_structured_output(Classification).invoke(_msgs())
    assert result.intent == "order_status"
    assert result.confidence == pytest.approx(0.93)


def test_from_fixture_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        FakeChatModel.from_fixture("nope", fixtures_dir=tmp_path)


def test_recording_model_round_trip(tmp_path: Path) -> None:
    inner = GenericFakeChatModel(
        messages=iter(
            [
                AIMessage(
                    content="",
                    tool_calls=[{"name": "get_order", "args": {"id": "1"}, "id": "t1"}],
                    usage_metadata={"input_tokens": 5, "output_tokens": 2, "total_tokens": 7},
                ),
                AIMessage(content="final answer"),
            ]
        )
    )
    recorder = RecordingChatModel(inner)
    out1 = recorder.invoke(_msgs("q1"))
    out2 = recorder.invoke(_msgs("q2"))
    assert out2.content == "final answer"
    assert len(recorder.recorded) == 2
    assert all(isinstance(r, FakeResponse) for r in recorder.recorded)
    assert recorder.recorded[0].tool_calls[0]["name"] == "get_order"

    recorder.save(tmp_path / "round_trip.json")
    replay = FakeChatModel.from_fixture("round_trip", fixtures_dir=tmp_path)
    r1 = replay.invoke(_msgs("q1"))
    r2 = replay.invoke(_msgs("q2"))
    assert isinstance(out1, AIMessage)
    assert r1.content == out1.content
    assert [(c["name"], c["args"], c["id"]) for c in r1.tool_calls] == [
        ("get_order", {"id": "1"}, "t1")
    ]
    assert r1.usage_metadata is not None
    assert r1.usage_metadata["total_tokens"] == 7
    assert r2.content == "final answer"
