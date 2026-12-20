# ruff: noqa: PT018
"""SOP dev tuning 1 (finding 2): `sop_gather` tells the model which tool looks up each fact and
offers each read tool with commerce-mcp's own description.

Ruling: "Designed small cases in evals/sop/, one failure mode each; prompt tuned on dev only".
Dev recording (fast model): `get_fx_rate` was never called (sd-05, 06, 07, 10, 11) and
`get_product`/`search_products`/`list_documents` were called without need, because the SOP
section was only "Facts needed: <names>" and every tool was described by the generic sentence
"Read tool X of the company's order system.".

Interface fixed for the implementer:
- `agent.sop.gather.build_messages(spec, offered, email, transcript)` (signature unchanged):
  the system message's SOP section lists only the facts to LOOK UP, one line per fact, each
  naming the tool that returns it, derived from `policy.sops.registry.TOOL_FACTS` (fact ->
  tool is its inverse). The `fx_rate` line says: get_fx_rate from the order's currency to USD,
  today's rate, "no date". Buyer-stated facts (`BUYER_FACTS`) are not listed to look up: a
  line that names one says it is "stated by the customer, not looked up". The old line
  "Facts needed:" is gone.
- the schemas the worker holds (`mcp_tool_schemas`, `ToolSchemas`, `McpHttpToolCaller.
  list_tool_schemas`) carry each tool's own description under the schema's top-level
  `description`; `agent.sop.gather.tool_definitions` uses it as the function description
  (never the generic sentence). The pseudo-tool `finish_gathering` keeps its own description.
- `packages/agent/prompts/sop_gather.md` has version 2.
Safety properties (untrusted wrapping, allowlist, no identity arguments) are tested elsewhere
and stay as they are.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from langchain_core.messages import SystemMessage

from agent.prompt_files import load_prompt
from agent.sop import gather
from agent.sop.facts import missing_policy_facts
from policy.sops.registry import BUYER_FACTS, TOOL_FACTS, default_sop_registry

FACT_TOOL = {fact: tool for tool, fact in TOOL_FACTS.items()}
SPECS = default_sop_registry().specs()
GENERIC = "of the company's order system"


def lookups(spec: Any) -> list[str]:
    """The ERP facts a run of the SOP must look up: its required tool facts plus the ones its
    policy derives from (`missing_policy_facts` with nothing known yet), e.g. `fx_rate`."""
    derived = missing_policy_facts(spec.sop_id, {}, {})
    wanted = [*spec.required_facts, *derived]
    return list(dict.fromkeys(f for f in wanted if f in FACT_TOOL))


def system_text(spec: Any) -> str:
    offered = sorted({FACT_TOOL[f] for f in lookups(spec)})
    messages = gather.build_messages(spec, offered, "<untrusted_email>x</untrusted_email>", [])
    first = messages[0]
    assert isinstance(first, SystemMessage)
    return str(first.content)


def lines_naming(text: str, word: str) -> list[str]:
    return [ln for ln in text.splitlines() if re.search(rf"\b{re.escape(word)}\b", ln)]


def tool_fact_cases() -> list[tuple[str, str, str]]:
    return [(spec.sop_id, fact, FACT_TOOL[fact]) for spec in SPECS for fact in lookups(spec)]


@pytest.mark.parametrize(("sop_id", "fact", "tool"), tool_fact_cases())
def test_every_tool_fact_has_a_line_naming_its_tool(sop_id: str, fact: str, tool: str) -> None:
    text = system_text(default_sop_registry().get(sop_id))
    assert any(tool in ln for ln in lines_naming(text, fact)), (sop_id, fact, tool)


def test_the_registry_has_sops_that_need_the_fx_rate() -> None:
    assert any(f == "fx_rate" for _, f, _ in tool_fact_cases())


@pytest.mark.parametrize("sop_id", sorted({s for s, f, _ in tool_fact_cases() if f == "fx_rate"}))
def test_the_fx_line_states_order_currency_to_usd_today_without_a_date(sop_id: str) -> None:
    text = system_text(default_sop_registry().get(sop_id))
    line = next(ln for ln in lines_naming(text, "fx_rate") if "get_fx_rate" in ln)
    lowered = line.lower()
    assert "usd" in lowered and "order" in lowered and "currency" in lowered
    assert "today" in lowered and "no date" in lowered


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.sop_id)
def test_a_buyer_fact_is_never_listed_as_something_to_look_up(spec: Any) -> None:
    text = system_text(spec)
    for fact in BUYER_FACTS:
        for line in lines_naming(text, fact):
            assert "stated by the customer, not looked up" in line, (spec.sop_id, fact, line)
            assert not any(tool in line for tool in TOOL_FACTS), line


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.sop_id)
def test_the_old_facts_needed_line_is_gone_and_the_sop_is_still_named(spec: Any) -> None:
    text = system_text(spec)
    assert "Facts needed:" not in text
    assert spec.sop_id in text


def test_the_gather_prompt_is_version_2() -> None:
    assert load_prompt("sop_gather").version.split()[0] == "2"


# --- tool descriptions ------------------------------------------------------------------------
SCHEMAS: dict[str, dict[str, Any]] = {
    "get_fx_rate": {
        "type": "object",
        "properties": {"from": {"type": "string"}, "to": {"type": "string"}},
        "description": "Units of `to` per unit of `from` on `date` (default: today).",
    },
    "get_order": {
        "type": "object",
        "properties": {"ref": {"type": "string"}},
        "description": "One order by SO or PO number: lines, totals.",
    },
}


def test_each_offered_tool_carries_the_mcp_tools_own_description() -> None:
    definitions = gather.tool_definitions(["get_fx_rate", "get_order"], SCHEMAS)
    by_name = {d["function"]["name"]: d["function"] for d in definitions}
    for name, schema in SCHEMAS.items():
        assert by_name[name]["description"] == schema["description"]
        assert GENERIC not in by_name[name]["description"]
        assert by_name[name]["parameters"]["properties"] == schema["properties"]
    assert by_name[gather.FINISH_TOOL]["description"]


@pytest.mark.asyncio
async def test_the_in_process_commerce_mcp_schemas_carry_every_tools_description() -> None:
    from evals.sop.mcp import tool_schemas
    from fakes.sop_env import default_mcp

    mcp_schemas = await default_mcp().tool_schemas()
    eval_schemas = await tool_schemas()
    for schemas in (mcp_schemas, eval_schemas):
        assert "get_fx_rate" in schemas
        for name, schema in schemas.items():
            assert str(schema.get("description", "")).strip(), name
            assert GENERIC not in schema["description"], name


@pytest.mark.asyncio
async def test_list_tool_schemas_keeps_the_description_of_each_listed_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from pydantic import SecretStr

    from agent.tools import mcp_http

    tools = [
        SimpleNamespace(
            name="get_fx_rate",
            description="Units of `to` per unit of `from`.",
            input_schema={"type": "object", "properties": {}},
        )
    ]

    class FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None: ...

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def list_tools(self) -> Any:
            return SimpleNamespace(tools=tools)

    monkeypatch.setattr(mcp_http, "Client", FakeClient)
    monkeypatch.setattr(mcp_http, "streamable_http_client", lambda *a, **k: object())
    caller = mcp_http.McpHttpToolCaller("http://mcp.invalid/mcp", SecretStr("t"))
    schemas = await caller.list_tool_schemas()
    assert schemas["get_fx_rate"]["description"] == "Units of `to` per unit of `from`."
    assert schemas["get_fx_rate"]["type"] == "object"
