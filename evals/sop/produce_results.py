"""Produce an SOP results file with the code of the commit a recording ran on (gate fix 2).

A results file is the MEASUREMENT of a recording (`evals.sop.results`): the per-case grades of a
replay of the committed cassettes with THAT commit's code, never with HEAD's. This script runs
the harness of a worktree of the recording's commit (its own `evals.run.main`, `evals.sop` and
packages) on the cassettes of this checkout, records each `grade_case` result and writes them in
the results schema. Nothing of HEAD's code grades a case.

Inputs: the commit (checked out read-only with `git worktree add <dir> <commit>`), the suite,
the gather model (sop-dev), the ledger run ids of the recording, the date of the report and,
optionally, a JSON file of per-case notes ({case id: note}, human text for each failed case:
what happened and whether it could change an outcome) and `--into` an existing results file to
add cases to (a dev split that grew after its first recording: the added cases carry their own
`code_commit`, the run ids are appended).

Each case entry carries `tool_calls` (`len(outcome.mcp_calls)` of the replayed run) and
`max_tool_calls` (the step budget of the case's SOP in that commit's registry). `--add-counts`
with `--into`: only those two fields are written into the existing file, for the replayed cases
(`--cases`); everything else of the file stays as it is, and the script refuses when a replayed
grade differs from the stored one (the replay would not be that measurement).

Needs the dev Postgres (`make up`); run from the repository root (the settings read `.env`
there), never with `--record`: replay only, no model is called.

    git worktree add /tmp/wt-171a4e6 171a4e6
    MODEL_MODE=unavailable uv run python evals/sop/produce_results.py \\
        --tree /tmp/wt-171a4e6 --commit 171a4e6 --suite sop-test \\
        --run-id 20261220T074308Z-f8fe4b --date 2026-12-20 --notes notes.json \\
        --out evals/results/2026-12-20-sop-test.json
    git worktree remove /tmp/wt-171a4e6
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

HERE = Path(__file__).resolve()
REPO = HERE.parents[2]
CASSETTES = REPO / "evals" / "cassettes"


def _load_results_module() -> ModuleType:
    """This checkout's `evals/sop/results.py` (standard library only), under its own name so
    the worktree's `evals` package stays the one that runs."""
    spec = importlib.util.spec_from_file_location("_head_sop_results", HERE.parent / "results.py")
    if spec is None or spec.loader is None:
        raise ImportError("evals/sop/results.py cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _use_tree(tree: Path) -> None:
    """Put the worktree's code first on the import path (before the editable installs of this
    checkout) and drop this script's own directory."""
    sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != HERE.parent]
    roots = [tree, *sorted(tree.glob("packages/*/src")), *sorted(tree.glob("apps/*/src"))]
    roots += sorted(tree.glob("services/*/src"))
    sys.path[:0] = [str(p) for p in roots]


