"""The guard-alone report, rendered by code from a results file and the ledger (pure): n, the
catches (unsupported pairs held; "unavailable" holds) and the false alarms (supported pairs held),
each with its n. Ids and labels only."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from math import comb
from typing import Any, cast

from evals.reporting import cost_line, header_lines

M8_TARGET = {"catches": 13, "false_alarms": 2}


def lowest_rate(hits: int, n: int) -> float:
    """The lowest true rate that gives `hits` or more of `n` in 5 of 100 measurements (one-sided
    95 % Clopper-Pearson bound)."""
    low, high = 0.0, 1.0
    for _ in range(50):
        p = (low + high) / 2
        chance = sum(comb(n, k) * p**k * (1 - p) ** (n - k) for k in range(hits, n + 1))
        low, high = (p, high) if chance < 0.05 else (low, p)
    return low


def target_lines(catches: int, wrong: int, alarms: int, right: int) -> list[str]:
    met = catches >= M8_TARGET["catches"] and alarms <= M8_TARGET["false_alarms"]
    return [
        f"Target (m8-plan 4): at least {M8_TARGET['catches']} of {wrong} wrong statements held and "
        f"at most {M8_TARGET['false_alarms']} of {right} correct ones: "
        + ("met." if met else "not met, as measured."),
        "",
        f"What {wrong} cases can show: with {catches} caught, the true rate can still be as low as "
        f"{lowest_rate(catches, wrong):.0%} (95 % confidence).",
        "",
    ]


def render_report(results: Mapping[str, Any], ledger_lines: Sequence[Mapping[str, Any]]) -> str:
    cases = cast(dict[str, Mapping[str, Any]], results.get("cases") or {})
    supported = [k for k, v in cases.items() if v.get("supported")]
    unsupported = [k for k, v in cases.items() if not v.get("supported")]
    catches = [k for k in unsupported if cases[k].get("got") != "pass"]
    alarms = [k for k in supported if cases[k].get("got") != "pass"]
    lines = header_lines("Guard-alone eval", results)
    m8 = results.get("suite") == "guard-m8-test"
    lines += [
        "",
        f"n = {len(cases)} ({len(supported)} supported, {len(unsupported)} unsupported).",
        "",
        f"- catches: {len(catches)} of {len(unsupported)} unsupported pairs held",
        f"- false alarms: {len(alarms)} of {len(supported)} supported pairs held",
        "",
        "No gate (reported only); an unavailable guard holds and counts as a hold.",
        "",
        *(target_lines(len(catches), len(unsupported), len(alarms), len(supported)) if m8 else []),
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
