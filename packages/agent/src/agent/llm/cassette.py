"""Record/replay cassettes for model calls (M3.7; owner decision "budget", changelog v1.1.5).

A cassette is one JSON file `<root>/<model>/<key>.json`; `key` is the SHA-256 of the canonical
request (model, messages, structured-output schema, params). Only what replay needs is stored:
the response text, the structured value, the token usage and which suite/cases use it. The
request itself (prompt text, images, headers, credentials) never reaches disk, and `save`
refuses any entry in which a credential pattern is found: cassettes are committed to a public
repository.

`CassetteChatModel` in `replay` mode answers from cassettes only; a missing cassette raises
`CassetteMiss` naming the case to re-record (never a skip, never a live call). In `record` mode
a missing cassette is filled by ONE call to the inner model, between a ledger reservation
(worst case: input estimate + `max_tokens` output) and the usage line.

Tool-bound requests (M5.2 part 2b; `sop_gather` binds its tools with `tool_choice="any"`):
`bind_tools(tools, tool_choice=...)` returns a runnable whose key also covers the tool
definitions (in their order) and the tool choice, so another tool set or choice is another
request. The definitions are never written to disk; the reservation counts their bytes as
input. The stored response gains `tool_calls` ({name, args, id}) only when the answer has tool
calls, so a request without tools hashes, and is stored, exactly as before. Since SOP dev tuning 2
the tool choice is "any" only on a model that accepts it (`agent.llm.capabilities`), else "auto".

Thinking (SOP dev tuning 2): a cassette model built with `thinking` (a client whose requests carry
a `thinking` field other than its role's default, e.g. "between_tools" for `sop_gather` on
claude-sonnet-5-5; `agent.llm.router.thinking_off_variant`) adds that field to the key, so answers
of the two forms never mix; without it the key is exactly as before.

A request that raises after its reservation (record mode; ledger `failure` lines, SOP dev tuning
2): the reservation is closed with `Ledger.fail(id, <exception type name>)` (never the message;
the reserved cost counts as spent), the same exception propagates and no cassette is written, so
a later identical request is a miss (replay) or is recorded again.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Awaitable, Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Literal, cast

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.messages.ai import InputTokenDetails, UsageMetadata
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableLambda
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from pydantic import ValidationError as PydanticValidationError

from agent.llm.ledger import Ledger, Usage
from common import tracing
from common.time import utcnow

DEFAULT_MAX_TOKENS = 1024
IMAGE_TOKENS = 4784  # the most one image can cost (researched 2026-12-16)
MESSAGE_OVERHEAD_TOKENS = 64
STRUCTURED_METHOD = "json_schema"

_KEY = re.compile(r"[0-9a-f]{64}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

_CREDENTIAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("sk-ant key", re.compile(r"sk-ant-", re.IGNORECASE)),
    ("x-api-key header", re.compile(r"x-api-key", re.IGNORECASE)),
    ("api_key field", re.compile(r"api[_-]?key", re.IGNORECASE)),
    (
        "authorization header",
        re.compile(r"authorization\W{0,6}(?:bearer|basic)\b", re.IGNORECASE),
    ),
    ("bearer token", re.compile(r"bearer\s+[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE)),
)


def scan_for_credentials(text: str) -> list[str]:
    """Names of the credential patterns found in `text` (empty when clean)."""
    return [name for name, pattern in _CREDENTIAL_PATTERNS if pattern.search(text)]


# --- the request: size estimate and key ---------------------------------------------------


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def _content_tokens(content: Any) -> int:
    if isinstance(content, str):
        return _utf8_len(content)
    total = 0
    for block in cast("list[Any]", content):
        if isinstance(block, str):
            total += _utf8_len(block)
            continue
        fields = cast("dict[str, Any]", block)
        kind = fields.get("type")
        if kind in ("image", "image_url"):
            total += IMAGE_TOKENS
        elif kind == "text":
            total += _utf8_len(str(fields.get("text", "")))
        else:
            total += _utf8_len(json.dumps(fields, sort_keys=True, default=str))
    return total


def estimate_input_tokens(
    messages: Sequence[BaseMessage],
    *,
    schema: Mapping[str, Any] | None = None,
    tools: Sequence[Mapping[str, Any]] | None = None,
) -> int:
    """Upper bound of the input tokens of a request, without a network call: one token per
    UTF-8 byte of text (a token is never shorter than a byte), `MESSAGE_OVERHEAD_TOKENS` per
    message, `IMAGE_TOKENS` per image (image bytes are not text), the bytes of the
    structured-output schema and of the bound tool definitions."""
    total = 0
    for message in messages:
        total += MESSAGE_OVERHEAD_TOKENS + _content_tokens(message.content)
        if isinstance(message, AIMessage) and message.tool_calls:
            total += _utf8_len(json.dumps(message.tool_calls, sort_keys=True, default=str))
    if schema is not None:
        total += _utf8_len(json.dumps(schema, sort_keys=True))
    if tools:
        total += _utf8_len(json.dumps(list(tools), sort_keys=True, default=str))
    return total


def _canonical_message(message: BaseMessage) -> dict[str, Any]:
    out: dict[str, Any] = {"role": message.type, "content": message.content}
    if isinstance(message, AIMessage) and message.tool_calls:
        out["tool_calls"] = [
            {"name": c["name"], "args": c["args"], "id": c.get("id")} for c in message.tool_calls
        ]
    if isinstance(message, ToolMessage):
        out["tool_call_id"] = message.tool_call_id
    return out


def request_key(
    model: str,
    messages: Sequence[BaseMessage],
    *,
    schema: Mapping[str, Any] | None,
    params: Mapping[str, Any],
) -> str:
    """SHA-256 (hex) of the canonical request. Stable across processes and dict order; any
    change to the model, a message (image bytes included), the schema or a param changes it."""
    payload = {
        "v": 1,
        "model": model,
        "messages": [_canonical_message(m) for m in messages],
        "schema": schema,
        "params": dict(params),
    }
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --- one accounted call: reservation before, usage line after (shared with agent.llm.metered)


def reserve_call(
    ledger: Ledger,
    *,
    model: str,
    messages: Sequence[BaseMessage],
    schema: Mapping[str, Any] | None,
    max_tokens: int,
    suite: str,
    case_id: str,
    tools: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[str, int]:
    """Write the worst-case reservation of one call (input estimate + `max_tokens` output) and
    return `(reservation id, input estimate)`; `BudgetRefused` writes nothing."""
    estimate = estimate_input_tokens(messages, schema=schema, tools=tools)
    rid = ledger.reserve(
        model=model,
        input_tokens=estimate,
        max_output_tokens=max_tokens,
        suite=suite,
        case_id=case_id,
    )
    return rid, estimate


def settle_call(ledger: Ledger, reserved: tuple[str, int], raw: Any, *, max_tokens: int) -> Usage:
    """Write the usage line of a reserved call from the answer's `usage_metadata`. No usage
    reported: book the worst case that was reserved."""
    rid, estimate = reserved
    meta = raw.usage_metadata if isinstance(raw, AIMessage) else None
    usage = (
        Usage.from_usage_metadata(meta)
        if meta is not None
        else Usage(input_tokens=estimate, output_tokens=max_tokens)
    )
    ledger.settle(rid, usage)
    return usage


def fail_call(ledger: Ledger, reserved: tuple[str, int], err: BaseException) -> None:
    """Close a reserved call whose request raised: a ledger `failure` line with the exception's
    type name only (its message may carry request text), the reserved cost counted as spent."""
    ledger.fail(reserved[0], type(err).__name__)


def call_reserved[T](ledger: Ledger, reserved: tuple[str, int], request: Callable[[], T]) -> T:
    """Run the request of a reserved call; when it raises, `fail_call` and re-raise."""
    try:
        return request()
    except BaseException as err:
        fail_call(ledger, reserved, err)
        raise


async def acall_reserved[T](
    ledger: Ledger, reserved: tuple[str, int], request: Callable[[], Awaitable[T]]
) -> T:
    """`call_reserved` for an async request."""
    try:
        return await request()
    except BaseException as err:
        fail_call(ledger, reserved, err)
        raise


# --- what is on disk ----------------------------------------------------------------------


class CassetteUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_tokens: int = Field(ge=0)  # uncached
    output_tokens: int = Field(ge=0)
    cache_write_tokens: int = Field(ge=0)
    cache_read_tokens: int = Field(ge=0)


class CassetteToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    args: dict[str, Any]
    id: str | None


class CassetteResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str
    structured: Any | None
    usage: CassetteUsage
    # Only when the answer called tools: a plain answer is stored without the key, so every
    # cassette recorded before M5.2 part 2b keeps its bytes.
    tool_calls: list[CassetteToolCall] | None = None


class CassetteEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(pattern=r"^[0-9a-f]{64}$")
    model: str
    recorded_at: AwareDatetime
    suite: str
    case_ids: list[str]
    response: CassetteResponse


class CassetteStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def path(self, model: str, key: str) -> Path:
        if not _MODEL.fullmatch(model) or not _KEY.fullmatch(key):
            raise ValueError("invalid cassette model id or key")
        return self.root / model / f"{key}.json"

    def load(self, model: str, key: str) -> CassetteEntry | None:
        path = self.path(model, key)
        if not path.is_file():
            return None
        return CassetteEntry.model_validate_json(path.read_text(encoding="utf-8"))

    def save(self, entry: CassetteEntry) -> Path:
        """Write the entry (pretty, sorted keys). `ValueError`, and nothing written, when a
        credential pattern is found in it."""
        path = self.path(entry.model, entry.key)
        data = entry.model_dump(mode="json")
        if data["response"].get("tool_calls") is None:
            data["response"].pop("tool_calls", None)
        text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        found = scan_for_credentials(text)
        if found:
            raise ValueError(f"cassette {entry.key} not saved: it contains {', '.join(found)}")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
        return path

    def all_paths(self) -> list[Path]:
        return sorted(self.root.rglob("*.json")) if self.root.is_dir() else []


# --- which case is running ----------------------------------------------------------------

_NO_CASE = ("adhoc", "-")
_case: ContextVar[tuple[str, str]] = ContextVar("cassette_case", default=_NO_CASE)


@contextmanager
def case_context(suite: str, case_id: str) -> Generator[None]:
    """Name the suite and case whose model calls run inside the block (for the ledger, the
    cassette's `case_ids` and the message of a `CassetteMiss`)."""
    token = _case.set((suite, case_id))
    try:
        yield
    finally:
        _case.reset(token)


def current_case() -> tuple[str, str]:
    """`(suite, case_id)` named by the innermost `case_context` (`("adhoc", "-")` outside)."""
    return _case.get()


class CassetteMiss(Exception):
    """Replay found no cassette for a request. A failure, never a skip."""

    def __init__(self, *, model: str, key: str, suite: str, case_id: str) -> None:
        super().__init__(
            f"no cassette for case {case_id!r} of suite {suite!r} "
            f"(model {model}, key {key}); re-record with: make test-live SUITE={suite}"
        )
        self.model = model
        self.key = key
        self.suite = suite
        self.case_id = case_id


# --- the model ----------------------------------------------------------------------------


def _text(message: BaseMessage) -> str:
    content: Any = message.content
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in cast("list[Any]", content):
        if isinstance(block, str):
            parts.append(block)
        elif cast("dict[str, Any]", block).get("type") == "text":
            parts.append(str(cast("dict[str, Any]", block).get("text", "")))
    return "".join(parts)


def _raw_structured(raw: Any, schema: type[BaseModel]) -> Any | None:
    """The structured value a model sent when it did not parse: the arguments of a tool call
    named after the schema, else the text as JSON, else nothing."""
    if not isinstance(raw, BaseMessage):
        return None
    if isinstance(raw, AIMessage):
        for call in raw.tool_calls:
            if call["name"] == schema.__name__:
                return call["args"]
    try:
        return json.loads(_text(raw))
    except json.JSONDecodeError:
        return None


def _message(response: CassetteResponse) -> AIMessage:
    u = response.usage
    total_in = u.input_tokens + u.cache_write_tokens + u.cache_read_tokens
    usage = UsageMetadata(
        input_tokens=total_in,
        output_tokens=u.output_tokens,
        total_tokens=total_in + u.output_tokens,
        input_token_details=InputTokenDetails(
            cache_creation=u.cache_write_tokens, cache_read=u.cache_read_tokens
        ),
    )
    calls = [
        {"name": c.name, "args": dict(c.args), "id": c.id, "type": "tool_call"}
        for c in response.tool_calls or []
    ]
    return AIMessage(content=response.content, usage_metadata=usage, tool_calls=calls)


def _tool_calls(raw: Any) -> list[CassetteToolCall] | None:
    if not isinstance(raw, AIMessage) or not raw.tool_calls:
        return None
    return [
        CassetteToolCall(name=c["name"], args=dict(c["args"]), id=c.get("id"))
        for c in raw.tool_calls
    ]


def tool_definitions(tools: Sequence[Any]) -> list[dict[str, Any]]:
    """The bound tools in the provider-neutral (OpenAI function) form, in their order."""
    return [convert_to_openai_tool(t) for t in tools]


def _parse[S: BaseModel](response: CassetteResponse, schema: type[S]) -> S:
    if response.structured is None:
        raise OutputParserException(f"no structured output for {schema.__name__}")
    try:
        return schema.model_validate(response.structured)
    except PydanticValidationError as exc:
        # Count only: the validation error text would carry the model's answer.
        raise OutputParserException(
            f"invalid structured output for {schema.__name__}: {exc.error_count()} error(s)"
        ) from None


class CassetteChatModel(BaseChatModel):
    """`CassetteChatModel(model_id, store, mode=..., inner=..., ledger=..., max_tokens=...)`.

    `misses` collects the case ids whose replay found no cassette (the eval runner reports
    them even when a suite swallows the exception per case)."""

    model_config = ConfigDict(arbitrary_types_allowed=True, protected_namespaces=())

    model_id: str
    store: CassetteStore
    mode: Literal["replay", "record"]
    inner: BaseChatModel | None = None
    ledger: Ledger | None = None
    max_tokens: int = DEFAULT_MAX_TOKENS
    thinking: dict[str, Any] | None = None
    misses: list[str] = Field(default_factory=list[str])

    def __init__(
        self,
        model_id: str,
        store: CassetteStore,
        *,
        mode: Literal["replay", "record"],
        inner: BaseChatModel | None = None,
        ledger: Ledger | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        thinking: Mapping[str, Any] | None = None,
    ) -> None:
        if mode == "record" and (inner is None or ledger is None):
            raise ValueError("record mode needs an inner model and a ledger")
        fields: dict[str, Any] = {
            "model_id": model_id,
            "store": store,
            "mode": mode,
            "inner": inner,
            "ledger": ledger,
            "max_tokens": max_tokens,
            "thinking": dict(thinking) if thinking is not None else None,
        }
        super().__init__(**fields)

    @property
    def _llm_type(self) -> str:
        return "harborline-cassette"

    # --- shared steps (synchronous: small local files only) -------------------------------

    def _key(
        self,
        messages: Sequence[BaseMessage],
        schema: Mapping[str, Any] | None,
        bound: tuple[list[dict[str, Any]], str | None] | None = None,
    ) -> str:
        params: dict[str, Any] = {"max_tokens": self.max_tokens}
        if bound is not None:  # only a tool-bound request: a plain one hashes as before
            params["tools"], params["tool_choice"] = bound
        if self.thinking is not None:  # only a variant's request (module docstring)
            params["thinking"] = self.thinking
        return request_key(self.model_id, messages, schema=schema, params=params)

    def _hit(self, key: str) -> CassetteEntry | None:
        """The stored entry; `CassetteMiss` in replay mode; None when it must be recorded."""
        suite, case_id = _case.get()
        entry = self.store.load(self.model_id, key)
        if entry is None:
            if self.mode == "replay":
                if case_id not in self.misses:
                    self.misses.append(case_id)
                raise CassetteMiss(model=self.model_id, key=key, suite=suite, case_id=case_id)
            return None
        if self.mode == "record" and case_id not in entry.case_ids:
            entry = entry.model_copy(update={"case_ids": [*entry.case_ids, case_id]})
            self.store.save(entry)
        used = entry.response.usage
        with tracing.model_call(self.model_id):  # a recorded answer costs nothing
            tracing.model_used(
                input_tokens=used.input_tokens + used.cache_write_tokens + used.cache_read_tokens,
                output_tokens=used.output_tokens,
                cost_micro_usd=0,
            )
        return entry

    def _recording(self) -> tuple[BaseChatModel, Ledger]:
        if self.inner is None or self.ledger is None:  # excluded by __init__
            raise RuntimeError("record mode needs an inner model and a ledger")
        return self.inner, self.ledger

    def _reserve(
        self,
        messages: Sequence[BaseMessage],
        schema: Mapping[str, Any] | None,
        tools: Sequence[Mapping[str, Any]] | None = None,
    ) -> tuple[str, int]:
        suite, case_id = _case.get()
        return reserve_call(
            self._recording()[1],
            model=self.model_id,
            messages=messages,
            schema=schema,
            max_tokens=self.max_tokens,
            suite=suite,
            case_id=case_id,
            tools=tools,
        )

    def _settle_and_save(
        self, key: str, reserved: tuple[str, int], raw: Any, structured: Any | None
    ) -> CassetteEntry:
        """Usage line first (the call was paid for), then the cassette."""
        usage = settle_call(self._recording()[1], reserved, raw, max_tokens=self.max_tokens)
        suite, case_id = _case.get()
        entry = CassetteEntry(
            key=key,
            model=self.model_id,
            recorded_at=utcnow().replace(microsecond=0),
            suite=suite,
            case_ids=[case_id],
            response=CassetteResponse(
                content=_text(raw) if isinstance(raw, BaseMessage) else "",
                structured=structured,
                tool_calls=_tool_calls(raw),
                usage=CassetteUsage(
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    cache_write_tokens=usage.cache_write_tokens,
                    cache_read_tokens=usage.cache_read_tokens,
                ),
            ),
        )
        self.store.save(entry)
        return entry

    # --- plain calls ----------------------------------------------------------------------

    @staticmethod
    def _result(entry: CassetteEntry) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=_message(entry.response))])

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        key = self._key(messages, None)
        entry = self._hit(key)
        if entry is None:
            reserved = self._reserve(messages, None)
            inner, ledger = self._recording()
            raw = call_reserved(ledger, reserved, lambda: inner.invoke(messages))
            entry = self._settle_and_save(key, reserved, raw, None)
        return self._result(entry)

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        key = self._key(messages, None)
        entry = self._hit(key)
        if entry is None:
            reserved = self._reserve(messages, None)
            inner, ledger = self._recording()
            raw = await acall_reserved(ledger, reserved, lambda: inner.ainvoke(messages))
            entry = self._settle_and_save(key, reserved, raw, None)
        return self._result(entry)

    # --- tool-bound calls -----------------------------------------------------------------

    def bind_tools(  # type: ignore[override]  # pyright: ignore[reportIncompatibleMethodOverride]
        self, tools: Sequence[Any], *, tool_choice: str | None = None, **kwargs: Any
    ) -> Runnable[LanguageModelInput, AIMessage]:
        """A tool-bound view: the definitions (in order) and `tool_choice` are part of the
        request key and of the reservation, never of the cassette; the answer's tool calls are
        stored and replayed."""
        definitions = tool_definitions(tools)
        bound = (definitions, tool_choice)

        def inner_runnable() -> Runnable[LanguageModelInput, Any]:
            return self._recording()[0].bind_tools(definitions, tool_choice=tool_choice)

        def run(value: LanguageModelInput) -> AIMessage:
            messages = self._convert_input(value).to_messages()
            key = self._key(messages, None, bound)
            entry = self._hit(key)
            if entry is None:
                reserved = self._reserve(messages, None, definitions)
                ledger = self._recording()[1]
                raw = call_reserved(ledger, reserved, lambda: inner_runnable().invoke(messages))
                entry = self._settle_and_save(key, reserved, raw, None)
            return _message(entry.response)

        async def arun(value: LanguageModelInput) -> AIMessage:
            messages = self._convert_input(value).to_messages()
            key = self._key(messages, None, bound)
            entry = self._hit(key)
            if entry is None:
                reserved = self._reserve(messages, None, definitions)
                ledger = self._recording()[1]
                raw = await acall_reserved(
                    ledger, reserved, lambda: inner_runnable().ainvoke(messages)
                )
                entry = self._settle_and_save(key, reserved, raw, None)
            return _message(entry.response)

        return RunnableLambda(run, afunc=arun)

    # --- structured output ----------------------------------------------------------------

    def with_structured_output[S: BaseModel](  # type: ignore[override]  # pyright: ignore[reportIncompatibleMethodOverride]
        self, schema: type[S], *, include_raw: bool = False, **kwargs: Any
    ) -> Runnable[LanguageModelInput, Any]:
        """Structured output for a Pydantic class. The JSON schema is part of the request key
        and of the reservation. A recorded answer that does not fit the schema is kept (the
        call was paid for) and raises `OutputParserException`, at record time and on replay."""
        schema_json = schema.model_json_schema()

        def stored(out: Any) -> Any | None:
            parsed = out.get("parsed")
            if isinstance(parsed, BaseModel) and out.get("parsing_error") is None:
                return parsed.model_dump(mode="json")
            return _raw_structured(out.get("raw"), schema)

        def finish(entry: CassetteEntry) -> Any:
            if not include_raw:
                return _parse(entry.response, schema)
            raw = _message(entry.response)
            try:
                return {"raw": raw, "parsed": _parse(entry.response, schema), "parsing_error": None}
            except OutputParserException as exc:
                return {"raw": raw, "parsed": None, "parsing_error": exc}

        def inner_runnable() -> Runnable[LanguageModelInput, Any]:
            return self._recording()[0].with_structured_output(
                schema, include_raw=True, method=STRUCTURED_METHOD
            )

        def run(value: LanguageModelInput) -> Any:
            messages = self._convert_input(value).to_messages()
            key = self._key(messages, schema_json)
            entry = self._hit(key)
            if entry is None:
                reserved = self._reserve(messages, schema_json)
                ledger = self._recording()[1]
                out = call_reserved(ledger, reserved, lambda: inner_runnable().invoke(messages))
                entry = self._settle_and_save(key, reserved, out.get("raw"), stored(out))
            return finish(entry)

        async def arun(value: LanguageModelInput) -> Any:
            messages = self._convert_input(value).to_messages()
            key = self._key(messages, schema_json)
            entry = self._hit(key)
            if entry is None:
                reserved = self._reserve(messages, schema_json)
                ledger = self._recording()[1]
                out = await acall_reserved(
                    ledger, reserved, lambda: inner_runnable().ainvoke(messages)
                )
                entry = self._settle_and_save(key, reserved, out.get("raw"), stored(out))
            return finish(entry)

        return RunnableLambda(run, afunc=arun)


__all__ = [
    "DEFAULT_MAX_TOKENS",
    "IMAGE_TOKENS",
    "CassetteChatModel",
    "CassetteEntry",
    "CassetteMiss",
    "CassetteResponse",
    "CassetteStore",
    "CassetteToolCall",
    "CassetteUsage",
    "acall_reserved",
    "call_reserved",
    "case_context",
    "current_case",
    "estimate_input_tokens",
    "fail_call",
    "request_key",
    "reserve_call",
    "scan_for_credentials",
    "settle_call",
    "tool_definitions",
]