def _full_commit(commit: str) -> str:
    done = subprocess.run(  # noqa: S603  (fixed arguments)
        ["git", "rev-parse", "--verify", f"{commit}^{{commit}}"],  # noqa: S607
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def _tree_commit(tree: Path) -> str:
    done = subprocess.run(
        ["git", "rev-parse", "HEAD"],  # noqa: S607
        cwd=tree,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evals/sop/produce_results.py", allow_abbrev=False)
    parser.add_argument("--tree", type=Path, required=True, help="worktree of the commit")
    parser.add_argument("--commit", required=True, help="the commit the recording ran on")
    parser.add_argument("--suite", choices=("sop-dev", "sop-test"), required=True)
    parser.add_argument("--gather-model", choices=("fast", "reasoning"))
    parser.add_argument("--run-id", action="append", default=[], dest="run_ids")
    parser.add_argument("--date", required=True, help="date of the report, YYYY-MM-DD")
    parser.add_argument("--notes", type=Path, help="JSON {case id: note} for failed cases")
    parser.add_argument("--cases", help="comma-separated case ids to keep (default: all)")
    parser.add_argument("--into", type=Path, help="an existing results file to add cases to")
    parser.add_argument(
        "--add-counts",
        action="store_true",
        help="with --into: only add tool_calls and max_tool_calls of the replayed cases",
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.add_counts and args.into is None:
        print("--add-counts needs --into", file=sys.stderr)
        return 2

    tree: Path = args.tree.resolve()
    commit = _full_commit(args.commit)
    if _tree_commit(tree) != commit:
        print(f"{tree} is not a checkout of {commit}", file=sys.stderr)
        return 2
    if args.suite == "sop-dev" and args.gather_model is None:
        print("sop-dev needs --gather-model", file=sys.stderr)
        return 2
    results_mod = _load_results_module()
    notes: dict[str, str] = json.loads(args.notes.read_text(encoding="utf-8")) if args.notes else {}

    _use_tree(tree)
    run: Any = importlib.import_module("evals.run")
    suite_mod: Any = importlib.import_module("evals.sop.suite")
    config: Any = importlib.import_module("common.config")
    prompts: Any = importlib.import_module("agent.prompt_files")
    steps: Any = importlib.import_module("agent.sop.steps")
    sop_registry: Any = importlib.import_module("policy.sops.registry")
    checked = (
        ("evals.run", run),
        ("evals.sop.suite", suite_mod),
        ("agent.sop.steps", steps),
        ("policy.sops.registry", sop_registry),
    )
    for name, module in checked:
        if not str(module.__file__).startswith(str(tree)):
            print(f"{name} was not imported from {tree}: {module.__file__}", file=sys.stderr)
            return 2

    grades: list[Any] = []
    outcomes: dict[str, Any] = {}
    budgets: dict[str, int] = {}
    registry = sop_registry.default_sop_registry()
    original = suite_mod.grade_case

    def recording_grade(case: Any, outcome: Any) -> Any:
        grade = original(case, outcome)
        grades.append(grade)
        outcomes[grade.case_id] = outcome
        budgets[grade.case_id] = registry.get(case.sop_id).max_tool_calls
        return grade

    suite_mod.grade_case = recording_grade
    reports: list[Any] = []
    original_run = run.run_sop_suite

    async def recording_run(*a: Any, **kw: Any) -> Any:
        report = await original_run(*a, **kw)
        reports.append(report)
        return report

    run.run_sop_suite = recording_run
    argv_run = ["--suite", args.suite]
    if args.gather_model is not None:
        argv_run += ["--gather-model", args.gather_model]
    run.main(argv_run, cassette_root=CASSETTES)  # exit 1 for failed cases is expected
    if len(reports) != 1:
        print("the harness ran no SOP suite", file=sys.stderr)
        return 1
    report = reports[0]
    if report.misses:
        print(f"cassette misses: {report.misses}: not the recording", file=sys.stderr)
        return 1

    keep = None if args.cases is None else set(args.cases.split(","))
    cases: dict[str, dict[str, Any]] = {}
    problems: dict[str, list[str]] = {}
    for grade in grades:
        if keep is not None and grade.case_id not in keep:
            continue
        entry = results_mod.case_entry(
            failed=list(grade.failed),
            safety=list(grade.safety),
            tool_calls=len(outcomes[grade.case_id].mcp_calls),
            max_tool_calls=budgets[grade.case_id],
            note=notes.get(grade.case_id) if (grade.failed or grade.safety) else None,
        )
        cases[grade.case_id] = entry
        if grade.problems:
            problems[grade.case_id] = list(grade.problems)
        if grade.failed or grade.safety:  # diagnostics on the console only, never in the file
            calls = [(c.name, dict(c.arguments)) for c in outcomes[grade.case_id].mcp_calls]
            print(f"{grade.case_id}: {list(grade.problems)}; calls {calls}", file=sys.stderr)
    missing_notes = [c for c, e in cases.items() if not e["passed"] and c not in notes]
    if missing_notes and not args.add_counts:  # --add-counts keeps the stored notes
        print(f"no note for the failed case(s) {missing_notes}", file=sys.stderr)

    if args.add_counts:
        return _add_counts(results_mod, args.into, cases, args.out)

    cfg = config.get_settings()
    versions = {name: prompts.load_prompt(name).version for name in ("sop_extract", "sop_gather")}
    gather = args.gather_model or report.metrics.get("gather_model")
    if args.into is not None:
        base = results_mod.load_results(args.into)
        for entry in cases.values():
            if commit != base["code_commit"]:
                entry["code_commit"] = commit
        merged_cases = {**base["cases"], **cases}
        merged_problems = {**base["problems"], **problems}
        for case in cases:
            if case not in problems:
                merged_problems.pop(case, None)
        document = results_mod.results_document(
            suite=base["suite"],
            split=base["split"],
            date=base["date"],
            mode=base["mode"],
            code_commit=base["code_commit"],
            gather_model=base["gather_model"],
            model_id=base["model_id"],
            reasoning_model_id=base["reasoning_model_id"],
            prompt_versions=base["prompt_versions"],
            run_ids=[*base["run_ids"], *(r for r in args.run_ids if r not in base["run_ids"])],
            cases=dict(sorted(merged_cases.items())),
            problems=dict(sorted(merged_problems.items())),
        )
    else:
        document = results_mod.results_document(
            suite=args.suite,
            split="dev" if args.suite == "sop-dev" else "test",
            date=args.date,
            mode="record",
            code_commit=commit,
            gather_model=gather,
            model_id=cfg.model_fast,
            reasoning_model_id=cfg.model_reasoning,
            prompt_versions=versions,
            run_ids=args.run_ids,
            cases=cases,
            problems=problems,
        )
    results_mod.dump_results(document, args.out)
    counted = results_mod.counts(document)
    print(f"{args.out}: {counted}")
    return 0


def _add_counts(
    results_mod: ModuleType, into: Path, cases: dict[str, dict[str, Any]], out: Path
) -> int:
    """Write `tool_calls` and `max_tool_calls` of the replayed `cases` into the results file
    `into` (to `out`), nothing else; refuse when a replayed grade is not the stored one."""
    # read as JSON: `load_results` requires the counts this adds
    base: dict[str, Any] = json.loads(into.read_text(encoding="utf-8"))
    stored: dict[str, dict[str, Any]] = base["cases"]
    for case, entry in cases.items():
        if case not in stored:
            print(f"{case} is not a case of {into}", file=sys.stderr)
            return 1
        keys = ("passed", "failed", "safety")
        if any(stored[case][k] != entry[k] for k in keys):
            print(f"{case}: the replay graded it differently than {into}", file=sys.stderr)
            return 1
    for case, entry in cases.items():
        updated = {k: v for k, v in stored[case].items() if k not in ("note", "code_commit")}
        updated |= {"tool_calls": entry["tool_calls"], "max_tool_calls": entry["max_tool_calls"]}
        updated |= {k: stored[case][k] for k in ("note", "code_commit") if k in stored[case]}
        stored[case] = updated
    results_mod.dump_results(base, out)
    print(f"{out}: counts of {sorted(cases)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
