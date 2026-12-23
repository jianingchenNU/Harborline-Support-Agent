# ruff: noqa: PT018
"""M6.2a: `McpContactLookup.known_domains()` over the code-only commerce-mcp read tool
`get_known_contact_domains` (lead ruling 2026-12-20), and the worker side of that tool.

Interface fixed for the implementer:
- `McpContactLookup.known_domains() -> frozenset[str]` makes ONE call
  `call_tool("get_known_contact_domains", {})` (no arguments, no acting buyer) and returns the
  lower-cased strings of `structured_content["domains"]`; an empty list is a valid answer;
- anything else is `common.errors.Unavailable` (fail closed on the answer, never a raise of another
  type): a typed error result, an exception from the transport, no structured content, `domains`
  missing or not a list of non-empty strings. `identify_sender` keeps its behaviour on
  `Unavailable`: no `lookalike_domain` flag, the run continues (pinned in
  tests/integration/test_m62a_input_guards_pg.py);
- the tool is in `CODE_ONLY_READ_TOOLS` (a subset of `READ_ONLY_TOOLS`), is not in the SOP
  registry's read vocabulary, and no SOP's allowlist or offer contains it.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from mcp.types import CallToolResult

from common.errors import Unavailable

TOOL = "get_known_contact_domains"
SOP_IDS = sorted(
    r.sop_id for r in importlib.import_module("policy.sops.intent_map").load_intent_map().values()
)


def result(structured: Any, *, is_error: bool = False) -> Any:
    return CallToolResult(content=[], structured_content=structured, is_error=is_error)


class Stub:
    def __init__(self, answer: Any = None, raises: Exception | None = None) -> None:
        self.answer, self.raises = answer, raises
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, dict(arguments)))
        if self.raises is not None:
            raise self.raises
        return self.answer


def lookup(stub: Stub) -> Any:
    return importlib.import_module("agent.contacts").McpContactLookup(stub)


async def test_the_domains_of_the_answer_are_returned_after_one_argumentless_call() -> None:
    stub = Stub(result({"domains": ["nordhavn.example", "Kystbo.Example"]}))
    got = await lookup(stub).known_domains()
    assert got == frozenset({"nordhavn.example", "kystbo.example"})
    assert stub.calls == [(TOOL, {})]


async def test_an_empty_list_is_an_answer() -> None:
    assert await lookup(Stub(result({"domains": []}))).known_domains() == frozenset()


@pytest.mark.parametrize(
    "answer",
    [
        result(
            {"error": {"type": "Unavailable", "message": "x", "retryable": True}}, is_error=True
        ),
        result(
            {"error": {"type": "Unauthorized", "message": "x", "retryable": False}}, is_error=True
        ),
        result(None),
        result({}),
        result({"domains": "nordhavn.example"}),
        result({"domains": [1, 2]}),
        result({"domains": ["ok.example", ""]}),
        result({"domains": None}),
    ],
    ids=[
        "unavailable",
        "unauthorized",
        "no-content",
        "no-key",
        "str",
        "ints",
        "empty-entry",
        "null",
    ],
)
async def test_every_other_answer_is_unavailable(answer: Any) -> None:
    with pytest.raises(Unavailable):
        await lookup(Stub(answer)).known_domains()


@pytest.mark.parametrize("error", [RuntimeError("boom"), TimeoutError(), OSError("down")])
async def test_a_failing_transport_is_unavailable(error: Exception) -> None:
    with pytest.raises(Unavailable):
        await lookup(Stub(raises=error)).known_domains()


async def test_unavailable_from_the_transport_stays_unavailable() -> None:
    with pytest.raises(Unavailable):
        await lookup(Stub(raises=Unavailable("down"))).known_domains()


def test_the_tool_is_code_only_and_a_caller_read_tool() -> None:
    caller = importlib.import_module("agent.tools.mcp_caller")
    registry = importlib.import_module("policy.sops.registry")
    assert TOOL in caller.CODE_ONLY_READ_TOOLS
    assert caller.CODE_ONLY_READ_TOOLS <= caller.READ_ONLY_TOOLS
    assert TOOL not in registry.READ_TOOLS and TOOL not in registry.WRITE_TOOLS


@pytest.mark.parametrize("sop_id", SOP_IDS)
@pytest.mark.parametrize("verified", [True, False])
def test_no_sop_names_it_and_no_run_is_allowed_it(sop_id: str, verified: bool) -> None:
    spec = importlib.import_module("policy.sops.registry").default_sop_registry().get(sop_id)
    assert TOOL not in spec.read_tools and TOOL not in spec.actions
    allowed = importlib.import_module("agent.sop.allowlist").allowed_tools
    assert TOOL not in allowed(spec, sender_verified=verified)
