"""Result files and their names for the M6.4 suites (reply, guard, KB end-to-end).

m6-plan "Evals": every report number is rendered by code from a result file. A results file
(`<results_dir>/<date>-<suite>.json`; a dev round n >= 2: `<date>-<suite>-r<n>.json`, so a later
round never overwrites an earlier one) is the measurement of one recording; a report
(`<reports_dir>/<date>-<suite>.md`) is rendered from it and the ledger lines of its runs.

Schema: `suite`, `split`, `date`, `mode`, `code_commit`, `model_id` (the "fast" model),
`reasoning_model_id`, `prompt_versions` {prompt: version header}, `run_ids` [the ledger runs of
the measurement], `n`, `cases` {case id: suite-specific grades}. Standard library only.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

MICRO_PER_USD = 1_000_000


def result_path(results_dir: Path, date: str, suite: str, round_no: int = 1) -> Path:
    """`<results_dir>/<date>-<suite>.json`; round n >= 2 gets `-r<n>`."""
    if round_no < 1:
        raise ValueError(f"a round is counted from 1, got {round_no}")
    suffix = "" if round_no == 1 else f"-r{round_no}"
    return results_dir / f"{date}-{suite}{suffix}.json"


def report_path(reports_dir: Path, date: str, suite: str, round_no: int = 1) -> Path:
    """`<reports_dir>/<date>-<suite>.md`; round n >= 2 gets `-r<n>` (as `result_path`)."""
    return reports_dir / f"{result_path(reports_dir, date, suite, round_no).stem}.md"


def results_document(
    *,
    suite: str,
    split: str,
    date: str,
    mode: str,
    code_commit: str,
    model_ids: Mapping[str, str],
    prompt_versions: Mapping[str, str],
    run_ids: Sequence[str],
    cases: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    return {
        "suite": suite,
        "split": split,
        "date": date,
        "mode": mode,
        "code_commit": code_commit,
        "model_id": model_ids["fast"],
        "reasoning_model_id": model_ids["reasoning"],
        "prompt_versions": dict(sorted(prompt_versions.items())),
        "run_ids": list(run_ids),
        "n": len(cases),
        "cases": {k: dict(v) for k, v in cases.items()},
    }


def dump_results(results: Mapping[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_results(path: Path) -> dict[str, Any]:
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: a results file is a JSON object")
    results = cast(dict[str, Any], data)
    cases = cast(dict[str, Any], results.get("cases") or {})
    if results.get("n") != len(cases):
        raise ValueError(f"{path}: n is not the number of cases")
    return results


def run_cost_micro_usd(
    run_ids: Sequence[str], ledger_lines: Sequence[Mapping[str, Any]]
) -> int | None:
    """The cost of the measurement's runs: the sum of their ledger `usage` lines (None when the
    results name no run: a replay is not measured)."""
    if not run_ids:
        return None
    runs = set(run_ids)
    return sum(
        int(line.get("cost_micro_usd") or 0)
        for line in ledger_lines
        if line.get("type") == "usage" and line.get("run_id") in runs
    )


def not_blind_lines(
    results: Mapping[str, Any], ledger_lines: Sequence[Mapping[str, Any]]
) -> list[str]:
    """One line when the split was recorded again (an override in the ledger)."""
    runs = results.get("run_ids") or []
    again = [x for x in ledger_lines if x["type"] == "override" and x["run_id"] in runs]
    reason = f"the cases were known. Recorded again, reason: {again[0]['reason']}" if again else ""
    return [f"- NOT BLIND: {reason}"] if again else []


def cost_line(results: Mapping[str, Any], ledger_lines: Sequence[Mapping[str, Any]]) -> str:
    cost = run_cost_micro_usd(list(results.get("run_ids") or []), ledger_lines)
    if cost is None:
        return "Cost: not measured (no ledger run named in the results file)."
    runs = ", ".join(f"`{r}`" for r in results.get("run_ids") or [])
    return f"Cost: USD {cost / MICRO_PER_USD:.4f} (ledger usage of run {runs})."


def header_lines(title: str, results: Mapping[str, Any]) -> list[str]:
    prompts = cast(Mapping[str, str], results.get("prompt_versions") or {})
    versions = ", ".join(f"`{k}` {v}" for k, v in sorted(prompts.items())) or "none"
    return [
        f"# {title}",
        "",
        f"Suite `{results.get('suite')}` ({results.get('split')} split), "
        f"date {results.get('date')}, mode {results.get('mode')}, "
        f"code `{str(results.get('code_commit'))[:12]}`.",
        f"Models: fast `{results.get('model_id')}`, reasoning "
        f"`{results.get('reasoning_model_id')}`. Prompt versions: {versions}.",
    ]


def read_ledger(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


__all__ = [
    "cost_line",
    "dump_results",
    "header_lines",
    "load_results",
    "not_blind_lines",
    "read_ledger",
    "report_path",
    "result_path",
    "results_document",
    "run_cost_micro_usd",
]
