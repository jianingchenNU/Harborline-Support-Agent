"""M6.1c: AGENT_AUTO_EXECUTE_ACTIONS, the worker's own allowlist of token-free money actions.

Owner decision 3 (verbatim): "AGENT_AUTO_EXECUTE_ACTIONS accepted, empty by default; a test
proves it is parsed like MCP_AUTO_EXECUTE_ACTIONS and that with either list empty no money action
executes without an approval."

Interface fixed for the implementer:
- `common.config.Settings.agent_auto_execute_actions: frozenset[str]`, default empty, parsed by
  the same rule as `mcp_auto_execute_actions` (comma separated, whitespace and empty parts
  dropped; an already-parsed collection is accepted as is);
- `agent.deps.GraphDeps.auto_execute_actions: frozenset[str]`, default empty;
- `agent.deps.check_auto_execute_actions(names) -> frozenset[str]`: the names must be write tools
  of the contract (`policy.sops.registry.WRITE_TOOLS`), else `ValueError` naming
  AGENT_AUTO_EXECUTE_ACTIONS and the unknown names; the worker calls it at start-up and passes its
  result to `GraphDeps(auto_execute_actions=...)`;
- the worker (apps/worker) reads only `agent_auto_execute_actions`; the agent package never reads
  `mcp_auto_execute_actions` (tests/unit/agent/test_m54d_auto_never_without_token.py) and commerce-
  mcp never reads the agent's.
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from common.config import Settings

REPO = Path(__file__).resolve().parents[3]
BASE: dict[str, Any] = {
    "database_url": "postgresql+asyncpg://u:p@h/db",
    "valkey_url": "redis://h:6379/1",
}


def make(**kw: Any) -> Settings:
    return Settings(_env_file=None, **BASE, **kw)  # type: ignore[call-arg, arg-type]


def test_it_is_empty_by_default_and_with_the_variable_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AGENT_AUTO_EXECUTE_ACTIONS", raising=False)
    monkeypatch.delenv("MCP_AUTO_EXECUTE_ACTIONS", raising=False)
    s = make()
    assert s.agent_auto_execute_actions == frozenset()
    assert s.mcp_auto_execute_actions == frozenset()


def test_it_is_a_comma_separated_list_like_the_servers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_AUTO_EXECUTE_ACTIONS", "issue_credit_note, issue_refund")
    assert make().agent_auto_execute_actions == {"issue_credit_note", "issue_refund"}
    monkeypatch.setenv("AGENT_AUTO_EXECUTE_ACTIONS", "")
    assert make().agent_auto_execute_actions == frozenset()
    monkeypatch.setenv("AGENT_AUTO_EXECUTE_ACTIONS", " , ,issue_refund,, ")
    assert make().agent_auto_execute_actions == {"issue_refund"}


def test_the_two_lists_are_independent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_AUTO_EXECUTE_ACTIONS", "issue_credit_note")
    monkeypatch.delenv("AGENT_AUTO_EXECUTE_ACTIONS", raising=False)
    s = make()
    assert s.mcp_auto_execute_actions == {"issue_credit_note"}
    assert s.agent_auto_execute_actions == frozenset()


@settings(max_examples=200, deadline=None)
@given(text=st.text(max_size=80))
def test_any_string_parses_exactly_as_the_mcp_list_does(text: str) -> None:
    s = make(agent_auto_execute_actions=text, mcp_auto_execute_actions=text)
    assert s.agent_auto_execute_actions == s.mcp_auto_execute_actions


@settings(max_examples=100, deadline=None)
@given(
    parts=st.lists(
        st.text(alphabet="abcdefghijklmnopqrstuvwxyz_", min_size=0, max_size=12), max_size=6
    )
)
def test_a_joined_list_parses_to_its_non_empty_stripped_parts(parts: list[str]) -> None:
    raw = ",".join(f" {p} " for p in parts)
    s = make(agent_auto_execute_actions=raw)
    assert s.agent_auto_execute_actions == frozenset(p for p in parts if p)
    assert (
        s.agent_auto_execute_actions == make(mcp_auto_execute_actions=raw).mcp_auto_execute_actions
    )


def test_a_collection_is_accepted_as_it_is_like_the_servers() -> None:
    s = make(agent_auto_execute_actions=["issue_refund"], mcp_auto_execute_actions=["issue_refund"])
    assert s.agent_auto_execute_actions == s.mcp_auto_execute_actions == {"issue_refund"}


# --- the deps and the start-up check -----------------------------------------------------------
def test_the_graph_deps_field_is_empty_by_default() -> None:
    deps = importlib.import_module("agent.deps")
    field = deps.GraphDeps.__dataclass_fields__["auto_execute_actions"]
    assert field.default == frozenset()


def test_the_start_up_check_accepts_write_tools_and_refuses_anything_else() -> None:
    check = importlib.import_module("agent.deps").check_auto_execute_actions
    assert check([]) == frozenset()
    assert check(["issue_credit_note", "issue_refund"]) == {"issue_credit_note", "issue_refund"}
    for bad in (["get_order"], ["issue_credit_note", "wire_money"], ["kb_search"], [""]):
        with pytest.raises(ValueError, match="AGENT_AUTO_EXECUTE_ACTIONS"):
            check(bad)


# --- who reads which list ----------------------------------------------------------------------
def names_in(path: Path) -> set[str]:
    return {
        n.attr if isinstance(n, ast.Attribute) else n.id
        for n in ast.walk(ast.parse(path.read_text("utf-8")))
        if isinstance(n, (ast.Attribute, ast.Name))
    }


def test_the_worker_wires_its_own_list_and_never_the_servers() -> None:
    main = REPO / "apps" / "worker" / "src" / "worker" / "main.py"
    names = names_in(main)
    assert "agent_auto_execute_actions" in names
    assert "check_auto_execute_actions" in names
    for root in ("apps/worker/src", "packages/agent/src"):
        for path in (REPO / root).rglob("*.py"):
            assert "mcp_auto_execute_actions" not in names_in(path), path


def test_commerce_mcp_never_reads_the_agents_list() -> None:
    for path in (REPO / "services" / "commerce-mcp" / "src").rglob("*.py"):
        assert "agent_auto_execute_actions" not in names_in(path), path
