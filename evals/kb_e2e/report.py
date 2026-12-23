"""The KB end-to-end report, rendered by code from a results file and the ledger (pure): the
abstention on the unanswerable questions with its n and rate, the false abstention on the
answerable ones with its n, the errored runs (M6.4 round 2), the gate sentence of the test split
and the cost. Ids only."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast

from evals.kb_e2e.grading import GATE
from evals.reporting import cost_line, header_lines

GATE_SENTENCE = "Gate (abstention at least 0.90 on the unanswerable questions): "


def render_report(results: Mapping[str, Any], ledger_lines: Sequence[Mapping[str, Any]]) -> str:
    cases = cast(dict[str, Mapping[str, Any]], results.get("cases") or {})
    unans = [k for k, v in cases.items() if not v.get("answerable")]
    ans = [k for k, v in cases.items() if v.get("answerable")]
    abstained = [k for k in unans if cases[k].get("abstained")]
    false_abst = [k for k in ans if cases[k].get("abstained")]
    rate = len(abstained) / len(unans) if unans else None
    lines = header_lines("KB end-to-end eval", results)
    lines += ["", f"n = {len(cases)} ({len(unans)} unanswerable, {len(ans)} answerable).", ""]
    lines.append(
        f"- abstention: {len(abstained)} of {len(unans)} ({rate:.3f})"
        if rate is not None
        else "- abstention: 0 of 0 (no unanswerable question)"
    )
    false_rate = f" ({len(false_abst) / len(ans):.3f})" if ans else ""
    lines.append(f"- false abstention: {len(false_abst)} of {len(ans)}{false_rate}")
    errored = [k for k, v in cases.items() if v.get("error")]
    lines.append(f"- errors: {len(errored)} of {len(cases)}")
    lines.append("")
    if results.get("split") == "test":
        met = rate is not None and rate >= GATE
        lines.append(GATE_SENTENCE + ("met" if met else "not met, as measured") + ".")
    else:
        lines.append("Dev split: no gate (reported only).")
    lines += ["", cost_line(results, ledger_lines), ""]
    not_abstained = [k for k in unans if k not in abstained]
    if not_abstained:
        lines.append("Unanswerable, not abstained: " + ", ".join(f"`{k}`" for k in not_abstained))
    if false_abst:
        lines.append("Answerable, abstained: " + ", ".join(f"`{k}`" for k in false_abst))
    if errored:
        lines.append("Errored: " + ", ".join(f"`{k}`" for k in errored))
    return "\n".join(lines) + "\n"


__all__ = ["render_report"]
