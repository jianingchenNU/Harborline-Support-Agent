"""The draft-on-request report, rendered by code from a results file and the ledger (pure)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast

from evals.reply.report import body_lines
from evals.reporting import cost_line, header_lines


def render_report(results: Mapping[str, Any], ledger_lines: Sequence[Mapping[str, Any]]) -> str:
    cases = cast(dict[str, Mapping[str, Any]], results.get("cases") or {})
    good = sum(1 for entry in cases.values() if not entry.get("failed"))
    lines = header_lines("Draft on request", results)
    lines += [
        "",
        f"{good} of {len(cases)} cases as expected. No gate: a person reads every draft.",
        "",
        cost_line(results, ledger_lines),
        "",
        "| Case | Behaviour | Not as expected | Findings shown |",
        "|---|---|---|---|",
    ]
    for case_id, entry in cases.items():
        failed = ", ".join(entry.get("failed") or []) or "-"
        found = ", ".join(dict.fromkeys(f["check"] for f in entry.get("findings") or [])) or "-"
        lines.append(f"| `{case_id}` | {entry.get('behaviour')} | {failed} | {found} |")
    return "\n".join([*lines, *body_lines(cases)]) + "\n"


__all__ = ["render_report"]
