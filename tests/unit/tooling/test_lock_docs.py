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
    lines = [ln for ln in tasks.splitlines() if re.match(r"- \[[ x]\] (?:~~ )?M9\.\d+ ", ln)]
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


def test_the_measured_driver_grace_is_a_named_constant_stated_in_the_docs() -> None:
    """Owner, 2026-12-16: the docs state what was measured against a stalled Postgres, nothing
    tighter — "busy" up to the driver grace after lock_wait for try-lock, commit and the nested
    lock; a stalled unlock up to the same grace after LOCK_RELEASE_TIMEOUT."""
    match = re.search(r"^LOCK_DRIVER_GRACE\s*=\s*([0-9.]+)", STORE.read_text(), re.M)
    assert match, "LOCK_DRIVER_GRACE is not defined in store.py"
    number = re.escape(f"{float(match.group(1)):g}")
    for doc in (_text("contracts", "mcp-tools.md"), _text("plan.md")):
        flat = _flat(doc)
        assert "LOCK_DRIVER_GRACE" in flat
        over = r"(about|up to about|up to)?"
        assert re.search(rf"lock_wait\s*(plus|\+)\s*{over}\s*{number}\s*s", flat)
        assert re.search(rf"LOCK_RELEASE_TIMEOUT\W[^.]{{0,80}}{number}\s*s", flat) or re.search(
            rf"{number}\s*s[^.]{{0,80}}LOCK_RELEASE_TIMEOUT", flat
        ), "the stalled-unlock overshoot after LOCK_RELEASE_TIMEOUT must be stated"
        assert "keepalive" in flat.lower(), "advisory lock release depends on the server noticing"


def test_the_changelog_records_the_lock_known_limitation() -> None:
    flat = _flat(_text("changelog.md"))
    assert re.search(r"[Kk]nown limitation[^.]{0,200}2026-12-16", flat) or re.search(
        r"2026-12-16[^.]{0,200}[Kk]nown limitation", flat
    )
    assert re.search(r"not asserted by an automated test", flat)


def test_m9_5_carries_the_deferred_lock_work() -> None:
    line = next(ln for ln in _text("tasks.md").splitlines() if ln.startswith("- [ ] ~~ M9.5 "))
    low = line.lower()
    assert "tcp proxy" in low or "tcp-proxy" in low
    assert "raw asyncpg" in low
    assert "connect" in low
    assert "deadline" in low
    assert "traceback" in low
