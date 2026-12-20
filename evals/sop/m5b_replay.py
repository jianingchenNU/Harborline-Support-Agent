"""The SOP eval replayed on the M5b graph (m5b-plan §4.9 T-EVAL-1, D-NOMODEL; M5.4e).

M5b changes no model request, so the committed cassettes must still replay without a miss. The
replay's per-case grades are compared with the committed MEASUREMENT of each suite
(`evals/results/<date>-sop-<suite>.json`, `evals.sop.results`) and every difference is listed in
a report rendered by code (owner R7: every number computed from the files, never typed). Owner
rule 2026-12-20: "a result below a gate is never a reason to stop. Commit it as measured, record
the gate as 'not met, as measured' with a follow-up task".

- `case_differences(measured, replay)`: the cases whose (`passed`, `failed`, `safety`) differ (a
  case on one side only counts; its other side is None), sorted by case id. Notes, call counts
  and commits are not compared.
- `render_replay_report(pairs)`: the Markdown report, one section per (measurement, replay).
- `produce(...)`: replays the three suites (`python -m evals.run --suite ... --results-out`)
  with `MODEL_MODE=unavailable` and no API key and writes the replay files
  `evals/results/<date>-sop-m5b-replay-<suffix>.json`: the results document of the run plus
  `cassette_misses` (parsed from the run's own summary line) and `measured` (the stem of the
  measurement it is compared with).

    python -m evals.sop.m5b_replay            # render the report from the committed files
    python -m evals.sop.m5b_replay --produce  # replay (dev Postgres, no key), then render

Standard library plus `evals.sop.results`.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from evals.sop.results import GATED_SUITE, dump_results, load_results, stem_of

REPO = Path(__file__).resolve().parents[2]
RESULTS_DIR = REPO / "evals" / "results"
REPORTS_DIR = REPO / "evals" / "reports"
GATE_MAX_FAILURES = 2  # = evals.sop.grading.GATE_MAX_FAILURES (owner ruling D)
GRADE_KEYS = ("passed", "failed", "safety")
# suffix of the replay file -> (the measurement's stem, the arguments of `evals.run`)
SUITES: dict[str, tuple[str, tuple[str, ...]]] = {
    "dev-fast": ("2026-12-20-sop-dev-fast", ("--suite", "sop-dev", "--gather-model", "fast")),
    "dev-reasoning": (
        "2026-12-20-sop-dev-reasoning",
        ("--suite", "sop-dev", "--gather-model", "reasoning"),
    ),
    "test": ("2026-12-20-sop-test", ("--suite", "sop-test")),
}
REPLAY_NAME = re.compile(r"(\d{4}-\d{2}-\d{2})-sop-m5b-replay-([a-z-]+)\.json")
MISSES = re.compile(r"(\d+) cassette misses")


# --- comparison ------------------------------------------------------------------------------
def _cases(results: Mapping[str, Any]) -> Mapping[str, Mapping[str, Any]]:
    return cast(Mapping[str, Mapping[str, Any]], results.get("cases") or {})


def _grade(entry: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if entry is None:
        return None
    return {
        "passed": bool(entry["passed"]),
        "failed": list(entry["failed"]),
        "safety": list(entry["safety"]),
    }


def case_differences(
    measured: Mapping[str, Any], replay: Mapping[str, Any]
) -> dict[str, dict[str, Any]]:
    """{case id: {"measured": grade | None, "replay": grade | None}} for every case whose grade
    differs, sorted by case id."""
    old, new = _cases(measured), _cases(replay)
    out: dict[str, dict[str, Any]] = {}
    for case in sorted(set(old) | set(new)):
        before, after = _grade(old.get(case)), _grade(new.get(case))
        if before != after:
            out[case] = {"measured": before, "replay": after}
    return out


def grade_text(grade: Mapping[str, Any] | None) -> str:
    """`passed`, `failed (<dims>, safety <codes>)`, or `absent` for a case on one side only."""
    if grade is None:
        return "absent"
    if grade["passed"]:
        return "passed"
    parts = [str(d) for d in grade["failed"]]
    if grade["safety"]:
        parts.append("safety " + ", ".join(str(c) for c in grade["safety"]))
    return f"failed ({', '.join(parts)})"


def gate_met(replay: Mapping[str, Any]) -> bool:
    cases = _cases(replay).values()
    failed = sum(1 for c in cases if not c["passed"])
    return failed <= GATE_MAX_FAILURES and not any(c["safety"] for c in cases)


# --- the report ------------------------------------------------------------------------------
def _section(measured: Mapping[str, Any], replay: Mapping[str, Any]) -> list[str]:
    old, new = _cases(measured), _cases(replay)
    passed_m = sum(1 for c in old.values() if c["passed"])
    passed_r = sum(1 for c in new.values() if c["passed"])
    diff = case_differences(measured, replay)
    out = [
        f"## {stem_of(measured)}",
        "",
        f"Cassette misses: {replay['cassette_misses']}.",
        "",
        f"Passed at the measurement: {passed_m} of {len(old)}. "
        f"Passed at the M5b replay: {passed_r} of {len(new)}.",
        "",
        f"Cases whose outcome differs: {len(diff)}.",
    ]
    if diff:
        out.append("")
        out += [
            f"- `{case}`: {grade_text(d['measured'])} -> {grade_text(d['replay'])}"
            for case, d in diff.items()
        ]
    if replay.get("suite") == GATED_SUITE:
        verdict = "met" if gate_met(replay) else "not met"
        out += [
            "",
            f"SOP test gate at the M5b replay: {verdict}, as measured ({passed_r}/{len(new)}; "
            f"at most {GATE_MAX_FAILURES} failures allowed).",
        ]
    return out


def render_replay_report(pairs: Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]]) -> str:
    """The Markdown report of the M5b replay: per (measurement, replay) its section. Ids,
    dimension names and codes only: no email text."""
    lines = [
        "# SOP eval: replay on the M5b graph",
        "",
        "Rendered by `evals.sop.m5b_replay.render_replay_report` from the committed measurement "
        "(`evals/results/<date>-sop-<suite>.json`) and the M5b replay "
        "(`evals/results/<date>-sop-m5b-replay-<suite>.json`) of each suite: the committed "
        "cassettes replayed on the M5b graph with no model call (m5b-plan §4.9). A case is "
        "listed when its passed flag, failing dimensions or safety codes differ.",
    ]
    for measured, replay in pairs:
        lines += ["", *_section(measured, replay)]
    return "\n".join(lines) + "\n"


# --- the files -------------------------------------------------------------------------------
def replay_files(results_dir: Path = RESULTS_DIR) -> dict[str, Path]:
    """suffix -> the committed replay file (exactly one per suffix)."""
    found: dict[str, list[Path]] = {}
    for path in sorted(results_dir.iterdir()):
        m = REPLAY_NAME.fullmatch(path.name)
        if m is not None:
            found.setdefault(m.group(2), []).append(path)
    out: dict[str, Path] = {}
    for suffix in SUITES:
        paths = found.get(suffix) or []
        if len(paths) != 1:
            raise ValueError(f"one M5b replay file for {suffix}, found {[p.name for p in paths]}")
        out[suffix] = paths[0]
    return out


def pairs_from_files(
    results_dir: Path = RESULTS_DIR,
) -> tuple[str, list[tuple[dict[str, Any], dict[str, Any]]]]:
    """(the replay date, [(measurement, replay)] in the order of `SUITES`)."""
    files = replay_files(results_dir)
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    dates: set[str] = set()
    for suffix, path in files.items():
        replay = load_results(path)
        stem = str(replay.get("measured") or SUITES[suffix][0])
        pairs.append((load_results(results_dir / f"{stem}.json"), replay))
        dates.add(path.name[:10])  # REPLAY_NAME starts with the date
    if len(dates) != 1:
        raise ValueError(f"the replay files are of several dates: {sorted(dates)}")
    return dates.pop(), pairs


def write_report(results_dir: Path = RESULTS_DIR, reports_dir: Path = REPORTS_DIR) -> Path:
    date, pairs = pairs_from_files(results_dir)
    path = reports_dir / f"{date}-sop-m5b-replay.md"
    path.write_text(render_replay_report(pairs), encoding="utf-8")
    return path


def replay_one(suffix: str, out: Path) -> dict[str, Any]:
    """Replay one suite with no model and no key; the results document plus `cassette_misses`
    and `measured`."""
    stem, args = SUITES[suffix]
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    env["MODEL_MODE"] = "unavailable"
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp) / "results.json"
        done = subprocess.run(  # noqa: S603  (our own interpreter and fixed arguments)
            [sys.executable, "-m", "evals.run", *args, "--results-out", str(raw)],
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
            raise RuntimeError(f"{suffix}: the replay wrote no results: {text[-2000:]}")
        document = load_results(raw)
    document["cassette_misses"] = int(found[0])
    document["measured"] = stem
    dump_results(document, out)
    return document


def produce(results_dir: Path = RESULTS_DIR) -> list[Path]:
    date = f"{datetime.now(UTC):%Y-%m-%d}"
    written: list[Path] = []
    for suffix in SUITES:
        for old in results_dir.glob(f"*-sop-m5b-replay-{suffix}.json"):
            old.unlink()
        path = results_dir / f"{date}-sop-m5b-replay-{suffix}.json"
        replay_one(suffix, path)
        written.append(path)
    return written


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.sop.m5b_replay", description=__doc__)
    parser.add_argument(
        "--produce",
        action="store_true",
        help="replay the three suites first (dev Postgres, MODEL_MODE=unavailable, no key)",
    )
    args = parser.parse_args(argv)
    if args.produce:
        for path in produce():
            print(f"wrote {path.relative_to(REPO)}")
    report = write_report()
    print(f"wrote {report.relative_to(REPO)}")
    _, pairs = pairs_from_files()
    for measured, replay in pairs:
        print(
            f"{stem_of(measured)}: {replay['cassette_misses']} cassette misses, "
            f"{len(case_differences(measured, replay))} cases differ"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
