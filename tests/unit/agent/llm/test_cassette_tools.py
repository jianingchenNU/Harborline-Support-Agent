# ruff: noqa: PT018
"""Cassettes replay tool calls (M5.2 part 2b; `sop_gather` binds tools and asks for one).

`sop_gather` calls `model.bind_tools(definitions, tool_choice="any")` then `ainvoke`. A cassette
model must therefore answer a TOOL-BOUND request:

- `CassetteChatModel.bind_tools(tools, *, tool_choice=None)` returns a runnable whose request
  key covers the bound tool definitions and the tool choice: a different tool set or a different
  choice (or no binding) is another request, so a miss (`CassetteMiss`, which the SOP nodes turn
  into `model_unavailable`);
- the stored response keeps the model's tool calls (`name`, `args`, `id`) under
  `response.tool_calls`, and a replay returns an `AIMessage` with the same `tool_calls`. The key
  `tool_calls` is written only when the answer has tool calls, so every committed cassette keeps
  its bytes and its key (a request without tools hashes as before);
- tool definitions are NOT written to disk (only what replay needs, as for messages), and the
  ledger reservation of a recorded call counts them as input tokens; one reservation and one
  usage line per call, as before;
- replay never touches the inner model; a cassette recorded without tool calls still replays as
  before.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from fakes.fake_chat_model import FakeChatModel, FakeResponse
from fakes.llm_api import HAIKU, llm, make_ledger, messages

cassette: Any = llm("cassette")

SECRET_DEFINITION_WORD = "ZEBRA-TOOL-DESCRIPTION-5521"


def definition(name: str, description: str = "Read tool.") -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {"ref": {"type": "string"}},
                "required": ["ref"],
            },
        },
    }


TOOLS = [definition("get_order", SECRET_DEFINITION_WORD), definition("finish_gathering")]
OTHER_TOOLS = [definition("get_order", SECRET_DEFINITION_WORD)]
CALL = {"name": "get_order", "args": {"ref": "NH-4471"}, "id": "call_1"}


def answer(*calls: dict[str, Any], i: int = 500, o: int = 10) -> FakeResponse:
    return FakeResponse(tool_calls=list(calls), usage={"input_tokens": i, "output_tokens": o})


def recorder(tmp_path: Path, inner: Any) -> tuple[Any, Any]:
    store = cassette.CassetteStore(tmp_path / "cassettes")
    lg = make_ledger(tmp_path)
    model = cassette.CassetteChatModel(
        HAIKU, store, mode="record", inner=inner, ledger=lg, max_tokens=256
    )
    return model, lg


def replayer(tmp_path: Path, inner: Any = None) -> Any:
    store = cassette.CassetteStore(tmp_path / "cassettes")
    return cassette.CassetteChatModel(HAIKU, store, mode="replay", inner=inner, max_tokens=256)


def rows(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "ledger.jsonl"
    return (
        [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
        if path.exists()
        else []
    )


def files(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "cassettes").rglob("*.json"))


def record_one(tmp_path: Path, *, tools: list[dict[str, Any]] = TOOLS, choice: str = "any") -> Any:
    inner = FakeChatModel(responses=[answer(CALL)])
    model, _ = recorder(tmp_path, inner)
    with cassette.case_context("sop", "case-1"):
        return model.bind_tools(tools, tool_choice=choice).invoke(messages())


def test_a_tool_bound_request_is_recorded_with_its_tool_calls(tmp_path: Path) -> None:
    out = record_one(tmp_path)
    assert isinstance(out, AIMessage)
    assert [(c["name"], c["args"], c["id"]) for c in out.tool_calls] == [
        ("get_order", {"ref": "NH-4471"}, "call_1")
    ]
    (path,) = files(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["response"]["tool_calls"] == [CALL]
    assert set(data["response"]) == {"content", "structured", "usage", "tool_calls"}
    text = path.read_text(encoding="utf-8")
    assert SECRET_DEFINITION_WORD not in text  # the request side never reaches disk
    assert cassette.scan_for_credentials(text) == []


def test_the_recorded_call_is_one_reservation_and_one_usage_line(tmp_path: Path) -> None:
    inner = FakeChatModel(responses=[answer(CALL, i=800, o=20)])
    model, _ = recorder(tmp_path, inner)
    msgs = messages()
    with cassette.case_context("sop", "case-1"):
        model.bind_tools(TOOLS, tool_choice="any").invoke(msgs)
    assert len(inner.calls) == 1
    res, use = rows(tmp_path)
    assert (res["type"], use["type"]) == ("reservation", "usage") and res["id"] == use["id"]
    assert (use["input_tokens"], use["output_tokens"]) == (800, 20)
    # the bound definitions are input too: the reservation is above the messages' estimate
    tool_bytes = len(json.dumps(TOOLS, sort_keys=True, separators=(",", ":")).encode())
    assert res["input_tokens"] >= cassette.estimate_input_tokens(msgs) + tool_bytes
    assert res["max_output_tokens"] == 256


def test_replay_returns_the_same_tool_calls_and_never_touches_the_inner_model(
    tmp_path: Path,
) -> None:
    record_one(tmp_path)
    inner = FakeChatModel(responses=[])
    model = replayer(tmp_path, inner)
    with cassette.case_context("sop", "case-1"):
        out = model.bind_tools(TOOLS, tool_choice="any").invoke(messages())
    assert isinstance(out, AIMessage)
    assert [(c["name"], c["args"], c["id"]) for c in out.tool_calls] == [
        ("get_order", {"ref": "NH-4471"}, "call_1")
    ]
    assert out.usage_metadata is not None and out.usage_metadata["input_tokens"] == 500
    assert inner.calls == []
    assert len(rows(tmp_path)) == 2  # replay writes no ledger line


async def test_replay_works_on_the_async_path_like_the_gather_node(tmp_path: Path) -> None:
    record_one(tmp_path)
    model = replayer(tmp_path)
    with cassette.case_context("sop", "case-1"):
        out = await model.bind_tools(TOOLS, tool_choice="any").ainvoke(messages())
    assert out.tool_calls[0]["name"] == "get_order"
    assert out.tool_calls[0]["args"] == {"ref": "NH-4471"}


async def test_recording_works_on_the_async_path(tmp_path: Path) -> None:
    inner = FakeChatModel(responses=[answer(CALL)])
    model, _ = recorder(tmp_path, inner)
    with cassette.case_context("sop", "case-1"):
        out = await model.bind_tools(TOOLS, tool_choice="any").ainvoke(messages())
    assert out.tool_calls[0]["id"] == "call_1"
    assert len(rows(tmp_path)) == 2 and len(files(tmp_path)) == 1


@pytest.mark.parametrize(
    ("tools", "choice"),
    [
        (OTHER_TOOLS, "any"),  # another tool set
        (list(reversed(TOOLS)), "any"),  # the same tools in another order is another request
        ([definition("get_order", "changed text"), definition("finish_gathering")], "any"),
        (TOOLS, "auto"),  # another tool choice
        (TOOLS, None),
    ],
    ids=["tool-set", "order", "description", "choice-auto", "choice-none"],
)
def test_another_tool_set_or_choice_is_a_miss(
    tmp_path: Path, tools: list[dict[str, Any]], choice: str | None
) -> None:
    record_one(tmp_path)
    model = replayer(tmp_path, FakeChatModel(responses=[]))
    with cassette.case_context("sop", "case-2"), pytest.raises(cassette.CassetteMiss) as e:
        model.bind_tools(tools, tool_choice=choice).invoke(messages())
    assert e.value.case_id == "case-2" and "make test-live SUITE=sop" in str(e.value)
    assert model.misses == ["case-2"]


def test_a_request_without_tools_is_not_the_recorded_tool_request(tmp_path: Path) -> None:
    record_one(tmp_path)
    model = replayer(tmp_path)
    with cassette.case_context("sop", "case-3"), pytest.raises(cassette.CassetteMiss):
        model.invoke(messages())


def test_a_request_without_tools_hashes_as_before(tmp_path: Path) -> None:
    """Committed cassettes keep their keys: an unbound call's key is `request_key` of the
    messages alone, and a plain recording has no `tool_calls` entry."""
    inner = FakeChatModel(
        responses=[FakeResponse(content="ok", usage={"input_tokens": 5, "output_tokens": 1})]
    )
    model, _ = recorder(tmp_path, inner)
    msgs = messages()
    with cassette.case_context("sop", "plain"):
        model.invoke(msgs)
    (path,) = files(tmp_path)
    expected = cassette.request_key(HAIKU, msgs, schema=None, params={"max_tokens": 256})
    assert path.stem == expected
    assert "tool_calls" not in json.loads(path.read_text(encoding="utf-8"))["response"]
    replayed = replayer(tmp_path).invoke(msgs)
    assert replayed.content == "ok" and replayed.tool_calls == []


def test_a_cassette_with_a_finish_call_and_two_calls_keeps_them_in_order(tmp_path: Path) -> None:
    second = {"name": "finish_gathering", "args": {}, "id": "call_2"}
    inner = FakeChatModel(responses=[answer(CALL, second)])
    model, _ = recorder(tmp_path, inner)
    with cassette.case_context("sop", "two"):
        model.bind_tools(TOOLS, tool_choice="any").invoke(messages())
    with cassette.case_context("sop", "two"):
        out = replayer(tmp_path).bind_tools(TOOLS, tool_choice="any").invoke(messages())
    assert [c["name"] for c in out.tool_calls] == ["get_order", "finish_gathering"]
    assert [c["id"] for c in out.tool_calls] == ["call_1", "call_2"]


def test_a_second_case_with_the_same_request_makes_no_new_call(tmp_path: Path) -> None:
    record_one(tmp_path)
    inner = FakeChatModel(responses=[])
    model, _ = recorder(tmp_path, inner)
    with cassette.case_context("sop", "case-9"):
        out = model.bind_tools(TOOLS, tool_choice="any").invoke(messages())
    assert out.tool_calls[0]["name"] == "get_order" and inner.calls == []
    (path,) = files(tmp_path)
    assert json.loads(path.read_text(encoding="utf-8"))["case_ids"] == ["case-1", "case-9"]
