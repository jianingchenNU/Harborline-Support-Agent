"""M5.1b: constants and static rules of the durable worker run. No database, no network.

Owner ruling B (2026-12-18): "Lease with fencing. ... the lease duration is stated and exceeds
the longest allowed model call plus the tool timeout."
M5.1 note (M3 gate round 1): "do not hold row locks across model or tool calls once live models
run". Carry-over: "No row lock is held across a model or tool call. A worker killed mid-run
resumes from the checkpoint without repeating a completed tool call (idempotency keys are
derived deterministically from ticket and action)."

Interface fixed here (`agent.runs.lease`): `LEASE_DURATION: timedelta` (5 min),
`MODEL_CALL_TIMEOUT_S` (60), `TOOL_CALL_TIMEOUT_S` (10).
"""

from __future__ import annotations

import ast
import importlib
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
MODEL_OR_TOOL_CALLS = frozenset(
    {
        "find_by_email",  # the contact lookup (a commerce-mcp tool call)
        "classify_text",
        "translate_to_english",
        "describe_image",
        "ainvoke",
        "call_tool",
        "mcp_call_tool",
    }
)


def lease_module() -> Any:
    return importlib.import_module("agent.runs.lease")


def test_the_lease_outlasts_the_longest_model_call_plus_the_tool_timeout() -> None:
    lease = lease_module()
    assert lease.MODEL_CALL_TIMEOUT_S == 60
    assert lease.TOOL_CALL_TIMEOUT_S == 10
    assert timedelta(minutes=5) == lease.LEASE_DURATION
    longest = timedelta(seconds=lease.MODEL_CALL_TIMEOUT_S + lease.TOOL_CALL_TIMEOUT_S)
    assert longest < lease.LEASE_DURATION


def test_lease_api_is_exported() -> None:
    lease = lease_module()
    for name in ("Lease", "LeaseLost", "acquire", "renew", "release"):
        assert hasattr(lease, name), name
    assert issubclass(lease.LeaseLost, Exception)


def test_the_job_no_longer_locks_the_message_row_for_the_run() -> None:
    source = (REPO / "apps" / "worker" / "src" / "worker" / "main.py").read_text(encoding="utf-8")
    assert "with_for_update" not in source


def _functions_with_lock_and_call(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    bad: list[str] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        locks = any(
            (isinstance(n, ast.keyword) and n.arg == "with_for_update")
            or (isinstance(n, ast.Attribute) and n.attr == "with_for_update")
            for n in ast.walk(fn)
        )
        calls = {
            n.value.func.attr
            if isinstance(n.value.func, ast.Attribute)
            else getattr(n.value.func, "id", "")
            for n in ast.walk(fn)
            if isinstance(n, ast.Await) and isinstance(n.value, ast.Call)
        } & MODEL_OR_TOOL_CALLS
        if locks and calls:
            bad.append(f"{path.name}::{fn.name} locks a row and awaits {sorted(calls)}")
    return bad


@pytest.mark.parametrize("root", ["packages/agent/src", "apps/worker/src"])
def test_no_function_takes_a_row_lock_and_makes_a_model_or_tool_call(root: str) -> None:
    bad: list[str] = []
    for path in sorted((REPO / root).rglob("*.py")):
        bad += _functions_with_lock_and_call(path)
    assert bad == []


def test_the_detector_sees_a_violation(tmp_path: Path) -> None:
    """Guards the check above against going blind."""
    sample = tmp_path / "sample.py"
    sample.write_text(
        "async def f(s, m):\n"
        "    await s.refresh(x, with_for_update=True)\n"
        "    await m.ainvoke(1)\n",
        encoding="utf-8",
    )
    assert _functions_with_lock_and_call(sample)
