"""FakeChatModel / RecordingChatModel behaviour: replay, tool calls, structured output, async."""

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


# --- M0.7: async, structured output via tool call, recording of bind_tools/structured -------
async def test_ainvoke_shares_cursor_and_calls_with_invoke() -> None:
    model = FakeChatModel(
        responses=[FakeResponse(content="a"), FakeResponse(content="b"), FakeResponse(content="c")]
    )
    assert model.invoke(_msgs("1")).content == "a"
    assert (await model.ainvoke(_msgs("2"))).content == "b"
    assert model.invoke(_msgs("3")).content == "c"
    assert [c[0].content for c in model.calls] == ["1", "2", "3"]
    assert model.cursor == 3


_TOOL_CALL = {"name": "Classification", "args": {"intent": "refund", "confidence": 0.5}}


async def test_structured_output_from_tool_call_sync_and_async() -> None:
    model = FakeChatModel(
        responses=[FakeResponse(tool_calls=[_TOOL_CALL]), FakeResponse(tool_calls=[_TOOL_CALL])]
    )
    runnable = model.with_structured_output(Classification)
    expected = Classification(intent="refund", confidence=0.5)
    assert runnable.invoke(_msgs()) == expected
    assert await runnable.ainvoke(_msgs()) == expected


def test_structured_dict_preferred_over_tool_call_and_content() -> None:
    model = FakeChatModel(
        responses=[
            FakeResponse(
                content="garbage",
                structured={"intent": "a", "confidence": 1.0},
                tool_calls=[{"name": "Classification", "args": {"intent": "b", "confidence": 0}}],
            )
        ]
    )
    assert model.with_structured_output(Classification).invoke(_msgs()).intent == "a"


def test_structured_tool_call_preferred_over_content() -> None:
    model = FakeChatModel(
        responses=[
            FakeResponse(
                content='{"intent": "c", "confidence": 0.1}',
                tool_calls=[_TOOL_CALL],
            )
        ]
    )
    assert model.with_structured_output(Classification).invoke(_msgs()).intent == "refund"


def test_structured_ignores_tool_call_with_other_name() -> None:
    model = FakeChatModel(
        responses=[FakeResponse(tool_calls=[{"name": "Other", "args": {"intent": "x"}}])]
    )
    with pytest.raises(OutputParserException):
        model.with_structured_output(Classification).invoke(_msgs())


async def test_structured_async_failure_raises_parser_exception() -> None:
    model = FakeChatModel(responses=[FakeResponse(raw="nope")])
    with pytest.raises(OutputParserException):
        await model.with_structured_output(Classification).ainvoke(_msgs())


def test_include_raw_success() -> None:
    model = FakeChatModel(responses=[FakeResponse(tool_calls=[_TOOL_CALL])])
    out = model.with_structured_output(Classification, include_raw=True).invoke(_msgs())
    assert isinstance(out, dict)
    assert isinstance(out["raw"], AIMessage)
    assert out["parsed"] == Classification(intent="refund", confidence=0.5)
    assert out["parsing_error"] is None


async def test_include_raw_failure_does_not_raise() -> None:
    model = FakeChatModel(responses=[FakeResponse(raw="bad"), FakeResponse(raw="bad2")])
    runnable = model.with_structured_output(Classification, include_raw=True)
    for out in (runnable.invoke(_msgs()), await runnable.ainvoke(_msgs())):
        assert isinstance(out, dict)
        assert isinstance(out["raw"], AIMessage)
        assert out["parsed"] is None
        assert isinstance(out["parsing_error"], Exception)


async def test_recording_ainvoke_records() -> None:
    inner = FakeChatModel(responses=[FakeResponse(content="hello")])
    rec = RecordingChatModel(inner)
    msg = await rec.ainvoke(_msgs())
    assert msg.content == "hello"
    assert [r.content for r in rec.recorded] == ["hello"]


def test_recording_bind_tools_shares_recorded_list() -> None:
    inner = FakeChatModel(
        responses=[FakeResponse(tool_calls=[{"name": "get_status", "args": {"order_id": "1"}}])]
    )
    rec = RecordingChatModel(inner)
    bound = rec.bind_tools([get_status])
    assert isinstance(bound, RecordingChatModel)
    bound.invoke(_msgs())
    assert len(rec.recorded) == 1
    assert rec.recorded[0].tool_calls[0]["name"] == "get_status"


def test_recording_structured_records_dump_and_returns_instance() -> None:
    inner = FakeChatModel(responses=[FakeResponse(tool_calls=[_TOOL_CALL])])
    rec = RecordingChatModel(inner)
    result = rec.with_structured_output(Classification).invoke(_msgs())
    assert result == Classification(intent="refund", confidence=0.5)
    assert rec.recorded == [FakeResponse(structured={"intent": "refund", "confidence": 0.5})]


