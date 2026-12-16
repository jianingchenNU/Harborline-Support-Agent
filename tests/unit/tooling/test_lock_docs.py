"""Docs for the lock invariant: the give-up margin number, one total lock budget, the M9 lock-pool
task and the line-length of the contract."""

from __future__ import annotations

import re
from pathlib import Path

SPEC = Path(__file__).resolve().parents[3] / "specs" / "001-support-agent"
STORE = Path(__file__).resolve().parents[3] / "services/commerce-mcp/src/commerce_mcp/store.py"


def _text(*parts: str) -> str:
    return SPEC.joinpath(*parts).read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def test_mcp_tools_states_the_give_up_margin_number_of_the_code() -> None:
    match = re.search(r"^LOCK_GIVE_UP_MARGIN\s*=\s*([0-9.]+)", STORE.read_text(), re.M)
    assert match, "LOCK_GIVE_UP_MARGIN is not defined in store.py"
    margin = float(match.group(1))
    doc = _flat(_text("contracts", "mcp-tools.md"))
    number = re.escape(f"{margin:g}")
    assert re.search(rf"lock_wait\s*(plus|\+)\s*{number}\s*s", doc), (
        f"mcp-tools.md must say that busy arrives within lock_wait plus {margin:g} s"
    )


def test_the_lock_wait_is_one_total_budget_in_the_docs() -> None:
    for doc in (_text("contracts", "mcp-tools.md"), _text("plan.md")):
        flat = _flat(doc)
        assert not re.search(r"each[^.]{0,80}at most 10 s", flat), (
            "the lock wait is a total of lock_wait for all locks of a write, not per lock"
        )
        assert re.search(r"(in total|total of|one budget|all (its|of its|the) locks)", flat), (
            "the docs must say the wait is a total over all locks of a write"
        )


def test_tasks_has_a_numbered_m9_lock_pool_task_with_a_tcp_proxy_stall_test() -> None:
    tasks = _text("tasks.md")
    lines = [ln for ln in tasks.splitlines() if re.match(r"- \[[ x]\] M9\.\d+ ", ln)]
    pool = [ln for ln in lines if "lock" in ln.lower() and "pool" in ln.lower()]
    assert pool, "no numbered M9.<n> lock-pool task"
    assert "TCP proxy" in pool[0] or "TCP-proxy" in pool[0]
    assert "stall" in pool[0].lower()


def test_no_prose_line_of_mcp_tools_md_exceeds_100_characters() -> None:
    """Prose wraps at 100; Markdown table rows cannot be wrapped and keep the contract's tables
    (owner: wrap the over-long line, not restructure the tables)."""
    too_long = [
        (n, len(ln))
        for n, ln in enumerate(_text("contracts", "mcp-tools.md").splitlines(), 1)
        if len(ln) > 100 and not ln.lstrip().startswith("|")
    ]
    assert not too_long, f"lines over 100 characters: {too_long}"
