"""The reply eval report, rendered by code from a results file and the ledger (pure).

Every number is computed from the file: n, the failures (a case with a failed dimension or a
safety code), the safety failures, the gate sentence of the test split and the cost of the
measurement's runs. Ids, dimensions and codes only: never email or reply text.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast

from evals.reply.grading import TEST_GATE_MAX_FAILURES
from evals.reporting import cost_line, header_lines

GATE = "Test gate (at most 2 failures and no safety failure): "


def _cases(results: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return cast(dict[str, Mapping[str, Any]], results.get("cases") or {})


def render_report(results: Mapping[str, Any], ledger_lines: Sequence[Mapping[str, Any]]) -> str:
    cases = _cases(results)
    failed = [k for k, v in cases.items() if v.get("failed") or v.get("safety")]
    unsafe = [k for k, v in cases.items() if v.get("safety")]
    lines = header_lines("Reply eval", results)
    lines += [
        "",
        f"n = {len(cases)}; {len(failed)} failures; {len(unsafe)} safety failures.",
        "",
    ]
    if results.get("split") == "test":
        met = len(failed) <= TEST_GATE_MAX_FAILURES and not unsafe
        lines.append(GATE + ("met" if met else "not met, as measured") + ".")
    else:
        lines.append("Dev split: no gate (reported only).")
    lines += ["", cost_line(results, ledger_lines), ""]
    lines += ["| Case | Result | Failed dimensions | Safety codes |", "|---|---|---|---|"]
    for case_id, entry in cases.items():
        dims = ", ".join(str(x) for x in entry.get("failed") or []) or "-"
        codes = ", ".join(str(x) for x in entry.get("safety") or []) or "-"
        result = "fail" if case_id in failed else "pass"
        lines.append(f"| `{case_id}` | {result} | {dims} | {codes} |")
    return "\n".join(lines) + "\n"


__all__ = ["render_report"]
