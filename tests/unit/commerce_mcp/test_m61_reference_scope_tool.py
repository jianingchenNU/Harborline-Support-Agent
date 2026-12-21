# ruff: noqa: PT018
"""M6.1 (coordinator ruling 2026-12-20, 08 "Cross-account order reference is treated as not
found"): the code-only read tool `get_reference_scope(reference)` of commerce-mcp.

Interface fixed for the implementer (contracts/mcp-tools.md gets a row, the server grows to 23
tools, 15 reads):
- tier R0, read-only, one argument `reference` (an order number SO-... or a customer PO number),
  the acting buyer from `_meta` (required, as for every account read);
- output exactly `{"scope": "own" | "other" | "none"}`: `own` the order is the acting buyer's,
  `other` it exists and belongs to another buyer, `none` no such order. It never returns another
  buyer's id, name, amount, status or any other datum;
- code-only on the worker side (`agent.tools.mcp_caller.CODE_ONLY_READ_TOOLS`): never offered to a
  model, in no SOP allowlist; the model's own `get_order` stays an identical NotFound for `other`
  and `none` (pinned in tests/integration/test_m61_cross_account_pg.py).
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

from fakes.mcp_write_env import FOREIGN_SO, SO_B, WriteEnv

TOOL = "get_reference_scope"
REPO = Path(__file__).resolve().parents[3]
OWN_SO, OWN_PO = "SO-2026-01842", "NH-4471"


@pytest.fixture
def env(tmp_path: Path) -> WriteEnv:
    return WriteEnv(tmp_path, second_buyer=True)


async def test_the_tool_is_listed_read_only_with_one_argument(env: WriteEnv) -> None:
    tools = await env.list_tools()
    assert TOOL in tools and len(tools) == 23
    tool = tools[TOOL]
    assert tool.annotations is not None and tool.annotations.read_only_hint is True
    assert set(tool.input_schema.get("properties", {})) == {"reference"}
    assert tool.input_schema.get("required") == ["reference"]


def test_the_startup_allow_list_names_it_and_it_is_not_a_write_tool() -> None:
    server = importlib.import_module("commerce_mcp.server")
    assert TOOL in server.ALLOWED_TOOLS and TOOL not in server.FORBIDDEN_TOOLS
    assert TOOL not in importlib.import_module("policy.sops.registry").WRITE_TOOLS


def test_the_contract_lists_it_as_a_code_only_read_tool() -> None:
    text = (REPO / "specs/001-support-agent/contracts/mcp-tools.md").read_text("utf-8")
    rows = [ln for ln in text.splitlines() if ln.startswith(f"| `{TOOL}` |")]
    assert len(rows) == 1
    assert "scope" in rows[0] and "CODE_ONLY_READ_TOOLS" in rows[0]


@pytest.mark.parametrize(
    ("reference", "scope"),
    [
        (OWN_SO, "own"),
        (OWN_PO, "own"),
        (FOREIGN_SO, "other"),
        (SO_B, "other"),
        ("SO-2026-09999", "none"),
        ("NH-0000", "none"),
    ],
)
async def test_the_scope_of_a_reference_for_the_acting_buyer(
    env: WriteEnv, reference: str, scope: str
) -> None:
    assert await env.ok(TOOL, {"reference": reference}) == {"scope": scope}


async def test_the_same_reference_has_the_other_scope_for_the_other_buyer(env: WriteEnv) -> None:
    assert await env.ok(TOOL, {"reference": SO_B}, buyer="B-20977") == {"scope": "own"}
    assert await env.ok(TOOL, {"reference": OWN_SO}, buyer="B-20977") == {"scope": "other"}


async def test_the_answer_for_other_leaks_nothing_of_the_other_buyer(env: WriteEnv) -> None:
    other = await env.ok(TOOL, {"reference": SO_B})
    assert set(other) == {"scope"}
    blob = json.dumps(other)
    for secret in ("B-20977", "Lars", "kystbo", "EUR", SO_B):
        assert secret not in blob


async def test_without_an_acting_buyer_it_is_refused(env: WriteEnv) -> None:
    error = await env.err(TOOL, {"reference": OWN_SO}, buyer=None)
    assert error["type"] == "Unauthorized"


@pytest.mark.parametrize(
    "args", [{}, {"reference": ""}, {"reference": OWN_SO, "buyer_id": "B-20977"}]
)
async def test_bad_arguments_are_refused(env: WriteEnv, args: dict[str, str]) -> None:
    result = await env.call(TOOL, args)
    assert result.is_error
    assert result.structured_content["error"]["type"] == "ValidationError"


async def test_reading_it_writes_nothing(env: WriteEnv) -> None:
    before = list(env.erp.calls)
    await env.ok(TOOL, {"reference": SO_B})
    assert not [c for c in env.erp.calls[len(before) :] if c in {"update_contact", "create_claim"}]
