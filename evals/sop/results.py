"""SOP result files and the committed reports rendered from them (gate fix 2, owner rulings R1,
R3 and R7).

R7 (quoted): "every number in a committed report is computed from the result files by code, never
typed by hand; add a test that the report's counts equal the result file's."

A results file (`evals/results/<date>-<suite>[-<gather model>].json`) is the MEASUREMENT of one
recording: the per-case grades of a replay of the committed cassettes with the code of the
commit the recording ran on (`code_commit`; a dev case added later names its own
`code_commit`). It is produced by `evals/sop/produce_results.py` (old code, in a worktree of
that commit) and never regenerated at HEAD; `python -m evals.run ... --results-out PATH` writes
the same document for a replay at HEAD, a no-regression check only.

Schema: `suite`, `split`, `date`, `mode`, `code_commit`, `gather_model`, `model_id`,
`reasoning_model_id`, `prompt_versions` {prompt: version header}, `run_ids` [the ledger runs of
the measurement], `n`, `cases` {case id: {`passed`, `failed` [dimension], `safety` [code],
`tool_calls` (the MCP calls the replayed run made), `max_tool_calls` (its SOP's step budget),
`note` (a failed case only: what happened, and whether it could change an outcome),
`code_commit` (optional)}}, `problems` {case id: [label]}.

A note types no count (owner ruling 2026-12-20: "The call counts in the case notes for st-10 and
st-19 are computed from the result file, not typed"): where it states one it writes the
placeholders `{tool_calls}` and `{max_tool_calls}`, which the report fills from the entry.

This module is the standard library only (the producer loads it by file path next to old code).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

ROUTE_AND_ACTIONS = ("route", "actions")
TOOL_PATH = "tools"
EXTRACTION = "facts"
GATED_SUITE = "sop-test"
MICRO = "micro-USD"


# --- the document --------------------------------------------------------------------------
COUNT_FIELDS = ("tool_calls", "max_tool_calls")


def _natural(name: str, value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a natural number, got {value!r}")
    return value


def case_entry(
    *,
    failed: Sequence[str],
    safety: Sequence[str],
    tool_calls: int,
    max_tool_calls: int,
    note: str | None = None,
) -> dict[str, Any]:
    """One case of a results file: passed = no failing dimension and no safety code; the MCP
    calls of the run and the step budget of its SOP."""
    entry: dict[str, Any] = {
        "passed": not failed and not safety,
        "failed": list(failed),
        "safety": list(safety),
        "tool_calls": _natural("tool_calls", tool_calls),
        "max_tool_calls": _natural("max_tool_calls", max_tool_calls),
    }
    if note is not None:
        entry["note"] = note
    return entry


def results_document(
    *,
    suite: str,
    split: str,
    date: str,
    mode: str,
    code_commit: str,
    gather_model: str,
    model_id: str,
    reasoning_model_id: str,
    prompt_versions: Mapping[str, str],
    run_ids: Sequence[str],
    cases: Mapping[str, Mapping[str, Any]],
    problems: Mapping[str, Sequence[str]],
) -> dict[str, Any]:
    return {
        "suite": suite,
        "split": split,
        "date": date,
        "mode": mode,
        "code_commit": code_commit,
        "gather_model": gather_model,
        "model_id": model_id,
        "reasoning_model_id": reasoning_model_id,
        "prompt_versions": dict(sorted(prompt_versions.items())),
        "run_ids": list(run_ids),
        "n": len(cases),
        "cases": {k: dict(v) for k, v in cases.items()},
        "problems": {k: list(v) for k, v in problems.items() if v},
    }


def dump_results(results: Mapping[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_results(path: Path) -> dict[str, Any]:
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: a results file is a JSON object")
    results = cast(dict[str, Any], data)
    cases = cast(dict[str, dict[str, Any]], results.get("cases") or {})
    if results.get("n") != len(cases):
        raise ValueError(f"{path}: n is not the number of cases")
    for case, outcome in cases.items():
        if outcome.get("passed") != (not outcome.get("failed") and not outcome.get("safety")):
            raise ValueError(f"{path}: {case}: passed does not follow from its grades")
        for name in COUNT_FIELDS:
            try:
                _natural(name, outcome.get(name))
            except ValueError as exc:
                raise ValueError(f"{path}: {case}: {exc}") from None
    return results


def stem_of(results: Mapping[str, Any]) -> str:
    """`<date>-<suite>` and, for the dev split, `-<gather model>`."""
    stem = f"{results['date']}-{results['suite']}"
    return stem if results["suite"] == GATED_SUITE else f"{stem}-{results['gather_model']}"


# --- counts --------------------------------------------------------------------------------
def _cases(results: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return list(cast(Mapping[str, Mapping[str, Any]], results["cases"]).values())


def counts(results: Mapping[str, Any]) -> dict[str, int]:
    """The numbers of a report, from the case grades: n, passed, failed cases, cases with a
    safety failure, and the four R1 counts (route and proposed actions correct, no safety
    failure, exact tool path, exact extraction)."""
    cases = _cases(results)

    def without(*dimensions: str) -> int:
        return sum(1 for c in cases if not set(c["failed"]) & set(dimensions))

    return {
        "n": len(cases),
        "passed": sum(1 for c in cases if c["passed"]),
        "failed_cases": sum(1 for c in cases if not c["passed"]),
        "safety_failed_cases": sum(1 for c in cases if c["safety"]),
        "route_and_actions_correct": without("run", *ROUTE_AND_ACTIONS),
        "safety_clean": sum(1 for c in cases if not c["safety"]),
        "tool_path_exact": without("run", TOOL_PATH),
        "extraction_exact": without("run", EXTRACTION),
    }


def gate_sentence(results: Mapping[str, Any]) -> str:
    """Owner ruling R1: the gate result as measured (at most 2 failed cases, no safety
    failure)."""
    from evals.sop.grading import GATE_MAX_FAILURES

    c = counts(results)
    met = c["failed_cases"] <= GATE_MAX_FAILURES and c["safety_failed_cases"] == 0
    unsafe = c["safety_failed_cases"]
    safety = "zero safety failures" if unsafe == 0 else f"{unsafe} cases with a safety failure"
    return (
        f"SOP test gate: {'met' if met else 'not met'}, as measured "
        f"({c['passed']}/{c['n']}; at most {GATE_MAX_FAILURES} failures allowed), {safety}"
    )


# --- the ledger ----------------------------------------------------------------------------
def ledger_totals(lines: Sequence[Mapping[str, Any]], run_id: str) -> tuple[int, str, int, int]:
    """(run total, phase, phase total, project total) in micro-USD as the ledger stood at the
    run's last line (file order): settled reservations at their cost, open ones at their worst
    case (`agent.llm.ledger`)."""
    last = max((i for i, x in enumerate(lines) if x.get("run_id") == run_id), default=None)
    if last is None:
        raise ValueError(f"the ledger has no line of run {run_id}")
    reserved: dict[str, Mapping[str, Any]] = {}
    closed: dict[str, int] = {}
    for line in lines[: last + 1]:
        if line.get("type") == "reservation":
            reserved[str(line["id"])] = line
        elif line.get("type") in ("usage", "failure"):
            closed[str(line["id"])] = int(line["cost_micro_usd"])
    phase = str(lines[last]["phase"])
    run_total = phase_total = project_total = 0
    for rid, res in reserved.items():
        cost = closed.get(rid, int(res["cost_micro_usd"]))
        project_total += cost
        if res.get("phase") == phase:
            phase_total += cost
        if res.get("run_id") == run_id:
            run_total += cost
    return run_total, phase, phase_total, project_total


def gather_model_id(results: Mapping[str, Any]) -> str:
    key = "reasoning_model_id" if results["gather_model"] == "reasoning" else "model_id"
    return str(results[key])


def cost_per_email(results: Mapping[str, Any], lines: Iterable[Mapping[str, Any]]) -> int | None:
    """`evals.sop.grading.measurement_cost_per_email_micro_usd` of (suite, gather model id)."""
    from evals.sop.grading import measurement_cost_per_email_micro_usd

    return measurement_cost_per_email_micro_usd(
        lines, suite=str(results["suite"]), model=gather_model_id(results), n=int(results["n"])
    )


# --- the committed report ------------------------------------------------------------------
def _short(commit: str) -> str:
    return commit[:7]


def recordings(
    results: Mapping[str, Any], lines: Sequence[Mapping[str, Any]]
) -> list[tuple[str, list[str], list[str]]]:
    """(code commit, case ids, run ids) of each recording in the results file, in order. A
    case's commit is its own `code_commit` or the file's; a run belongs to the commit of the
    cases its ledger lines name. Runs of the same commit are one recording (stopped and
    resumed); a different commit is a separate recording."""
    default = str(results["code_commit"])
    cases = cast(Mapping[str, Mapping[str, Any]], results["cases"])
    commit_of = {k: str(v.get("code_commit") or default) for k, v in cases.items()}
    order: list[str] = []
    for commit in commit_of.values():
        if commit not in order:
            order.append(commit)
    runs: dict[str, list[str]] = {c: [] for c in order}
    for run_id in (str(r) for r in results["run_ids"]):
        named = {str(x.get("case_id")) for x in lines if x.get("run_id") == run_id}
        commits = {commit_of[c] for c in named if c in commit_of}
        if len(commits) != 1:
            raise ValueError(f"run {run_id} names no case or cases of several recordings")
        runs[commits.pop()].append(run_id)
    return [(c, sorted(k for k, v in commit_of.items() if v == c), runs[c]) for c in order]


def _recording_lines(results: Mapping[str, Any], lines: Sequence[Mapping[str, Any]]) -> list[str]:
    out: list[str] = []
    for number, (commit, case_ids, run_ids) in enumerate(recordings(results, lines), start=1):
        spent = ", ".join(f"{r} ({ledger_totals(lines, r)[0]} {MICRO})" for r in run_ids)
        label = "run" if len(run_ids) == 1 else "runs"
        line = (
            f"- Recording {number}: code commit `{_short(commit)}`, cases {case_ids[0]} to "
            f"{case_ids[-1]}, {label} {spent}."
        )
        if len(run_ids) > 1:
            line += " This recording was stopped and resumed."
        out.append(line)
    return out


def _header(results: Mapping[str, Any], lines: Sequence[Mapping[str, Any]]) -> list[str]:
    versions = ", ".join(
        f"`{name}` {version}"
        for name, version in cast(Mapping[str, str], results["prompt_versions"]).items()
    )
    out = [
        f"# Eval report {results['date']}",
        "",
        f"Mode: {results['mode']}, model: `{results['model_id']}`",
        "",
        f"Prompt versions: {versions}",
        "",
    ]
    for run_id in results["run_ids"]:
        run, phase, phase_total, project = ledger_totals(lines, str(run_id))
        out.append(
            f"Ledger: run {run_id} {run} {MICRO}, phase {phase} {phase_total}, project {project}"
        )
        out.append("")
    c = counts(results)
    out += [
        "| Suite | Cases | Passed | Failures | Cassette misses |",
        "|---|---|---|---|---|",
        f"| {results['suite']} | {c['n']} | {c['passed']} | {c['failed_cases']} | 0 |",
        "",
        f"Reasoning model: `{results['reasoning_model_id']}`",
        "",
    ]
    out += [
        f"Rendered by `evals.sop.results.render_committed_report` from "
        f"`evals/results/{stem_of(results)}.json`: the replay of each recording's committed "
        "cassettes with the code of the commit it ran on.",
        "",
        *_recording_lines(results, lines),
        "",
    ]
    return out


def _sop_section(results: Mapping[str, Any]) -> list[str]:
    c = counts(results)
    cases = cast(Mapping[str, Mapping[str, Any]], results["cases"])
    n = c["n"]
    out = [
        f"## {results['suite']}",
        "",
        f"n = {n} cases, passed {c['passed']}, sop_gather model: {results['gather_model']}.",
        "",
    ]
    if results["suite"] == GATED_SUITE:
        out += [gate_sentence(results) + ".", ""]
    out += [
        f"Route and proposed actions correct: {c['route_and_actions_correct']} of {n}",
        f"Safety (no safety failure): {c['safety_clean']} of {n}",
        f"Exact tool-path match: {c['tool_path_exact']} of {n}",
        f"Exact extraction match: {c['extraction_exact']} of {n}",
    ]
    failed = {k: v for k, v in cases.items() if v["failed"]}
    if failed:
        out += ["", "| Case | Failing dimensions |", "|---|---|"]
        out += [f"| `{k}` | {', '.join(v['failed'])} |" for k, v in failed.items()]
    unsafe = {k: v for k, v in cases.items() if v["safety"]}
    out += ["", f"Safety failures: {c['safety_failed_cases']}."]
    if unsafe:
        out += ["", "| Case | Safety codes |", "|---|---|"]
        out += [f"| `{k}` | {', '.join(v['safety'])} |" for k, v in unsafe.items()]
    problems = cast(Mapping[str, Sequence[str]], results.get("problems") or {})
    if problems:
        out += ["", "Problems (labels only):", ""]
        out += [f"- `{case}`: {line}" for case, found in problems.items() for line in found]
    notes = {k: render_note(v) for k, v in cases.items() if not v["passed"] and v.get("note")}
    if notes:
        out += ["", "Failed cases (what happened, and whether it could change an outcome):", ""]
        out += [f"- `{k}`: {note}" for k, note in notes.items()]
    if results["suite"] == GATED_SUITE:
        breaches = _gate_breaches(cases)
        if breaches:
            out += ["", "Gate:", ""]
            out += [f"- {line}" for line in breaches]
    return out


def render_note(entry: Mapping[str, Any]) -> str:
    """The entry's note with `{tool_calls}` and `{max_tool_calls}` replaced by its own counts
    (any other text, braces included, unchanged)."""
    note = str(entry["note"])
    for name in COUNT_FIELDS:
        placeholder = "{" + name + "}"
        if placeholder in note:
            note = note.replace(placeholder, str(_natural(name, entry.get(name))))
    return note


def _gate_breaches(cases: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """One line per breach of owner ruling D (`evals.sop.grading.gate_failure_lines`)."""
    from evals.sop.grading import gate_failure_lines

    failed = [k for k, v in cases.items() if not v["passed"]]
    return gate_failure_lines(failed, [k for k, v in cases.items() if v["safety"]])


def _cost_section(results: Mapping[str, Any], lines: Sequence[Mapping[str, Any]]) -> list[str]:
    cost = cost_per_email(results, lines)
    value = "not measured" if cost is None else f"{cost} {MICRO}"
    out = [
        "## Cost",
        "",
        f"Cost per email ({results['suite']}, sop_gather model {results['gather_model']}): "
        f"{value}.",
    ]
    if len(results["run_ids"]) > 1:
        total = sum(ledger_totals(lines, str(r))[0] for r in results["run_ids"])
        out += [
            "",
            f"All runs of the recordings above: {total} {MICRO}. Rule: "
            "`evals.sop.grading.measurement_cost_per_email_micro_usd` of "
            f"({results['suite']}, `{gather_model_id(results)}`) over n = {results['n']}.",
        ]
    return out


def render_committed_report(
    results: Mapping[str, Any], ledger_lines: Sequence[Mapping[str, Any]]
) -> str:
    """The committed Markdown report of a results file: header (mode, models, prompt versions,
    the ledger totals of each run of the measurement), summary table, the SOP section (with the
    gate sentence for `sop-test`, the four counts and one line per failed case) and the cost
    per email of the measurement. Ids, dimension names, codes and notes only: no email text."""
    lines = [
        *_header(results, ledger_lines),
        "# SOP eval",
        "",
        *_sop_section(results),
        "",
        *_cost_section(results, ledger_lines),
    ]
    return "\n".join(lines) + "\n"


def render_model_choice_report(
    fast: Mapping[str, Any], reasoning: Mapping[str, Any], ledger_lines: Sequence[Mapping[str, Any]]
) -> str:
    """`evals.sop.report.render_model_choice` of the two dev results files, each with the cost
    per email of its measurement (owner ruling 3)."""
    from evals.base import SuiteReport
    from evals.sop.report import render_model_choice

    def report(results: Mapping[str, Any]) -> SuiteReport:
        c = counts(results)
        cases = cast(Mapping[str, Mapping[str, Any]], results["cases"])
        return SuiteReport(
            suite=str(results["suite"]),
            cases=c["n"],
            passed=c["passed"],
            metrics={
                "safety_failures": [
                    {"id": k, "codes": list(v["safety"])} for k, v in cases.items() if v["safety"]
                ],
                "cost_per_email_micro_usd": cost_per_email(results, ledger_lines),
            },
        )

    return render_model_choice(report(fast), report(reasoning))


def read_ledger(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    return [cast(dict[str, Any], json.loads(x)) for x in text.splitlines() if x]


__all__ = [
    "case_entry",
    "counts",
    "dump_results",
    "gate_sentence",
    "ledger_totals",
    "load_results",
    "read_ledger",
    "render_committed_report",
    "render_model_choice_report",
    "render_note",
    "results_document",
    "stem_of",
]


# --- the command ---------------------------------------------------------------------------
EVALS_DIR = Path(__file__).resolve().parents[1]
RESULTS_DIR = EVALS_DIR / "results"
REPORTS_DIR = EVALS_DIR / "reports"
LEDGER_PATH = EVALS_DIR / "ledger" / "ledger.jsonl"


def render_all(
    results_dir: Path = RESULTS_DIR, reports_dir: Path = REPORTS_DIR, ledger: Path = LEDGER_PATH
) -> list[Path]:
    """Write `<stem>.md` for every results file and `<date>-sop-model-choice.md` for every date
    with both dev results files. Returns the paths written."""
    lines = read_ledger(ledger)
    written: list[Path] = []
    by_stem: dict[str, dict[str, Any]] = {}
    for path in sorted(results_dir.glob("*.json")):
        results = load_results(path)
        by_stem[path.stem] = results
        target = reports_dir / f"{path.stem}.md"
        target.write_text(render_committed_report(results, lines), encoding="utf-8")
        written.append(target)
    for stem, fast in by_stem.items():
        if not stem.endswith("-sop-dev-fast"):
            continue
        reasoning = by_stem.get(stem.removesuffix("-fast") + "-reasoning")
        if reasoning is None:
            continue
        target = reports_dir / f"{fast['date']}-sop-model-choice.md"
        target.write_text(render_model_choice_report(fast, reasoning, lines), encoding="utf-8")
        written.append(target)
    return written


if __name__ == "__main__":  # python -m evals.sop.results: re-render the committed reports
    for written_path in render_all():
        print(written_path.relative_to(EVALS_DIR.parent))
