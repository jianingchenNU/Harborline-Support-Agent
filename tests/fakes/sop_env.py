"""Test kit for the SOP registry and the `run_sop` subgraph (M5.2, part 1).

No network and no real model:
- `RecordingMcp`: an in-process commerce-mcp (`commerce_mcp.server.build_server` over the
  FakeErpAdapter, driven through the SDK's in-memory `Client`) that records every call it
  receives (`calls`: name, arguments, `_meta`). It is the `GraphDeps.mcp_call_tool` of the run.
  A write tool that reaches it raises `WriteToolReachedMcp` after being recorded: no code path
  of M5a may send one (gate M5a).
- `SopScriptModel`: a `FakeChatModel` that answers by KIND of call, not by queue position:
  the classifier's call, a gather turn (the model was bound with tools: the next scripted
  `call(...)` or `FINISH`), and a structured-output call that is not the classifier's (the
  `sop_extract` answer: `{"facts": {...}}`). It records the tools bound per gather turn.
- `run_sop_pipeline`: the real worker job + `build_pipeline` over an `IntakeEnv` (rolled-back
  dev Postgres) with those fakes.

Interface the implementer must provide (M5.2 part 1), reached lazily so this module imports
before the code exists:
- `agent.deps.GraphDeps.mcp_tool_schemas: Mapping[str, Mapping[str, Any]] | None` (tool name ->
  JSON input schema, what `McpToolCaller` validates arguments against);
- `agent.sop.gather.FINISH_TOOL`: the name of the pseudo-tool a gather turn calls to stop.

Interface added by M5.2 part 2a (reached lazily, only when a test passes the argument):
- `agent.deps.GraphDeps.sleep: Callable[[float], Awaitable[None]]` (default `asyncio.sleep`):
  how `identify_sender` waits between contact-lookup retries. The drivers pass a `SleepRecorder`
  that returns at once and records the delays;
- `agent.deps.GraphDeps.tool_schemas: agent.tools.schemas.ToolSchemas | None` (default None):
  when set, the run reads the commerce-mcp tool schemas from it (`await tool_schemas.get()`)
  and `mcp_tool_schemas` is only the fallback.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar
from uuid import UUID

import pytest
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun
from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult
from langchain_core.runnables import Runnable, RunnableLambda
from langgraph.checkpoint.memory import InMemorySaver
from mcp import Client
from mcp.types import CallToolResult, TextContent
from pydantic import ConfigDict, Field, PrivateAttr

from fakes.agent_api import lookup
from fakes.classify_env import classification_response, is_classification_call
from fakes.contacts import FakeContactLookup, contacts_for
from fakes.eml import FAILING_AUTH_RESULTS, build_eml
from fakes.erp_backends import make_fake
from fakes.fake_chat_model import FakeChatModel, FakeResponse
from fakes.intake_env import AUTHSERV_ID, IntakeEnv
from fakes.outbound import RecordingOutboundMail

# contracts/mcp-tools.md "Write tools" (and `ProposedAction.action_type`).
WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "send_document",
        "create_claim",
        "request_order_change",
        "cancel_order",
        "create_rma",
        "update_contact",
        "issue_credit_note",
        "issue_refund",
    }
)
SO = "SO-2026-01842"
PO = "NH-4471"
BUYER = "B-10421"
FINISH = object()  # sentinel in a gather script: the model stops gathering

Step = tuple[str, dict[str, Any]] | object


@dataclass(frozen=True)
class TextOnly:
    """A scripted gather turn that answers with text and no tool call (possible when the tool
    choice is "auto")."""

    text: str


def call(name: str, **arguments: Any) -> Step:
    """A gather turn in which the model proposes tool `name` with `arguments`."""
    return (name, arguments)


def finish_tool_name() -> str:
    return str(importlib.import_module("agent.sop.gather").FINISH_TOOL)


# --- the MCP side -----------------------------------------------------------------------------
class WriteToolReachedMcp(AssertionError):
    """A write tool was sent to commerce-mcp in M5a (never allowed)."""


@dataclass(frozen=True)
class RecordedCall:
    name: str
    arguments: dict[str, Any]
    meta: Any


def error_result(type_: str, message: str = "simulated", *, retryable: bool = True) -> Any:
    """A tool result as commerce-mcp returns an error (contracts/mcp-tools.md)."""
    body = {"error": {"type": type_, "message": message, "retryable": retryable, "details": {}}}
    return CallToolResult(
        content=[TextContent(type="text", text=message)], structured_content=body, is_error=True
    )


def ok_result(structured: dict[str, Any]) -> Any:
    return CallToolResult(content=[], structured_content=structured, is_error=False)


class RecordingMcp:
    """`call_tool(name, arguments, *, meta)` over a real in-process commerce-mcp server.

    `mode`: "real" (the server answers), "unavailable" (error result of type Unavailable),
    "raise" (the transport raises `common.errors.Unavailable`), "hang" (never answers).
    `override[name](index, arguments)` replaces the answer of one tool (index = how many calls
    of that tool came before). `on_call(index)` is awaited before every answer (index = number
    of calls received before this one).
    """

    def __init__(self, tmp_path: Path, *, erp: Any = None, logistics: Any = None) -> None:
        if erp is None:
            erp, logistics = make_fake(tmp_path)
        self.erp, self.logistics = erp, logistics
        server_mod = importlib.import_module("commerce_mcp.server")
        self.server = server_mod.build_server(server_mod.Deps(erp=erp, logistics=logistics))
        self.calls: list[RecordedCall] = []
        self.mode = "real"
        self.override: dict[str, Callable[[int, dict[str, Any]], Any]] = {}
        self.on_call: Callable[[int], Awaitable[None]] | None = None

    @property
    def names(self) -> list[str]:
        return [c.name for c in self.calls]

    @property
    def write_calls(self) -> list[RecordedCall]:
        return [c for c in self.calls if c.name in WRITE_TOOLS]

    def count(self, name: str) -> int:
        return sum(1 for c in self.calls if c.name == name)

    async def tool_schemas(self) -> dict[str, dict[str, Any]]:
        async with Client(self.server, raise_exceptions=True) as client:
            tools = (await client.list_tools()).tools
        # the schema a worker is given carries the tool's own description (SOP dev tuning 1)
        return {t.name: {**dict(t.input_schema), "description": t.description} for t in tools}

    async def __call__(self, name: str, arguments: dict[str, Any], *, meta: Any) -> Any:
        index = len(self.calls)
        same_tool = self.count(name)
        self.calls.append(RecordedCall(name, dict(arguments), meta))
        if name in WRITE_TOOLS:
            raise WriteToolReachedMcp(f"write tool {name!r} reached commerce-mcp in M5a")
        if self.on_call is not None:
            await self.on_call(index)
        if self.mode == "hang":
            await asyncio.sleep(3600)
        if self.mode == "raise":
            raise importlib.import_module("common.errors").Unavailable("ERP unreachable")
        if self.mode == "unavailable":
            return error_result("Unavailable", "the ERP does not answer")
        if name in self.override:
            return self.override[name](same_tool, arguments)
        async with Client(self.server, raise_exceptions=True) as client:
            return await client.call_tool(name, arguments, meta=meta)


# --- the model side ---------------------------------------------------------------------------
class SopScriptModel(FakeChatModel):
    """Answers by kind of call (see the module docstring). `script` entries are `call(...)` or
    `FINISH`; an exhausted script finishes, or repeats its last entry with `repeat_last`."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    classification: FakeResponse = Field(default_factory=lambda: classification_response())
    script: list[Any] = Field(default_factory=list[Any])
    repeat_last: bool = False
    extract_facts: dict[str, Any] = Field(default_factory=dict[str, Any])
    hook: Any = Field(default=None, exclude=True)  # async (gather_turn_index) before an answer
    gather_calls: list[list[BaseMessage]] = Field(default_factory=list[list[BaseMessage]])
    extract_calls: list[list[BaseMessage]] = Field(default_factory=list[list[BaseMessage]])
    bound_history: list[list[str]] = Field(default_factory=list[list[str]])
    tool_choices: list[Any] = Field(default_factory=list[Any])
    structured_schemas: list[Any] = Field(default_factory=list[Any])  # with_structured_output args
    _mode: str = PrivateAttr(default="plain")

    def bind_tools(  # type: ignore[override]  # pyright: ignore[reportIncompatibleMethodOverride]
        self, tools: Sequence[Any], *, tool_choice: str | None = None, **kwargs: Any
    ) -> Runnable[LanguageModelInput, Any]:
        self._mode = "gather"
        bound = super().bind_tools(tools, tool_choice=tool_choice, **kwargs)
        self.bound_history.append(list(self.bound_tool_names))
        self.tool_choices.append(tool_choice)
        return bound

    def with_structured_output(  # type: ignore[override]  # pyright: ignore[reportIncompatibleMethodOverride]
        self, schema: Any, *, include_raw: bool = False, **kwargs: Any
    ) -> Runnable[LanguageModelInput, Any]:
        self.structured_schemas.append(schema)
        inner = super().with_structured_output(schema, include_raw=include_raw, **kwargs)

        def mark(value: Any) -> Any:
            self._mode = "structured"
            return value

        return RunnableLambda(mark) | inner

    def _next_step(self) -> Any:
        index = len(self.gather_calls) - 1
        if index < len(self.script):
            return self.script[index]
        if self.repeat_last and self.script:
            return self.script[-1]
        return FINISH

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        from fakes import m61_env  # M6.1: answers the drafter's request; None for any other

        drafted = m61_env.draft_result(self, messages)
        if drafted is not None:
            return drafted
        if is_classification_call(messages):
            self.responses = [self.classification]
            self.cursor = 0
            return self._generate(messages, stop=stop, **kwargs)
        if self._mode == "gather":
            self.gather_calls.append(list(messages))
            if self.hook is not None:
                await self.hook(len(self.gather_calls) - 1)
            step = self._next_step()
            if isinstance(step, TextOnly):
                self.responses = [FakeResponse(content=step.text)]
                self.cursor = 0
                return self._generate(messages, stop=stop, **kwargs)
            if step is FINISH:
                tool_calls = [{"name": finish_tool_name(), "args": {}, "id": "finish"}]
            else:
                name, args = step
                tool_calls = [{"name": name, "args": args, "id": f"call_{len(self.gather_calls)}"}]
            self.responses = [FakeResponse(tool_calls=tool_calls)]
        else:
            self.extract_calls.append(list(messages))
            self.responses = [FakeResponse(structured={"facts": self.extract_facts})]
        self.cursor = 0
        return self._generate(messages, stop=stop, **kwargs)

    @property
    def gather_text(self) -> list[str]:
        return ["\n".join(str(m.content) for m in turn) for turn in self.gather_calls]