def test_recording_structured_failure_records_raw_and_raises() -> None:
    inner = FakeChatModel(responses=[FakeResponse(content="not json")])
    rec = RecordingChatModel(inner)
    with pytest.raises(OutputParserException):
        rec.with_structured_output(Classification).invoke(_msgs())
    assert rec.recorded == [FakeResponse(raw="not json")]


def test_recording_structured_failure_records_raw_tool_calls_json() -> None:
    bad = {"name": "Classification", "args": {"intent": "x"}}
    inner = FakeChatModel(responses=[FakeResponse(tool_calls=[bad])])
    rec = RecordingChatModel(inner)
    with pytest.raises(OutputParserException):
        rec.with_structured_output(Classification).invoke(_msgs())
    assert len(rec.recorded) == 1
    raw = rec.recorded[0].raw
    assert raw is not None
    assert "Classification" in raw


def test_round_trip_structured_via_tool_call(tmp_path: Path) -> None:
    inner = FakeChatModel(responses=[FakeResponse(tool_calls=[_TOOL_CALL])])
    rec = RecordingChatModel(inner)
    original = rec.with_structured_output(Classification).invoke(_msgs())
    rec.save(tmp_path / "s.json")
    replay = FakeChatModel.from_fixture("s", fixtures_dir=tmp_path)
    assert replay.with_structured_output(Classification).invoke(_msgs()) == original


async def test_round_trip_structured_async(tmp_path: Path) -> None:
    inner = FakeChatModel(responses=[FakeResponse(tool_calls=[_TOOL_CALL])])
    rec = RecordingChatModel(inner)
    original = await rec.with_structured_output(Classification).ainvoke(_msgs())
    rec.save(tmp_path / "s.json")
    replay = FakeChatModel.from_fixture("s", fixtures_dir=tmp_path)
    assert await replay.with_structured_output(Classification).ainvoke(_msgs()) == original


def test_round_trip_bind_tools_then_final_text(tmp_path: Path) -> None:
    inner = FakeChatModel(
        responses=[
            FakeResponse(tool_calls=[{"name": "get_status", "args": {"order_id": "9"}, "id": "t"}]),
            FakeResponse(content="shipped"),
        ]
    )
    rec = RecordingChatModel(inner)
    bound = rec.bind_tools([get_status])
    first = bound.invoke(_msgs())
    last = bound.invoke(_msgs("after tool"))
    rec.save(tmp_path / "t.json")
    replay = FakeChatModel.from_fixture("t", fixtures_dir=tmp_path).bind_tools([get_status])
    r1 = replay.invoke(_msgs())
    r2 = replay.invoke(_msgs("after tool"))
    assert r1.tool_calls[0]["args"] == {"order_id": "9"} == first.tool_calls[0]["args"]
    assert r2.content == last.content == "shipped"


async def test_round_trip_async_tool_turn(tmp_path: Path) -> None:
    inner = FakeChatModel(
        responses=[
            FakeResponse(tool_calls=[{"name": "get_status", "args": {"order_id": "9"}}]),
            FakeResponse(content="done"),
        ]
    )
    rec = RecordingChatModel(inner)
    bound = rec.bind_tools([get_status])
    await bound.ainvoke(_msgs())
    await bound.ainvoke(_msgs())
    rec.save(tmp_path / "a.json")
    replay = FakeChatModel.from_fixture("a", fixtures_dir=tmp_path).bind_tools([get_status])
    assert (await replay.ainvoke(_msgs())).tool_calls[0]["name"] == "get_status"
    assert (await replay.ainvoke(_msgs())).content == "done"


def test_round_trip_failed_structured_replays_as_parser_exception(tmp_path: Path) -> None:
    inner = FakeChatModel(responses=[FakeResponse(content="not json")])
    rec = RecordingChatModel(inner)
    with pytest.raises(OutputParserException):
        rec.with_structured_output(Classification).invoke(_msgs())
    rec.save(tmp_path / "f.json")
    replay = FakeChatModel.from_fixture("f", fixtures_dir=tmp_path)
    with pytest.raises(OutputParserException):
        replay.with_structured_output(Classification).invoke(_msgs())


def test_recording_structured_include_raw_returns_dict_and_records() -> None:
    inner = FakeChatModel(responses=[FakeResponse(content="not json")])
    rec = RecordingChatModel(inner)
    out = rec.with_structured_output(Classification, include_raw=True).invoke(_msgs())
    assert out["parsed"] is None
    assert isinstance(out["parsing_error"], OutputParserException)
    assert rec.recorded == [FakeResponse(raw="not json")]
