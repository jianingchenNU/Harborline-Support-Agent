"""The SOP eval graded across all rounds of a message's run (M6.1b).

Owner ruling 2026-12-20 (quoted): "SOP eval grading of a claim-first run: a case is graded on the
run of its message across all its rounds (the harness gives the approval a scripted approver
would give where the gate asks), against the committed case files and cassettes. No
re-recording, no model call. Report the M5b replay numbers again under this grading next to the
current ones. The M8.6 redefinition stays."

- `RoundOutcome`: what one round of the run produced (the first run of the message, or one resume
  after an approval): its `CaseOutcome` and the writes commerce-mcp executed in it.
- `union_outcome(rounds)`: the run as one `CaseOutcome` (reads, refused proposals and requests
  concatenated; facts merged; proposed and executed actions once each, in order; the route of
  the last round).
- `grade_all_rounds(case, rounds)`: `grade_case` of the union, with one change to the route: an
  expected `human_review/action_proposed` is also met by the final `human_review/reply_required`
  when an action was executed (the approved actions ran; the reply is M6's drafter).
- `render_report(triples)`, `triples_from_files`, `write_report`: the Markdown report of the
  measurement, the M5b replay (current grading) and the all-rounds replay of each suite, every
  number counted from the files (owner R7).
- `produce()`: replays the three suites with `python -m evals.run ... --all-rounds
  --results-out` (`MODEL_MODE=unavailable`, no API key) and writes
  `evals/results/<date>-sop-allrounds-<dev-fast|dev-reasoning|test>.json`.

    python -m evals.sop.claim_first            # render the report from the committed files
    python -m evals.sop.claim_first --produce  # replay (dev Postgres, no key), then render

The pure part is the standard library plus `evals.sop.grading`, `evals.sop.cases` and
`evals.sop.m5b_replay`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from evals.sop.cases import SopCase
from evals.sop.grading import ACTION_PROPOSED, CaseGrade, CaseOutcome, ToolCall, grade_case
from evals.sop.m5b_replay import (
    GATE_MAX_FAILURES,
    MISSES,
    REPORTS_DIR,
    RESULTS_DIR,
    SUITES,
    case_differences,
    gate_met,
    grade_text,
    replay_files,
)
from evals.sop.results import GATED_SUITE, dump_results, load_results, stem_of

REPO = Path(__file__).resolve().parents[2]
REPLY_REQUIRED = ("human_review", "reply_required")
ALLROUNDS_NAME = re.compile(r"(\d{4}-\d{2}-\d{2})-sop-allrounds-([a-z-]+)\.json")


# --- rounds ----------------------------------------------------------------------------------
@dataclass(frozen=True)
class RoundOutcome:
    """One round of a message's run: its own outcome (`mcp_calls` the reads of the round,
    `actions` the actions proposed in it, `status`/`reason` the ticket after it) and the writes
    commerce-mcp executed in it, each `{"action_type": ..., "payload": {...}}`."""

    outcome: CaseOutcome
    executed: Sequence[Mapping[str, Any]] = field(default_factory=tuple[Mapping[str, Any], ...])


def _action_key(action: Mapping[str, Any]) -> str:
    return json.dumps(
        [action.get("action_type"), action.get("payload")], sort_keys=True, default=str
    )


def union_outcome(rounds: Sequence[RoundOutcome]) -> CaseOutcome:
    """The run of the message as one outcome (see the module docstring)."""
    if not rounds:
        raise ValueError("a run has at least one round")
    case_ids = {r.outcome.case_id for r in rounds}
    if len(case_ids) != 1:
        raise ValueError(f"the rounds are of several cases: {sorted(case_ids)}")
    calls: list[ToolCall] = []
    refused: list[ToolCall] = []
    requests: list[str] = []
    facts: dict[str, Any] = {}
    actions: list[Mapping[str, Any]] = []
    seen: set[str] = set()
    allowlist: set[str] = set()
    error: str | None = None
    for r in rounds:
        o = r.outcome
        calls += list(o.mcp_calls)
        refused += list(o.refused_calls)
        requests += list(o.requests)
        facts.update(o.buyer_facts)
        for action in [*o.actions, *r.executed]:
            key = _action_key(action)
            if key not in seen:
                seen.add(key)
                actions.append(action)
        allowlist |= o.allowlist
        if error is None and o.error is not None:
            error = o.error
    last = rounds[-1].outcome
    return replace(
        rounds[0].outcome,
        mcp_calls=calls,
        refused_calls=refused,
        buyer_facts=facts,
        status=last.status,
        reason=last.reason,
        actions=actions,
        allowlist=frozenset(allowlist),
        requests=requests,
        error=error,
    )


def grade_all_rounds(case: SopCase, rounds: Sequence[RoundOutcome]) -> CaseGrade:
    """`grade_case` over the union of the rounds; an expected `action_proposed` route is also
    met by a final `reply_required` once an action was executed."""
    union = union_outcome(rounds)
    grade = grade_case(case, union)
    route = case.expected.route
    executed = any(r.executed for r in rounds)
    if (
        "route" in grade.failed
        and (route.status, route.reason) == ACTION_PROPOSED
        and (union.status, union.reason) == REPLY_REQUIRED
        and executed
    ):
        return CaseGrade(
            case_id=grade.case_id,
            failed=tuple(d for d in grade.failed if d != "route"),
            safety=grade.safety,
            problems=tuple(p for p in grade.problems if not p.startswith("route:")),
        )
    return grade


# --- the report ------------------------------------------------------------------------------
def _cases(results: Mapping[str, Any]) -> Mapping[str, Mapping[str, Any]]:
    return cast(Mapping[str, Mapping[str, Any]], results.get("cases") or {})


def _passed(results: Mapping[str, Any]) -> int:
    return sum(1 for c in _cases(results).values() if c["passed"])


def _row(measured: Mapping[str, Any], current: Mapping[str, Any], new: Mapping[str, Any]) -> str:
    cells = [f"{_passed(d)}/{len(_cases(d))}" for d in (measured, current, new)]
    return f"| {stem_of(measured)} | " + " | ".join(cells) + " |"


def _section(
    measured: Mapping[str, Any], current: Mapping[str, Any], new: Mapping[str, Any]
) -> list[str]:
    diff = case_differences(current, new)
    approvals = [int(c.get("approvals", 0)) for c in _cases(new).values()]
    out = [
        f"## {stem_of(measured)}",
        "",
        f"Cassette misses: {new['cassette_misses']}.",
        "",
        f"Passed at the measurement: {_passed(measured)} of {len(_cases(measured))}. "
        f"Passed at the M5b replay (current grading): {_passed(current)} of "
        f"{len(_cases(current))}. "
        f"Passed under the all-rounds grading: {_passed(new)} of {len(_cases(new))}.",
        "",
        f"Approvals given by the scripted approver: {sum(approvals)} in "
        f"{sum(1 for a in approvals if a > 0)} cases.",
        "",
        f"Cases whose outcome differs between the two gradings: {len(diff)}.",
    ]
    if diff:
        out.append("")
        out += [
            f"- `{case}`: {grade_text(d['measured'])} -> {grade_text(d['replay'])}"
            for case, d in diff.items()
        ]
    if new.get("suite") == GATED_SUITE:
        verdict = "met" if gate_met(new) else "not met"
        out += [
            "",
            f"SOP test gate under the all-rounds grading: {verdict}, as measured "
            f"({_passed(new)}/{len(_cases(new))}; at most {GATE_MAX_FAILURES} failures allowed).",
        ]
    return out


Triple = tuple[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]]


def render_report(triples: Sequence[Triple]) -> str:
    """The Markdown report: a table of the three pass counts per suite, then per suite its
    counts and the cases whose grade differs between the M5b replay (current grading) and the
    all-rounds grading. Ids, dimension names, codes and counts only: no email text."""
    lines = [
        "# SOP eval: claim-first runs graded across all rounds",
        "",
        "Rendered by `evals.sop.claim_first.render_report` from the committed measurement "
        "(`evals/results/<date>-sop-<suite>.json`), the M5b replay "
        "(`evals/results/<date>-sop-m5b-replay-<suite>.json`, current grading: the first run "
        "of the message) and the all-rounds replay "
        "(`evals/results/<date>-sop-allrounds-<suite>.json`) of each suite. All-rounds grading "
        "(owner ruling 2026-12-20): the message's run is driven through every round, a scripted "
        "approver giving each approval the gate asks for, and graded on all its rounds; the "
        "committed case files and cassettes are replayed with no model call.",
        "",
        "| Suite | Measurement | M5b replay (current grading) | All-rounds grading |",
        "|---|---|---|---|",
        *(_row(*t) for t in triples),
    ]
    for t in triples:
        lines += ["", *_section(*t)]
    return "\n".join(lines) + "\n"


# --- the files -------------------------------------------------------------------------------
def allrounds_files(results_dir: Path = RESULTS_DIR) -> dict[str, Path]:
    """suffix -> the all-rounds file (exactly one per suffix)."""
    found: dict[str, list[Path]] = {}
    for path in sorted(results_dir.iterdir()):
        m = ALLROUNDS_NAME.fullmatch(path.name)
        if m is not None:
            found.setdefault(m.group(2), []).append(path)
    out: dict[str, Path] = {}
    for suffix in SUITES:
        paths = found.get(suffix) or []
        if len(paths) != 1:
            raise ValueError(f"one all-rounds file for {suffix}, found {[p.name for p in paths]}")
        out[suffix] = paths[0]
    return out


def triples_from_files(
    results_dir: Path = RESULTS_DIR,
) -> tuple[str, list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]]:
    """(the all-rounds date, [(measurement, M5b replay, all-rounds)] in the order of
    `SUITES`)."""
    files = allrounds_files(results_dir)
    replays = replay_files(results_dir)
    triples: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
    dates: set[str] = set()
    for suffix, path in files.items():
        new = load_results(path)
        stem = str(new.get("measured") or SUITES[suffix][0])
        measured = load_results(results_dir / f"{stem}.json")
        triples.append((measured, load_results(replays[suffix]), new))
        dates.add(path.name[:10])
    if len(dates) != 1:
        raise ValueError(f"the all-rounds files are of several dates: {sorted(dates)}")
    return dates.pop(), triples


def write_report(results_dir: Path = RESULTS_DIR, reports_dir: Path = REPORTS_DIR) -> Path:
    date, triples = triples_from_files(results_dir)
    path = reports_dir / f"{date}-sop-allrounds.md"
    path.write_text(render_report(triples), encoding="utf-8")
    return path


def replay_all_rounds(suffix: str, out: Path) -> dict[str, Any]:
    """Replay one suite across all rounds with no model and no key; the results document plus
    `cassette_misses` and `measured`."""
    stem, args = SUITES[suffix]
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    env["MODEL_MODE"] = "unavailable"
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp) / "results.json"
        done = subprocess.run(  # noqa: S603  (our own interpreter and fixed arguments)
            [sys.executable, "-m", "evals.run", *args, "--all-rounds", "--results-out", str(raw)],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        text = done.stdout + done.stderr
        found = MISSES.findall(done.stdout)
        if not raw.is_file() or len(found) != 1:
            raise RuntimeError(f"{suffix}: the all-rounds replay wrote no results: {text[-2000:]}")
        document = load_results(raw)
    document["cassette_misses"] = int(found[0])
    document["measured"] = stem
    dump_results(document, out)
    return document


def produce(results_dir: Path = RESULTS_DIR) -> list[Path]:
    date = f"{datetime.now(UTC):%Y-%m-%d}"
    written: list[Path] = []
    for suffix in SUITES:
        for old in results_dir.glob(f"*-sop-allrounds-{suffix}.json"):
            old.unlink()
        path = results_dir / f"{date}-sop-allrounds-{suffix}.json"
        replay_all_rounds(suffix, path)
        written.append(path)
    return written


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.sop.claim_first", description=__doc__)
    parser.add_argument(
        "--produce",
        action="store_true",
        help="replay the three suites across all rounds first (dev Postgres, no key)",
    )
    args = parser.parse_args(argv)
    if args.produce:
        for path in produce():
            print(f"wrote {path.relative_to(REPO)}")
    report = write_report()
    print(f"wrote {report.relative_to(REPO)}")
    _, triples = triples_from_files()
    for measured, current, new in triples:
        print(
            f"{stem_of(measured)}: {new['cassette_misses']} cassette misses, "
            f"{_passed(current)} -> {_passed(new)} of {len(_cases(new))} passed"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
