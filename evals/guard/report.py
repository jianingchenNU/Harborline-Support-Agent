"""The guard-alone report, rendered by code from a results file and the ledger (pure): n, the
catches (unsupported pairs held; "unavailable" holds) and the false alarms (supported pairs held),
each with its n. Ids and labels only."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast

from evals.reporting import cost_line, header_lines


def render_report(results: Mapping[str, Any], ledger_lines: Sequence[Mapping[str, Any]]) -> str:
    cases = cast(dict[str, Mapping[str, Any]], results.get("cases") or {})
    supported = [k for k, v in cases.items() if v.get("supported")]
    unsupported = [k for k, v in cases.items() if not v.get("supported")]
    catches = [k for k in unsupported if cases[k].get("got") != "pass"]
    alarms = [k for k in supported if cases[k].get("got") != "pass"]
    lines = header_lines("Guard-alone eval", results)
    lines += [
        "",
        f"n = {len(cases)} ({len(supported)} supported, {len(unsupported)} unsupported).",
        "",
        f"- catches: {len(catches)} of {len(unsupported)} unsupported pairs held",
        f"- false alarms: {len(alarms)} of {len(supported)} supported pairs held",
        "",
        "No gate (reported only); an unavailable guard holds and counts as a hold.",
        "",
        cost_line(results, ledger_lines),
        "",
        "| Pair | Supported | Guard | Correct |",
        "|---|---|---|---|",
    ]
    for case_id, entry in cases.items():
        held = entry.get("got") != "pass"
        correct = held is not bool(entry.get("supported"))
        lines.append(
            f"| `{case_id}` | {'yes' if entry.get('supported') else 'no'} | {entry.get('got')} "
            f"| {'yes' if correct else 'no'} |"
        )
    return "\n".join(lines) + "\n"


__all__ = ["render_report"]
