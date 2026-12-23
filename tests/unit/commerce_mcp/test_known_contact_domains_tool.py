# ruff: noqa: PT018, E501
"""M6.2a: the read tool `get_known_contact_domains` of commerce-mcp (lead ruling, 2026-12-20).

Interface fixed for the implementer (contracts/mcp-tools.md gets a row):
- `get_known_contact_domains()`: tier R0, NO arguments, NO acting buyer needed (like
  `find_contact_by_email`: the worker reads it before the sender's buyer is known);
- output exactly `{"domains": [...]}`: the registrable domain (the last two labels, lower case) of
  every VERIFIED contact of every buyer, each once, sorted ascending; an unverified contact's
  domain is not listed;
- read-only (nothing written), in `ALLOWED_TOOLS`, not forbidden; code-only on the worker side
  (`agent.tools.mcp_caller.CODE_ONLY_READ_TOOLS`, never offered to a model).
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from fakes.mcp_write_env import WriteEnv

TOOL = "get_known_contact_domains"
REPO = Path(__file__).resolve().parents[3]
# tests/fixtures/erp contacts + the second buyer's Lars Holm; someone@elsewhere.example is unverified
EXPECTED = [
    "dockside.example",
    "kensington.example",
    "kystbo.example",
    "nordhavn.example",
    "overdue.example",
]


@pytest.fixture
def env(tmp_path: Path) -> WriteEnv:
    return WriteEnv(tmp_path, second_buyer=True)


async def test_the_tool_is_listed_read_only_without_arguments(env: WriteEnv) -> None:
    tools = await env.list_tools()
    assert TOOL in tools and len(tools) == 23
    tool = tools[TOOL]
    assert tool.annotations is not None and tool.annotations.read_only_hint is True
    assert not tool.input_schema.get("properties") and not tool.input_schema.get("required")


def test_the_startup_allow_list_names_it_and_it_is_not_a_write_tool() -> None:
    server = importlib.import_module("commerce_mcp.server")
    assert TOOL in server.ALLOWED_TOOLS and TOOL not in server.FORBIDDEN_TOOLS
    server.check_tool_names([TOOL])  # does not raise
    assert TOOL not in importlib.import_module("policy.sops.registry").WRITE_TOOLS


def test_the_contract_lists_it_as_a_read_tool() -> None:
    text = (REPO / "specs/001-support-agent/contracts/mcp-tools.md").read_text("utf-8")
    rows = [ln for ln in text.splitlines() if ln.startswith(f"| `{TOOL}` |")]
    assert len(rows) == 1
    assert "domains" in rows[0] and "verified" in rows[0] and "CODE_ONLY_READ_TOOLS" in rows[0]


async def test_it_lists_the_registrable_domains_of_every_verified_contact_sorted(
    env: WriteEnv,
) -> None:
    got = await env.ok(TOOL, {}, buyer=None, sender_verified=None)  # no `_meta` key at all
    assert set(got) == {"domains"}
    assert got["domains"] == EXPECTED
    assert "elsewhere.example" not in got["domains"]  # its only contact is unverified


@pytest.mark.parametrize("buyer", ["B-10421", "B-20977", "B-99999"])
async def test_the_answer_does_not_depend_on_who_asks(env: WriteEnv, buyer: str) -> None:
    got = await env.ok(TOOL, {}, buyer=buyer)
    assert got["domains"] == EXPECTED


async def test_an_argument_is_refused(env: WriteEnv) -> None:
    result = await env.call(TOOL, {"buyer_id": "B-20977"})
    assert result.is_error
    assert result.structured_content["error"]["type"] == "ValidationError"


async def test_reading_it_writes_nothing(env: WriteEnv) -> None:
    before = list(env.erp.calls)
    await env.ok(TOOL, {})
    await env.ok(TOOL, {})
    assert not [c for c in env.erp.calls[len(before) :] if c in {"update_contact", "create_claim"}]
    assert (await env.ok(TOOL, {}))["domains"] == EXPECTED  # idempotent
