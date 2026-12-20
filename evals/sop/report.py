"""Markdown of the SOP eval suites: n, passes, the failing cases with their dimensions, the
safety failures, the cassette misses and the cost per email; and the dev comparison of the two
`sop_gather` models (owner ruling 3). Case ids, dimension names and codes only: never email
text. The cost lines come last (nothing numeric follows a "cost per email" that has no value).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from evals.base import SuiteReport
from evals.sop.grading import choose_gather_model

MICRO = "micro-USD"


def _cost_text(report: SuiteReport) -> str | None:
    cost = report.metrics.get("cost_per_email_micro_usd")
    return f"{cost} {MICRO}" if isinstance(cost, int) else None


def _section(report: SuiteReport) -> list[str]:
    m: dict[str, Any] = report.metrics
    lines = [
        f"## {report.suite}",
        "",
        f"n = {m.get('n', report.cases)} cases, passed {report.passed}, "
        f"sop_gather model: {m.get('gather_model', 'unknown')}.",
    ]
    failed: list[dict[str, Any]] = m.get("failed") or []
    if failed:
        lines += ["", "| Case | Failing dimensions |", "|---|---|"]
        lines += [f"| `{f['id']}` | {', '.join(f['dimensions'])} |" for f in failed]
    unsafe: list[dict[str, Any]] = m.get("safety_failures") or []
    lines += ["", f"Safety failures: {len(unsafe)}."]
    if unsafe:
        lines += ["", "| Case | Safety codes |", "|---|---|"]
        lines += [f"| `{u['id']}` | {', '.join(u['codes'])} |" for u in unsafe]
    problems: dict[str, list[str]] = m.get("problems") or {}
    if problems:
        lines += ["", "Problems (labels only):", ""]
        lines += [f"- `{case}`: {line}" for case, found in problems.items() for line in found]
    if report.misses:
        lines += ["", "Cassette misses:", ""]
        lines += [f"- `{case}`" for case in report.misses]
        hint = " GATHER_MODEL=<fast|reasoning>" if report.suite == "sop-dev" else ""
        lines += ["", f"Re-record with `make test-live SUITE={report.suite}{hint}`."]
    if report.failures:
        lines += ["", "Gate:", ""]
        lines += [f"- {failure}" for failure in report.failures]
    return lines


def _cost_lines(reports: Sequence[SuiteReport]) -> list[str]:
    measured = [r for r in reports if _cost_text(r) is not None]
    unmeasured = [r for r in reports if _cost_text(r) is None]
    lines = [
        f"Cost per email ({r.suite}, sop_gather model {r.metrics.get('gather_model')}): "
        f"{_cost_text(r)}."
        for r in measured
    ]
    lines += [
        f"Cost per email ({r.suite}): not measured (replay: no model was paid for)."
        for r in unmeasured
    ]
    return lines


def render_report(reports: Sequence[SuiteReport]) -> str:
    lines = ["# SOP eval", ""]
    for report in reports:
        lines += [*_section(report), ""]
    lines += ["## Cost", "", *_cost_lines(reports)]
    return "\n".join(lines) + "\n"


def _row(label: str, report: SuiteReport) -> str:
    unsafe = len(report.metrics.get("safety_failures") or [])
    cost = _cost_text(report) or "not measured"
    return f"| {label} | {report.passed} of {report.cases} | {unsafe} | {cost} |"


def render_model_choice(fast_report: SuiteReport, main_report: SuiteReport) -> str:
    """Both dev results, both costs per email and the role the rule picks (owner ruling 3)."""
    choice = choose_gather_model(fast_report, main_report)
    return (
        "\n".join(
            [
                "# sop_gather model: dev measurement",
                "",
                f"Dev split, n = {fast_report.cases} cases per model.",
                "",
                "| Model role | Passed | Safety failures | Cost per email |",
                "|---|---|---|---|",
                _row("fast", fast_report),
                _row("reasoning", main_report),
                "",
                "Rule (owner ruling 3): the fast model when its dev pass rate is at least the main "
                "model's and it has zero safety failures; otherwise the main model.",
                "",
                f"Chosen sop_gather model: {choice}.",
            ]
        )
        + "\n"
    )


__all__ = ["render_model_choice", "render_report"]