# --- the run ----------------------------------------------------------------------------------
def classification_for(intent: str) -> FakeResponse:
    return classification_response(intent, 0.93, evidence="the thing")


@dataclass
class SopRun:
    ids: dict[str, Any]
    result: Any
    model: SopScriptModel
    mcp: RecordingMcp
    ticket: Any = None
    events: list[Any] = field(default_factory=list[Any])

    def events_of(self, type_: str) -> list[Any]:
        return [e for e in self.events if e.type == type_]

    @property
    def sop_results(self) -> list[dict[str, Any]]:
        return list(self.result.state.get("sop_results", []))

    @property
    def proposed_actions(self) -> list[dict[str, Any]]:
        return list(self.result.state.get("proposed_actions", []))

    @property
    def calls(self) -> list[dict[str, Any]]:
        """The tool calls of the first SOP result, as `agent.sop` recorded them."""
        return list(self.sop_results[0]["calls"])


class SleepRecorder:
    """`GraphDeps.sleep` for tests: returns at once, records every delay it was asked for."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(float(seconds))


def sleep_kwargs(deps_cls: Any, sleep: Any) -> dict[str, Any]:
    """`sleep=` for `GraphDeps(...)` when the field exists (the drivers of the older tests work
    before and after M5.2 part 2a; a test that NEEDS the field checks it itself)."""
    if "sleep" in getattr(deps_cls, "__dataclass_fields__", {}):
        return {"sleep": sleep if sleep is not None else SleepRecorder()}
    return {}


def default_contacts(env: Any) -> Any:
    """M6.3: an environment that has its own verified address (`DurableEnv.address`) gets a lookup
    that knows it; the others keep Anna."""
    address = getattr(env, "address", None)
    if isinstance(address, str):
        return FakeContactLookup(contacts_for(address))
    return FakeContactLookup()


def make_sop_deps(
    env: IntakeEnv,
    *,
    model: FakeChatModel,
    mcp_call_tool: Any,
    schemas: dict[str, dict[str, Any]] | None,
    contacts: Any = None,
    store: Any = None,
    factory: Any = None,
    clock: Callable[[], Any] | None = None,
    sleep: Any = None,
    tool_schemas: Any = None,
    router: Any = None,
    autonomy_for: Any = None,
    auto_execute_actions: Any = None,
    deps_extra: dict[str, Any] | None = None,
    outbound: Any = None,
) -> Any:
    deps_cls: Any = lookup("GraphDeps", "graph", "pipeline")
    fields = getattr(deps_cls, "__dataclass_fields__", {})
    if "mcp_tool_schemas" not in fields:
        pytest.fail("agent.deps.GraphDeps has no `mcp_tool_schemas` field yet (M5.2)")
    router_cls: Any = lookup("StaticModelRouter", "llm.router")
    calendar = importlib.import_module("common.time").BusinessCalendar()
    extra: dict[str, Any] = sleep_kwargs(deps_cls, sleep)
    if tool_schemas is not None:
        if "tool_schemas" not in fields:
            pytest.fail("agent.deps.GraphDeps has no `tool_schemas` field yet (M5.2 part 2a)")
        extra["tool_schemas"] = tool_schemas
    if autonomy_for is not None:
        # M5.4f (m5b-plan 4.8): the per-intent autonomy the risk gate reads
        if "autonomy_for" not in fields:
            pytest.fail("agent.deps.GraphDeps has no `autonomy_for` field yet (M5.4f)")
        extra["autonomy_for"] = autonomy_for
    if auto_execute_actions is not None:
        # M6.1c: the worker's own allowlist of token-free money actions (AGENT_AUTO_EXECUTE_ACTIONS)
        if "auto_execute_actions" not in fields:
            pytest.fail("agent.deps.GraphDeps has no `auto_execute_actions` field yet (M6.1c)")
        extra["auto_execute_actions"] = frozenset(auto_execute_actions)
    extra.update(deps_extra or {})  # M6.1: e.g. the KB embedder and reranker
    return deps_cls(
        object_store=store if store is not None else env.store,
        # the role is a registry setting; `router` (a prebuilt one) lets a test choose the model
        # ids and watch the `get` calls
        models=router if router is not None else router_cls({"fast": model, "reasoning": model}),
        outbound=outbound if outbound is not None else RecordingOutboundMail(),  # M6.3
        clock=clock if clock is not None else (lambda: env.now),
        contacts=contacts if contacts is not None else default_contacts(env),
        authserv_id=AUTHSERV_ID,
        calendar=calendar,
        session_factory=factory if factory is not None else env.factory,
        mcp_call_tool=mcp_call_tool,
        mcp_tool_schemas=schemas,
        **extra,
    )


async def run_sop_pipeline(
    env: IntakeEnv,
    message_id: str | UUID,
    *,
    model: SopScriptModel,
    mcp: RecordingMcp,
    mcp_call_tool: Any = None,
    contacts: Any = None,
    sleep: Any = None,
    tool_schemas: Any = None,
    use_static_schemas: bool = True,
    router: Any = None,
    deps_extra: dict[str, Any] | None = None,
) -> Any:
    """The worker job with the real pipeline over `env`; returns the `RunResult`.

    `tool_schemas` (a `ToolSchemas`) is handed to `GraphDeps.tool_schemas`; with
    `use_static_schemas=False` the static `mcp_tool_schemas` is None (commerce-mcp was down at
    the worker's start-up)."""
    build_pipeline: Any = lookup("build_pipeline", "pipeline", "graph")
    schemas = await mcp.tool_schemas() if use_static_schemas else None
    deps = make_sop_deps(
        env,
        model=model,
        mcp_call_tool=mcp if mcp_call_tool is None else mcp_call_tool,
        schemas=schemas,
        contacts=contacts,
        sleep=sleep,
        tool_schemas=tool_schemas,
        router=router,
        deps_extra=deps_extra,
    )
    pipeline = build_pipeline(deps, checkpointer=InMemorySaver())
    results: list[Any] = []

    async def capturing(message_id: UUID, lease: Any) -> Any:
        results.append(await pipeline(message_id, lease))
        return results[-1]

    job: Any = importlib.import_module("worker.main").process_inbound_message
    ctx: dict[str, Any] = {
        "session_factory": env.factory,
        "pipeline": capturing,
        "holder": "test-worker",
        "clock": lambda: env.now,
    }
    got = await job(ctx, str(message_id))
    # M5.4c: a run whose gate wants an approval ends at the interrupt: the job returns "parked"
    assert got in {"processed", "parked"}, got
    return results[0]


def assert_parked(run: Any) -> None:
    """M5.4c (m5b-plan 4.2): a gated action no longer ends in `human_review` / `action_proposed`
    (M5a); the run asks for an approval and PARKS at the interrupt: no review reason, the ticket
    `awaiting_approval`, the path ends `risk_gate`, `request_approval`; nothing executed.
    M6.1 (graph 1.3): the draft is made and guarded between the gate and the request."""
    assert run.result.review_reason is None
    assert run.result.path[-4:] == ["risk_gate", "draft_reply", "guard_output", "request_approval"]
    assert run.ticket.status == "awaiting_approval"
    assert run.mcp.write_calls == []


async def process_ticket(
    intake: IntakeEnv,
    mcp: RecordingMcp,
    *,
    intent: str = "order_status",
    script: list[Any] | None = None,
    repeat_last: bool = False,
    verified: bool = True,
    facts: dict[str, Any] | None = None,
    body: str = f"Hello,\n\nWhere is our order with PO {PO}?\n",
    mcp_call_tool: Any = None,
    sleep: Any = None,
    deps_extra: dict[str, Any] | None = None,
) -> SopRun:
    """Deliver a mail (Anna Berg of B-10421; unauthenticated with `verified=False`) that the
    fake classifier labels `intent`, run the worker job over it and return what happened.
    The default script: `get_order(PO)` then finish."""
    model = SopScriptModel(
        responses=[],
        classification=classification_for(intent),
        script=script if script is not None else [call("get_order", ref=PO), FINISH],
        repeat_last=repeat_last,
        extract_facts=facts or {},
    )
    raw = build_eml(
        message_id=f"<sop-{uuid.uuid4().hex}@nordhavn.example>",
        subject=f"Question {intent}",
        body=body,
        auth_results=None if verified else FAILING_AUTH_RESULTS,
    )
    response = await intake.deliver(raw)
    assert response.status_code == 200, response.text
    ids: dict[str, Any] = response.json()
    result = await run_sop_pipeline(
        intake,
        ids["message_id"],
        model=model,
        mcp=mcp,
        mcp_call_tool=mcp_call_tool,
        sleep=sleep,
        deps_extra=deps_extra,
    )
    return SopRun(
        ids=ids,
        result=result,
        model=model,
        mcp=mcp,
        ticket=await intake.ticket(ids["ticket_id"]),
        events=await intake.events_of(ids["ticket_id"]),
    )


# --- the shared drivers' router ----------------------------------------------------------------
def gather_router(models: dict[str, Any], gather_model: Any) -> Any:
    """A `StaticModelRouter` for the shared drivers: `get(role)` is the role's ordinary model;
    `get(role, thinking_off=True)` is `gather_model`, whichever role the registry names as the
    SOP's gather model (`sop_gather` is the only caller with `thinking_off=True`; the fake checks
    it and refuses any other)."""
    import sys

    base: Any = lookup("StaticModelRouter", "llm.router")

    class GatherRouter(base):
        def get(self, role: Any, *, thinking_off: bool = False) -> Any:
            if not thinking_off:
                return super().get(role)
            caller = sys._getframe(1).f_code.co_name  # pyright: ignore[reportPrivateUsage]
            if caller != "sop_gather":
                raise AssertionError(f"thinking_off=True asked by {caller!r}, not sop_gather")
            return gather_model

    return GatherRouter(models)


# --- defaults for the older pipeline tests (M5.2: every run with a classification runs an SOP) --
class AutoGatherModel(FakeChatModel):
    """The "reasoning" model of the shared drivers: a gather turn calls, in this order, each of
    `get_order`, `get_invoice`, `list_documents` (M5.2b: and the profile, FX rate, claims and
    tracking) that the run was offered and has not called yet, then finishes. So any SOP of a
    verified sender gathers its tool facts and ends without a review reason of its own.
    It answers nothing else (a classifier or an extractor call fails loudly)."""

    ARGS: ClassVar[dict[str, dict[str, Any]]] = {
        "get_order": {"ref": PO},
        "get_invoice": {"so_no": SO},
        "list_documents": {"so_no": SO},
        # M5.2b: what the claims SOPs (and cancellation / order change) need to decide
        "get_buyer_profile": {},
        "get_fx_rate": {"from": "EUR", "to": "USD"},
        "get_claims": {"so_no": SO},
        "get_shipment_tracking": {"so_no": SO},
    }
    done: list[str] = Field(default_factory=list[str])
    gather_calls: list[list[BaseMessage]] = Field(default_factory=list[list[BaseMessage]])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        from fakes import m61_env  # M6.1: answers the drafter's request; None for any other

        drafted = m61_env.draft_result(self, messages)
        if drafted is not None:
            return drafted
        self.gather_calls.append(list(messages))
        if len(messages) <= 2:  # system + email only: the first turn of a new SOP run
            self.done.clear()
        name = next(
            (n for n in self.ARGS if n in self.bound_tool_names and n not in self.done), None
        )
        if name is None:
            call_ = {"name": finish_tool_name(), "args": {}, "id": "finish"}
        else:
            self.done.append(name)
            call_ = {"name": name, "args": dict(self.ARGS[name]), "id": f"call_{len(self.done)}"}
        self.responses = [FakeResponse(tool_calls=[call_])]
        self.cursor = 0
        return self._generate(messages, stop=stop, **kwargs)


_SCHEMAS: dict[str, dict[str, Any]] = {}


def default_mcp() -> RecordingMcp:
    """A recording commerce-mcp over a fresh FakeErpAdapter (a temp dir per call)."""
    import tempfile

    mcp = RecordingMcp(Path(tempfile.mkdtemp(prefix="sop-mcp-")))
    default_delivery(mcp)
    return mcp


def default_schemas(mcp: RecordingMcp) -> dict[str, dict[str, Any]]:
    """Tool input schemas, read once per process (a thread of its own: callable from a running
    event loop)."""
    if not _SCHEMAS:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=1) as pool:
            _SCHEMAS.update(pool.submit(asyncio.run, mcp.tool_schemas()).result())
    return dict(_SCHEMAS)


