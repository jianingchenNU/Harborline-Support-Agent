# ruff: noqa: PT018
"""Record/replay cassettes (M3.7): keyed by model + request hash, no credentials on disk, a miss
is a failure that names the case to re-record."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatResult
from pydantic import BaseModel, Field

from fakes.fake_chat_model import FakeChatModel, FakeModelUnavailable, FakeResponse
from fakes.llm_api import HAIKU, REPO, image_messages, llm, make_ledger, messages

cassette: Any = llm("cassette")
ledger: Any = llm("ledger")

ENTRY_KEYS = {"key", "model", "recorded_at", "suite", "case_ids", "response"}
RESPONSE_KEYS = {"content", "structured", "usage"}
USAGE_KEYS = {"input_tokens", "output_tokens", "cache_write_tokens", "cache_read_tokens"}
SECRET_REQUEST_TEXT = "ZEBRA-REQUEST-TEXT-7731 where is order SO1042?"


class Label(BaseModel):
    label: str
    score: int


class Other(BaseModel):
    other: str


class SpyInner(FakeChatModel):
    """FakeChatModel that notes how many ledger lines existed when each call started."""

    ledger_path: Path | None = None
    seen_lines: list[int] = Field(default_factory=list[int])

    def _generate(self, messages: list[BaseMessage], *a: Any, **kw: Any) -> ChatResult:
        if self.ledger_path is not None:
            text = self.ledger_path.read_text(encoding="utf-8") if self.ledger_path.exists() else ""
            self.seen_lines.append(len(text.splitlines()))
        return super()._generate(messages, *a, **kw)


def reply(content: str = "ok", i: int = 500, o: int = 10) -> FakeResponse:
    return FakeResponse(content=content, usage={"input_tokens": i, "output_tokens": o})


def inner_with(*responses: FakeResponse) -> FakeChatModel:
    return FakeChatModel(responses=list(responses))


def recorder(
    tmp_path: Path, inner: Any, *, max_tokens: int = 256, **ledger_kw: Any
) -> tuple[Any, Any, Any]:
    store = cassette.CassetteStore(tmp_path / "cassettes")
    lg = make_ledger(tmp_path, **ledger_kw)
    model = cassette.CassetteChatModel(
        HAIKU, store, mode="record", inner=inner, ledger=lg, max_tokens=max_tokens
    )
    return model, store, lg


def replayer(tmp_path: Path, *, max_tokens: int = 256, inner: Any = None) -> Any:
    store = cassette.CassetteStore(tmp_path / "cassettes")
    return cassette.CassetteChatModel(
        HAIKU, store, mode="replay", inner=inner, max_tokens=max_tokens
    )


def ledger_rows(tmp_path: Path) -> list[dict[str, Any]]:
    p = tmp_path / "ledger.jsonl"
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]


def cassette_files(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "cassettes").rglob("*.json"))


# --- estimate_input_tokens ----------------------------------------------------------------


def test_estimate_is_the_documented_upper_bound_for_text() -> None:
    msgs = messages("héllo wörld ✓", system="Be brief.")
    expected = len("héllo wörld ✓".encode()) + len(b"Be brief.") + 64 * 2
    assert cassette.estimate_input_tokens(msgs) == expected


def test_estimate_adds_4784_per_image_and_does_not_count_image_bytes_as_text() -> None:
    plain = cassette.estimate_input_tokens(image_messages(b"x", "Describe."))
    big = cassette.estimate_input_tokens(image_messages(b"x" * 50_000, "Describe."))
    assert plain == big  # image size is not text
    text_only = cassette.estimate_input_tokens(
        [messages(system="Vision.")[0], HumanMessage(content="Describe.")]
    )
    assert plain - text_only == 4784
    img = {"type": "image", "base64": "eA==", "mime_type": "image/jpeg"}
    two = HumanMessage(content=[{"type": "text", "text": "Describe."}, img, img])
    both = cassette.estimate_input_tokens([messages(system="Vision.")[0], two])
    assert both - plain == 4784


def test_estimate_counts_the_schema_bytes() -> None:
    schema = Label.model_json_schema()
    base = cassette.estimate_input_tokens(messages())
    with_schema = cassette.estimate_input_tokens(messages(), schema=schema)
    assert with_schema - base >= len(json.dumps(schema, sort_keys=True, separators=(",", ":")))


@settings(max_examples=50, deadline=None)
@given(text=st.text(max_size=200))
def test_estimate_is_never_below_the_utf8_byte_length(text: str) -> None:
    assert cassette.estimate_input_tokens(messages(text)) >= len(text.encode())


# --- request_key --------------------------------------------------------------------------


def key(
    model: str = HAIKU,
    msgs: list[BaseMessage] | None = None,
    *,
    schema: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> str:
    return cassette.request_key(
        model, msgs if msgs is not None else messages(), schema=schema, params=params or {}
    )


def test_key_is_64_hex_and_stable_across_rebuilt_objects_and_dict_order() -> None:
    k = key(schema={"a": 1, "b": {"x": 1, "y": [1, 2]}}, params={"max_tokens": 256, "t": 0})
    assert len(k) == 64 and set(k) <= set("0123456789abcdef")
    again = key(schema={"b": {"y": [1, 2], "x": 1}, "a": 1}, params={"t": 0, "max_tokens": 256})
    assert k == again


def test_key_is_stable_across_processes_with_different_hash_seeds() -> None:
    code = (
        "from langchain_core.messages import HumanMessage, SystemMessage\n"
        "from agent.llm.cassette import request_key\n"
        "m=[SystemMessage(content='Classify.'),HumanMessage(content='Where is my order?')]\n"
        f"print(request_key({HAIKU!r}, m, schema={{'a':1,'b':2}}, params={{'max_tokens':256}}))\n"
    )
    outs: set[str] = set()
    for seed in ("0", "1", "12345"):
        env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(REPO / "tests")}
        res = subprocess.run(  # noqa: S603
            [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True
        )
        outs.add(res.stdout.strip())
    assert len(outs) == 1
    assert outs == {key(schema={"a": 1, "b": 2}, params={"max_tokens": 256})}


@pytest.mark.parametrize(
    "variant",
    [
        {"model": "claude-sonnet-5-5"},
        {"msgs": messages("Where is my parcel?")},
        {"msgs": messages(system="Classify!")},
        {"schema": {"type": "object"}},
        {"params": {"max_tokens": 512}},
    ],
    ids=["model", "user-text", "system-text", "schema", "params"],
)
def test_key_changes_when_any_part_of_the_request_changes(variant: dict[str, Any]) -> None:
    base = key(params={"max_tokens": 256})
    changed = key(**{"params": {"max_tokens": 256}, **variant})
    assert changed != base


def test_key_changes_with_image_bytes_and_ignores_nothing_else() -> None:
    assert key(msgs=image_messages(b"aaa")) == key(msgs=image_messages(b"aaa"))
    assert key(msgs=image_messages(b"aaa")) != key(msgs=image_messages(b"aab"))


def test_key_changes_when_a_param_is_added() -> None:
    assert key(params={}) != key(params={"max_tokens": 256})


# --- CassetteStore ------------------------------------------------------------------------


def entry(**over: Any) -> Any:
    data: dict[str, Any] = {
        "key": "a" * 64,
        "model": HAIKU,
        "recorded_at": "2026-12-16T12:00:00Z",
        "suite": "classifier",
        "case_ids": ["c1"],
        "response": {
            "content": "ok",
            "structured": None,
            "usage": {
                "input_tokens": 5,
                "output_tokens": 2,
                "cache_write_tokens": 0,
                "cache_read_tokens": 0,
            },
        },
    }
    data.update(over)
    return cassette.CassetteEntry.model_validate(data)


def test_store_path_load_save_round_trip(tmp_path: Path) -> None:
    store = cassette.CassetteStore(tmp_path)
    e = entry()
    assert store.load(HAIKU, e.key) is None
    store.save(e)
    path = store.path(HAIKU, e.key)
    assert path == tmp_path / HAIKU / f"{e.key}.json"
    text = path.read_text(encoding="utf-8")
    assert text.endswith("\n")
    obj = json.loads(text)
    assert list(obj) == sorted(obj)
    assert "\n  " in text  # pretty
    assert store.load(HAIKU, e.key) == e
    assert store.all_paths() == [path]


def test_store_refuses_an_entry_with_a_credential_and_writes_nothing(tmp_path: Path) -> None:
    store = cassette.CassetteStore(tmp_path)
    bad = entry(response={**entry().response.model_dump(), "content": "sk-ant-api03-AbCd1234"})
    with pytest.raises(ValueError):  # noqa: PT011
        store.save(bad)
    assert store.all_paths() == []


# --- replay -------------------------------------------------------------------------------


def test_replay_miss_raises_cassette_miss_naming_the_case_and_the_rerecord_command(
    tmp_path: Path,
) -> None:
    model = replayer(tmp_path)
    with cassette.case_context("classifier", "case-7"), pytest.raises(cassette.CassetteMiss) as e:
        model.invoke(messages())
    miss = e.value
    assert (miss.model, miss.suite, miss.case_id) == (HAIKU, "classifier", "case-7")
    assert len(miss.key) == 64
    text = str(miss)
    assert "classifier" in text and "case-7" in text
    assert "make test-live SUITE=classifier" in text


async def test_replay_miss_also_raises_on_the_async_path(tmp_path: Path) -> None:
    with cassette.case_context("bitext", "u-1"), pytest.raises(cassette.CassetteMiss):
        await replayer(tmp_path).ainvoke(messages())


def test_replay_never_touches_the_inner_model(tmp_path: Path) -> None:
    inner = inner_with()  # any call would raise FakeExhaustedError
    model = replayer(tmp_path, inner=inner)
    with cassette.case_context("s", "c"), pytest.raises(cassette.CassetteMiss):
        model.invoke(messages())
    assert inner.calls == []


def test_replay_hit_returns_the_recorded_message_and_usage(tmp_path: Path) -> None:
    rec, _, _ = recorder(tmp_path, inner_with(reply("hello", 500, 10)))
    with cassette.case_context("s", "c1"):
        first = rec.invoke(messages())
    with cassette.case_context("s", "c1"):
        again = replayer(tmp_path).invoke(messages())
    assert isinstance(again, AIMessage)
    assert again.content == first.content == "hello"
    assert again.usage_metadata is not None
    assert (again.usage_metadata["input_tokens"], again.usage_metadata["output_tokens"]) == (
        500,
        10,
    )


def test_a_changed_prompt_or_max_tokens_is_a_miss(tmp_path: Path) -> None:
    rec, _, _ = recorder(tmp_path, inner_with(reply()), max_tokens=256)
    with cassette.case_context("s", "c1"):
        rec.invoke(messages())
        with pytest.raises(cassette.CassetteMiss):
            replayer(tmp_path).invoke(messages("a different question"))
        with pytest.raises(cassette.CassetteMiss):
            replayer(tmp_path, max_tokens=512).invoke(messages())


# --- record -------------------------------------------------------------------------------


def test_record_without_inner_or_ledger_is_a_value_error(tmp_path: Path) -> None:
    store = cassette.CassetteStore(tmp_path / "c")
    with pytest.raises(ValueError):  # noqa: PT011
        cassette.CassetteChatModel(HAIKU, store, mode="record", ledger=make_ledger(tmp_path))
    with pytest.raises(ValueError):  # noqa: PT011
        cassette.CassetteChatModel(HAIKU, store, mode="record", inner=inner_with())


def test_record_miss_reserves_calls_settles_and_writes_the_cassette(tmp_path: Path) -> None:
    spy = SpyInner(responses=[reply("answer", 500, 10)], ledger_path=tmp_path / "ledger.jsonl")
    model, store, _ = recorder(tmp_path, spy, max_tokens=256)
    msgs = messages(SECRET_REQUEST_TEXT)
    with cassette.case_context("classifier", "case-1"):
        out = model.invoke(msgs)
    assert out.content == "answer"
    assert len(spy.calls) == 1
    assert spy.seen_lines == [1]  # the reservation line was already on disk during the call
    res, use = ledger_rows(tmp_path)
    assert (res["type"], use["type"]) == ("reservation", "usage")
    assert res["id"] == use["id"]
    assert res["model"] == HAIKU
    assert (res["suite"], res["case_id"]) == ("classifier", "case-1")
    assert res["input_tokens"] == cassette.estimate_input_tokens(msgs)
    assert res["max_output_tokens"] == 256
    assert (use["input_tokens"], use["output_tokens"], use["cost_micro_usd"]) == (500, 10, 55)

    files = cassette_files(tmp_path)
    assert len(files) == 1
    path = files[0]
    assert path.parent == tmp_path / "cassettes" / HAIKU
    assert path.stem == store.load(HAIKU, path.stem).key  # file is named by its key
    text = path.read_text(encoding="utf-8")
    data = json.loads(text)
    assert set(data) == ENTRY_KEYS
    assert set(data["response"]) == RESPONSE_KEYS
    assert set(data["response"]["usage"]) == USAGE_KEYS
    assert data["model"] == HAIKU
    assert data["suite"] == "classifier"
    assert data["case_ids"] == ["case-1"]
    assert data["response"]["content"] == "answer"
    assert data["response"]["usage"] == {
        "input_tokens": 500,
        "output_tokens": 10,
        "cache_write_tokens": 0,
        "cache_read_tokens": 0,
    }
    assert "ZEBRA-REQUEST-TEXT" not in text and "Classify." not in text
    assert cassette.scan_for_credentials(text) == []


def test_record_hit_makes_no_call_and_no_ledger_line(tmp_path: Path) -> None:
    first, _, _ = recorder(tmp_path, inner_with(reply("one")))
    with cassette.case_context("s", "c1"):
        first.invoke(messages())
    lines_before = ledger_rows(tmp_path)
    inner2 = inner_with()
    second, _, _ = recorder(tmp_path, inner2, run_id="run-2")
    with cassette.case_context("s", "c1"):
        assert second.invoke(messages()).content == "one"
    assert inner2.calls == []
    assert ledger_rows(tmp_path) == lines_before


def test_second_case_id_is_appended_without_a_new_call(tmp_path: Path) -> None:
    model, _, _ = recorder(tmp_path, inner_with(reply("one")))
    with cassette.case_context("s", "c1"):
        model.invoke(messages())
    with cassette.case_context("s", "c2"):
        model.invoke(messages())
    assert len(model.inner.calls) == 1
    assert len(ledger_rows(tmp_path)) == 2
    (path,) = cassette_files(tmp_path)
    assert json.loads(path.read_text(encoding="utf-8"))["case_ids"] == ["c1", "c2"]
    with cassette.case_context("s", "c2"):
        model.invoke(messages())  # no duplicates
    assert json.loads(path.read_text(encoding="utf-8"))["case_ids"] == ["c1", "c2"]


def test_budget_refusal_calls_nothing_and_writes_nothing(tmp_path: Path) -> None:
    caps = ledger.Caps(run_micro_usd=0)
    inner = inner_with(reply())
    model, _, _ = recorder(tmp_path, inner, caps=caps)
    with cassette.case_context("s", "c1"), pytest.raises(ledger.BudgetRefused) as e:
        model.invoke(messages())
    assert e.value.reason == "run_cap"
    assert inner.calls == []
    assert cassette_files(tmp_path) == []
    assert ledger_rows(tmp_path) == []


def test_an_oversized_request_is_refused_before_the_call(tmp_path: Path) -> None:
    inner = inner_with(reply())
    model, _, _ = recorder(tmp_path, inner)
    with cassette.case_context("s", "c1"), pytest.raises(ledger.BudgetRefused) as e:
        model.invoke(messages("x" * 20_001))
    assert e.value.reason == "input_too_large"
    assert inner.calls == []


def test_a_raised_recording_leaves_a_failure_line_that_keeps_the_reserved_cost_counted(
    tmp_path: Path,
) -> None:
    model, _, lg = recorder(tmp_path, inner_with(FakeResponse(error="unavailable")))
    with cassette.case_context("s", "c1"), pytest.raises(FakeModelUnavailable):
        model.invoke(messages())
    rows = ledger_rows(tmp_path)
    assert [r["type"] for r in rows] == ["reservation", "failure"]
    assert rows[1]["error"] == "FakeModelUnavailable"  # the exception type name only
    assert rows[1]["cost_micro_usd"] == rows[0]["cost_micro_usd"] > 0
    assert lg.project_total() == rows[0]["cost_micro_usd"]  # still counted as spent
    assert cassette_files(tmp_path) == []


async def test_record_and_replay_work_on_the_async_path(tmp_path: Path) -> None:
    model, _, _ = recorder(tmp_path, inner_with(reply("async")))
    with cassette.case_context("s", "c1"):
        assert (await model.ainvoke(messages())).content == "async"
    with cassette.case_context("s", "c1"):
        assert (await replayer(tmp_path).ainvoke(messages())).content == "async"
    assert len(ledger_rows(tmp_path)) == 2


# --- structured output --------------------------------------------------------------------


def structured_reply(**data: Any) -> FakeResponse:
    return FakeResponse(structured=data, usage={"input_tokens": 400, "output_tokens": 8})


def test_structured_output_records_and_replays(tmp_path: Path) -> None:
    model, _, _ = recorder(tmp_path, inner_with(structured_reply(label="order_status", score=3)))
    with cassette.case_context("classifier", "c1"):
        got = model.with_structured_output(Label).invoke(messages())
    assert got == Label(label="order_status", score=3)
    res, use = ledger_rows(tmp_path)
    assert (use["input_tokens"], use["output_tokens"]) == (400, 8)
    assert res["input_tokens"] >= len(json.dumps(Label.model_json_schema()))  # schema counted
    (path,) = cassette_files(tmp_path)
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["response"]["structured"] == {"label": "order_status", "score": 3}

    with cassette.case_context("classifier", "c1"):
        again = replayer(tmp_path).with_structured_output(Label).invoke(messages())
    assert again == Label(label="order_status", score=3)


async def test_structured_output_replays_on_the_async_path(tmp_path: Path) -> None:
    model, _, _ = recorder(tmp_path, inner_with(structured_reply(label="x", score=1)))
    with cassette.case_context("s", "c1"):
        await model.with_structured_output(Label).ainvoke(messages())
        got = await replayer(tmp_path).with_structured_output(Label).ainvoke(messages())
    assert got == Label(label="x", score=1)


def test_the_schema_is_part_of_the_key(tmp_path: Path) -> None:
    model, _, _ = recorder(tmp_path, inner_with(structured_reply(label="x", score=1)))
    with cassette.case_context("s", "c1"):
        model.with_structured_output(Label).invoke(messages())
        with pytest.raises(cassette.CassetteMiss):
            replayer(tmp_path).with_structured_output(Other).invoke(messages())


def test_a_recorded_bad_structured_output_raises_output_parser_exception_on_replay(
    tmp_path: Path,
) -> None:
    bad = FakeResponse(
        tool_calls=[{"name": "Label", "args": {"wrong": 1}}],
        usage={"input_tokens": 400, "output_tokens": 8},
    )
    model, _, _ = recorder(tmp_path, inner_with(bad))
    with cassette.case_context("s", "c1"), pytest.raises(OutputParserException):
        model.with_structured_output(Label).invoke(messages())
    (path,) = cassette_files(tmp_path)  # the call was paid for, so it is kept
    assert json.loads(path.read_text(encoding="utf-8"))["response"]["structured"] == {"wrong": 1}
    with cassette.case_context("s", "c1"), pytest.raises(OutputParserException):
        replayer(tmp_path).with_structured_output(Label).invoke(messages())
    assert [r["type"] for r in ledger_rows(tmp_path)] == ["reservation", "usage"]
