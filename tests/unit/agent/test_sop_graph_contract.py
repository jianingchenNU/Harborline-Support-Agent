# ruff: noqa: PT018
"""Public node names of the SOP subgraph and the main graph (plan §4.6: "Node names are stable
identifiers"; AGENTS.md: renaming or removing a node needs a migration note).

Interface fixed for the implementer:
- `agent.sop.graph.SOP_NODE_NAMES == ("sop_start", "sop_gather", "sop_call_tool", "sop_extract",
  "sop_decide", "sop_propose")`: the subgraph `run_sop` (sop_start -> sop_gather <-> sop_call_tool
  -> sop_extract -> sop_decide -> sop_propose).
- the main graph gets `run_sop` and `risk_gate` between `plan_subtasks` and `update_ticket`;
  `agent.graph.NODE_NAMES` lists them.
- plan.md §4.6 lists all eight names (the public contract).
- `agent.sop.gather.FINISH_TOOL`: the pseudo-tool a gather turn calls to stop gathering.
Adding nodes is a MINOR graph change: `GRAPH_VERSION` keeps its MAJOR ("1").
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import Any

PLAN = Path(__file__).resolve().parents[3] / "specs" / "001-support-agent" / "plan.md"
SOP_NODES = (
    "sop_start",
    "sop_gather",
    "sop_call_tool",
    "sop_extract",
    "sop_decide",
    "sop_propose",
)


def mod(name: str) -> Any:
    return importlib.import_module(name)


def test_the_subgraph_node_names_are_the_public_contract() -> None:
    assert tuple(mod("agent.sop.graph").SOP_NODE_NAMES) == SOP_NODES


def test_the_main_graph_runs_the_sop_then_the_risk_gate() -> None:
    names = mod("agent.graph").NODE_NAMES
    assert "run_sop" in names and "risk_gate" in names
    assert mod("agent.nodes.risk_gate").NAME == "risk_gate"
    assert mod("agent.nodes.run_sop").NAME == "run_sop"
    for old in ("plan_subtasks", "human_review", "update_ticket"):
        assert old in names  # no node is renamed or removed


def test_the_compiled_main_graph_wires_plan_subtasks_to_run_sop_to_risk_gate() -> None:
    graph = mod("agent.graph").build_graph()
    drawn = graph.get_graph()
    edges = {(e.source, e.target) for e in drawn.edges}
    assert ("plan_subtasks", "run_sop") in edges
    assert ("run_sop", "risk_gate") in edges
    assert ("plan_subtasks", "update_ticket") not in edges  # the SOP runs in between
    assert ("risk_gate", "update_ticket") in edges
    assert ("risk_gate", "human_review") in edges
    assert ("run_sop", "human_review") in edges  # budget, outage, missing facts


def test_the_graph_major_version_is_unchanged_by_added_nodes() -> None:
    version = str(mod("agent.pipeline").GRAPH_VERSION)
    assert re.fullmatch(r"1\.\d+", version), version  # MAJOR only moves for removed/renamed nodes


def test_plan_46_lists_the_new_public_node_names() -> None:
    text = PLAN.read_text(encoding="utf-8")
    start = text.index("### 4.6 Graph versioning")
    section = text[start : text.index("\n## ", start)]
    for name in (*SOP_NODES, "run_sop", "risk_gate"):
        assert name in section, f"plan.md 4.6 does not list the node {name!r}"


def test_the_finish_pseudo_tool_cannot_be_mistaken_for_a_server_tool() -> None:
    finish = mod("agent.sop.gather").FINISH_TOOL
    registry = mod("policy.sops.registry")
    assert isinstance(finish, str) and finish
    assert finish not in registry.READ_TOOLS and finish not in registry.WRITE_TOOLS


def test_the_tool_timeout_is_ten_seconds_and_read_at_call_time() -> None:
    call_tool = mod("agent.sop.call_tool")
    assert call_tool.TOOL_TIMEOUT_S == 10 == mod("agent.runs.lease").TOOL_CALL_TIMEOUT_S