def default_delivery(mcp: RecordingMcp) -> None:
    """Make the fake order's delivery known to the claim windows (M5.2b): an ACT EQUIPMENT GTOT
    at the POD two days before the shared drivers' clock (2026-12-16), so a claims SOP can build
    its policy facts on the default order."""
    from datetime import UTC, datetime

    from fakes.erp_builders import milestone

    async def add() -> None:
        order = await mcp.erp.get_order(BUYER, SO)
        assert order.bl_no
        assert order.pod
        at = datetime(2026, 12, 14, 9, tzinfo=UTC)
        added = mcp.logistics.add_event(
            order.bl_no, milestone("EQUIPMENT", "ACT", "GTOT", order.pod, at, empty="LADEN")
        )
        if inspect.isawaitable(added):
            await added

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, add()).result()


def extraction_response() -> FakeResponse:
    """The `sop_extract` answer the shared drivers queue after the classification: every fact
    only the buyer can state. Free-text facts are statements; the structured ones are valid for
    the default order (M5.2b): claim lines of 3 x P-100, claim type quality
    (no photo needed), no resolution stated."""
    policy_registry = importlib.import_module("policy.sops.registry")
    facts: dict[str, Any] = {
        name: "stated by the buyer" for name in sorted(policy_registry.BUYER_FACTS)
    }
    facts.update(
        claim_lines=[{"sku": "P-100", "qty_affected": 3}],
        claim_type="quality",  # needs no photo (a damage claim needs a stored one)
        requested_resolution="unspecified",
    )
    return FakeResponse(structured={"facts": facts})
