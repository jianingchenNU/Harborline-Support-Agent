"""Produce the M6.3 send_document results and report (owner ruling 2026-12-21).

ONE all-rounds replay per suite at HEAD (`evals.run --all-rounds`, M6.1b: the grading in force)
of the committed cassettes, graded twice: against the case files at
`evals.sop.send_document_rule.OLD_EXPECTATION_REV` (before the ruling) and against the current
ones. For sd-09 and st-10 the rounds and approvals of the committed 2026-12-20 all-rounds files at
that revision are carried as `before`. Writes
`evals/results/2026-12-21-sop-send-document-<dev-fast|dev-reasoning|test>.json` and the report
`evals/reports/2026-12-21-sop-send-document-rule.md` (`send_document_rule.write_report`).

Replay only: no model is called (run with `MODEL_MODE=unavailable` and no API key; a cassette
miss is counted, never recorded). Needs the dev Postgres (`make up`); run from the repository
root:

    MODEL_MODE=unavailable python -m evals.sop.send_document_produce
"""

from __future__ import annotations

import asyncio
import copy
import json
import subprocess
from pathlib import Path
from typing import Any

from agent.llm.cassette import CassetteStore
from common.config import get_settings
from common.time import utcnow
from evals.run import CASSETTE_ROOT, run_sop_suite
from evals.sop.cases import SopCase
from evals.sop.m5b_replay import REPO, REPORTS_DIR, RESULTS_DIR
from evals.sop.results import case_entry, dump_results, results_document
from evals.sop.send_document_rule import (
    CHANGED_CASES,
    OLD_EXPECTATION_REV,
    SUITES,
    results_name,
    write_report,
)
from evals.sop.suite import SopDevSuite, SopSuite, SopTestSuite

ALLROUNDS_BEFORE = "evals/results/2026-12-20-sop-allrounds-{suite}.json"
SPLIT_FILE = {"dev": "evals/sop/dev.jsonl", "test": "evals/sop/test.jsonl"}


def _git(*args: str) -> str:
    done = subprocess.run(  # noqa: S603  (fixed arguments)
        ["git", *args],  # noqa: S607
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout


def old_cases(split: str) -> dict[str, SopCase]:
    """The case file of `split` at `OLD_EXPECTATION_REV`, by id."""
    text = _git("show", f"{OLD_EXPECTATION_REV}:{SPLIT_FILE[split]}")
    cases = [SopCase.model_validate(json.loads(x)) for x in text.splitlines() if x.strip()]
    return {c.id: c for c in cases}


def before_counts(suite: str) -> dict[str, dict[str, int]]:
    """Rounds and approvals of the changed cases in the committed all-rounds file at the old rev."""
    history: dict[str, Any] = json.loads(
        _git("show", f"{OLD_EXPECTATION_REV}:{ALLROUNDS_BEFORE.format(suite=suite)}")
    )
    cases: dict[str, Any] = history["cases"]
    return {
        c: {"rounds": int(cases[c]["rounds"]), "approvals": int(cases[c]["approvals"])}
        for c in CHANGED_CASES
        if c in cases
    }


def _suite(key: str) -> SopSuite:
    suite: SopSuite = SopTestSuite() if key == "test" else SopDevSuite(gather_model=key[4:])
    suite = copy.copy(suite)
    suite.all_rounds = True
    suite.old_cases = old_cases(suite.split)
    return suite


async def produce_one(key: str) -> dict[str, Any]:
    cfg = get_settings()
    suite = _suite(key)
    report = await run_sop_suite(
        suite,
        mode="replay",
        store=CassetteStore(CASSETTE_ROOT),
        model_ids={"fast": cfg.model_fast, "reasoning": cfg.model_reasoning},
        inners={"fast": None, "reasoning": None},
    )
    grades: dict[str, dict[str, Any]] = report.metrics.get("grades") or {}
    before = before_counts(key)
    cases: dict[str, dict[str, Any]] = {}
    for case_id, g in grades.items():
        counts = {"tool_calls": g["tool_calls"], "max_tool_calls": g["max_tool_calls"]}
        entry: dict[str, Any] = {
            "old": case_entry(failed=g["old"]["failed"], safety=g["old"]["safety"], **counts),
            "new": case_entry(failed=g["failed"], safety=g["safety"], **counts),
            "rounds": g["rounds"],
            "approvals": g["approvals"],
            "executed": g["executed"],
        }
        if case_id in before:
            entry["before"] = before[case_id]
        cases[case_id] = entry
    document = results_document(
        suite=report.suite,
        split=suite.split,
        date=f"{utcnow():%Y-%m-%d}",
        mode="replay",
        code_commit=_git("rev-parse", "HEAD").strip(),
        gather_model=str(report.metrics.get("gather_model")),
        model_id=cfg.model_fast,
        reasoning_model_id=cfg.model_reasoning,
        prompt_versions=report.prompt_versions,
        run_ids=[],
        cases=cases,
        problems=report.metrics.get("problems") or {},
    )
    document["cassette_misses"] = len(report.misses)
    document["old_expectation_rev"] = OLD_EXPECTATION_REV
    return document


def produce(results_dir: Path = RESULTS_DIR, reports_dir: Path = REPORTS_DIR) -> list[Path]:
    written: list[Path] = []
    for key in SUITES:
        document = asyncio.run(produce_one(key))
        path = results_dir / results_name(key)
        dump_results(document, path)
        written.append(path)
    written.append(write_report(results_dir, reports_dir))
    return written


def main() -> int:
    for path in produce():
        print(f"wrote {path.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
