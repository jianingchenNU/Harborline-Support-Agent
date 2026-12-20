"""Eval runner (M3.7): `python -m evals.run [--suite NAME] [--record] [--report PATH]
[--split-report PATH] [--gather-model fast|reasoning]`.

Default is offline replay from the committed cassettes (`make eval`): a case whose request has
no cassette is a failure that names the case and the command to re-record it. `--record`
(`make test-live SUITE=...`, the only live door) fills missing cassettes through the real
model behind the cost ledger. The caps are `Caps()` and the ledger phase is `CURRENT_PHASE`:
no flag and no environment variable changes either.

`--results-out PATH` (one SOP suite): also write the per-case grades of this run in the results
schema of `evals.sop.results` (gate fix 2). A replay at HEAD is a no-regression check; the
committed results files are the measurement, produced at each recording's own commit
(`evals/sop/produce_results.py`).

A run is green when no suite reports a failure or a cassette miss. `passed` may be lower than
`cases` in a Bitext suite: `passed` counts the correct utterances. `bitext-test` fails when its
accuracy is below the threshold; `bitext-dev` has no threshold and is only reported.

`--split-report PATH` (replay of every suite only; not with `--suite` or `--record`) also writes
the combined Bitext report: dev sample under prompt 2 (frozen), dev and test sample under the
current prompt. It is not written, and the run exits 1, when `bitext-dev` or `bitext-test` has
a cassette miss or a case that could not be classified.

SOP suites (M5.3: `sop-dev`, `sop-test`) run only when named with `--suite` (they need the dev
Postgres: `make up`, `make migrate`). They get a cassette model per role, "fast"
(`Settings.model_fast`) and "reasoning" (`Settings.model_reasoning`), on one cassette store, one
mode and, when recording, one ledger. `--gather-model fast|reasoning` (only with
`--suite sop-dev`; owner ruling 3: the dev split is recorded with both models) names the role
that answers `sop_gather`; without it the registry's `gather_model` does. The report states n,
the failing cases, the safety failures, the misses and the cost per email of the run, from the
ledger usage lines of this run only (not measured in replay). A recording that reaches the run
cap stops with exit 4; running the same command again replays what was recorded (free) and
records the rest under a new run id.

A recording of an SOP split whose results file is committed (`<results_dir>/<date>-sop-test.json`,
`<date>-sop-dev-<role>.json`; `RESULTS_DIR` by default) is refused with exit 2 before anything is
built or written (owner ruling 2026-12-20), unless `--allow-rerecord --rerecord-reason TEXT`
(`make test-live ... ALLOW_RERECORD=1 RERECORD_REASON=...`) is given: then one ledger line of
type `override` is written before any reservation. Replay is never refused.

Exit codes: 0 green, 1 failures or cassette misses, 2 usage (unknown suite),
3 ANTHROPIC_API_KEY missing, 4 budget refused.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import re
import secrets
import subprocess
import sys
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Any, Literal

from langchain_core.language_models import BaseChatModel

from agent.llm.cassette import DEFAULT_MAX_TOKENS, CassetteChatModel, CassetteStore
from agent.llm.ledger import CURRENT_PHASE, BudgetRefused, Ledger
from agent.llm.live import LiveKeyMissing, build_live_model
from agent.llm.prices import PriceTable
from agent.llm.router import ROLES, ModelRole, thinking_off_variant
from common.config import Settings, get_settings
from common.time import utcnow
from evals.base import Suite, SuiteReport
from evals.sop.grading import cost_per_email_micro_usd
from evals.sop.report import render_report
from evals.sop.results import case_entry, dump_results, results_document
from evals.sop.suite import GATHER_ROLES, SopDevSuite, SopSuite, SopTestSuite

EVALS_DIR = Path(__file__).resolve().parent
CASSETTE_ROOT = EVALS_DIR / "cassettes"
LEDGER_PATH = EVALS_DIR / "ledger" / "ledger.jsonl"
PRICES_PATH = EVALS_DIR / "ledger" / "prices.yaml"
RESULTS_DIR = EVALS_DIR / "results"

# The ledger phase of every recording run is `agent.llm.ledger.CURRENT_PHASE` (re-exported
# here). Changing the phase or a cap is a code change the owner reviews: there is no
# command-line option and no environment variable for either.

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_NO_KEY, EXIT_BUDGET = 0, 1, 2, 3, 4


# Registered suites: `classifier`, `bitext-dev` and `bitext-test` (M3.9), filled by
# `_register_suites` below. The name `bitext` is retired (owner ruling 2026-12-17).
SUITES: dict[str, Suite] = {}

InnerFactory = Callable[..., BaseChatModel]


async def run_suite(
    suite: Suite,
    *,
    mode: Literal["replay", "record"],
    store: CassetteStore,
    model_id: str,
    inner: BaseChatModel | None = None,
    ledger: Ledger | None = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> SuiteReport:
    """Run one suite on a cassette model. Cassette misses are collected by the model, so they
    are reported even when the suite catches the exception per case and keeps going."""
    model = CassetteChatModel(
        model_id, store, mode=mode, inner=inner, ledger=ledger, max_tokens=max_tokens
    )
    report = await suite.run(model)
    report.misses = list(dict.fromkeys([*report.misses, *model.misses]))
    return report


SOP_SUITE_NAMES = frozenset({"sop-dev", "sop-test"})


def _run_usage_lines(ledger: Ledger) -> list[dict[str, Any]]:
    """The ledger lines of this run (the file is the ledger's own: append-only JSON lines)."""
    if not ledger.path.exists():
        return []
    rows = [json.loads(x) for x in ledger.path.read_text(encoding="utf-8").splitlines() if x]
    return [r for r in rows if r.get("run_id") == ledger.run_id]


async def run_sop_suite(
    suite: SopSuite,
    *,
    mode: Literal["replay", "record"],
    store: CassetteStore,
    model_ids: dict[str, str],
    inners: dict[str, BaseChatModel | None],
    ledger: Ledger | None = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    thinking_off_inner: Callable[[ModelRole], BaseChatModel] | None = None,
) -> SuiteReport:
    """Run an SOP suite on one cassette model per role (one store, one mode, one ledger). The
    misses of all models are reported; the cost per email comes from this run's usage and
    failure lines (None in replay).

    `sop_gather` asks for its role's thinking-off model (SOP dev tuning 2):
    `agent.llm.router.thinking_off_variant` of the role's cassette model, built on first use.
    Where the thinking-off form is the role's default (claude-haiku-5-5 on "fast") it is the
    same model; otherwise its cassette key covers the form, and in record mode its client is
    `thinking_off_inner(role)` (a client built with the form)."""
    fast, reasoning = (
        CassetteChatModel(
            model_ids[role],
            store,
            mode=mode,
            inner=inners[role],
            ledger=ledger,
            max_tokens=max_tokens,
        )
        for role in ("fast", "reasoning")
    )
    plain: dict[ModelRole, CassetteChatModel] = {"fast": fast, "reasoning": reasoning}
    variants: dict[ModelRole, CassetteChatModel] = {}

    def variant(role: ModelRole) -> BaseChatModel:
        if role not in variants:
            build = thinking_off_inner
            inner = None if build is None else partial(build, role)
            variants[role] = thinking_off_variant(plain[role], role, inner=inner)
        return variants[role]

    configured = copy.copy(suite)  # the registered suite stays as it is
    configured.thinking_off = {role: partial(variant, role) for role in ROLES}
    report = await configured.run(fast, reasoning=reasoning)
    models = list({id(m): m for m in [fast, reasoning, *variants.values()]}.values())
    report.misses = list(dict.fromkeys([*report.misses, *(m for x in models for m in x.misses)]))
    report.metrics["cost_per_email_micro_usd"] = (
        None
        if ledger is None
        else cost_per_email_micro_usd(
            _run_usage_lines(ledger), n=report.cases, suite=report.suite, run_id=ledger.run_id
        )
    )
    return report


def _new_run_id() -> str:
    return f"{utcnow():%Y%m%dT%H%M%SZ}-{secrets.token_hex(3)}"


def _ledger_totals(ledger: Ledger) -> str:
    return (
        f"run {ledger.run_id} {ledger.run_total()} micro-USD, "
        f"phase {ledger.phase} {ledger.phase_total()}, project {ledger.project_total()}"
    )


def _metric_lines(r: SuiteReport) -> list[str]:
    """Markdown for the suite-specific numbers (ids and labels only, never utterance text)."""
    metrics: dict[str, Any] = r.metrics
    if "accuracy" not in metrics:
        return []
    lines = ["", f"## {r.suite}: accuracy", ""]
    threshold = metrics.get("threshold")
    lines.append(
        f"Overall accuracy: {metrics['accuracy']:.3f} ({r.passed} of {r.cases})"
        + (
            f", threshold {threshold:.2f}."
            if isinstance(threshold, float)
            else ", no threshold (reported only)."
        )
    )
    per_intent: dict[str, float] = metrics.get("per_intent") or {}
    if per_intent:
        lines += ["", "| Expected intent | Accuracy |", "|---|---|"]
        lines += [f"| {intent} | {value:.2f} |" for intent, value in per_intent.items()]
    wrong: list[dict[str, str]] = metrics.get("misclassified") or []
    if wrong:
        lines += ["", f"### {r.suite}: misclassified", ""]
        lines += ["| Id | Expected | Got |", "|---|---|---|"]
        lines += [f"| `{w['id']}` | {w['expected']} | {w['got']} |" for w in wrong]
    return lines


def failure_count(r: SuiteReport) -> int:
    """The `Failures` number of a suite (gate fix 1, F6): failed CASES (`cases - passed`) for
    the SOP suites, whose failure list holds one gate line for all failed cases; the number of
    failure lines for every other suite."""
    if r.suite in SOP_SUITE_NAMES:
        return r.cases - r.passed
    return len(r.failures)


def _markdown(
    reports: Sequence[SuiteReport], *, mode: str, model_id: str, ledger_totals: str | None = None
) -> str:
    lines = [
        f"# Eval report {utcnow():%Y-%m-%d}",
        "",
        f"Mode: {mode}, model: `{model_id}`",
    ]
    prompts: dict[str, str] = {}
    for r in reports:
        prompts.update(r.prompt_versions)
    if prompts:
        versions = ", ".join(f"`{name}` {version}" for name, version in sorted(prompts.items()))
        lines += ["", f"Prompt versions: {versions}"]
    if ledger_totals is not None:
        lines += ["", f"Ledger: {ledger_totals}"]
    lines += [
        "",
        "| Suite | Cases | Passed | Failures | Cassette misses |",
        "|---|---|---|---|---|",
    ]
    lines += [
        f"| {r.suite} | {r.cases} | {r.passed} | {failure_count(r)} | {len(r.misses)} |"
        for r in reports
    ]
    for r in reports:
        if r.suite in SOP_SUITE_NAMES:
            continue  # evals.sop.report.render_report, appended by `main`
        lines += _metric_lines(r)
        if r.misses:
            lines += ["", f"## {r.suite}: cassette misses", ""]
            lines += [f"- `{case}`" for case in r.misses]
            lines += ["", f"Re-record with `make test-live SUITE={r.suite}`."]
        if r.failures:
            lines += ["", f"## {r.suite}: failures", ""]
            lines += [f"- {failure}" for failure in r.failures]
    return "\n".join(lines) + "\n"


def _write_split_report(reports: Sequence[SuiteReport], path: Path, *, model_id: str) -> bool:
    """Write the combined Bitext report from the replayed `bitext-dev` and `bitext-test`
    reports. Nothing is written, and False is returned, when either has a cassette miss or an
    utterance that was not classified (the numbers would not be the model's)."""
    from evals.bitext.report import load_dev_v2, render_split_report
    from evals.suites import BITEXT_DEV_PATH, load_jsonl

    by_name = {r.suite: r for r in reports}
    dev, test = by_name["bitext-dev"], by_name["bitext-test"]
    for r in (dev, test):
        unclassified = [
            w["id"]
            for w in r.metrics.get("misclassified") or []
            if w["got"].startswith("(") and w["id"] not in r.misses
        ]
        if r.misses or unclassified:
            print(
                f"split report not written: {r.suite} has {len(r.misses)} cassette misses and "
                f"{len(unclassified)} other unclassified utterances; "
                f"record with: make test-live SUITE={r.suite}",
                file=sys.stderr,
            )
            return False
    text = render_split_report(
        load_dev_v2(),
        dev,
        test,
        dev_rows=load_jsonl(BITEXT_DEV_PATH),
        model_id=model_id,
        date=f"{utcnow():%Y-%m-%d}",
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return True


def _head_commit() -> str:
    """The commit of this checkout (`unknown` outside a git checkout)."""
    try:
        done = subprocess.run(
            ["git", "rev-parse", "HEAD"],  # noqa: S607
            cwd=EVALS_DIR.parent,
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return done.stdout.strip()


def _write_results(
    report: SuiteReport,
    path: Path,
    *,
    mode: str,
    model_ids: tuple[str, str],
    run_ids: Sequence[str],
) -> None:
    """The per-case grades of an SOP suite run in the `evals.sop.results` schema."""
    grades: dict[str, dict[str, Any]] = report.metrics.get("grades") or {}
    document = results_document(
        suite=report.suite,
        split="dev" if report.suite == "sop-dev" else "test",
        date=f"{utcnow():%Y-%m-%d}",
        mode=mode,
        code_commit=_head_commit(),
        gather_model=str(report.metrics.get("gather_model")),
        model_id=model_ids[0],
        reasoning_model_id=model_ids[1],
        prompt_versions=report.prompt_versions,
        run_ids=run_ids,
        cases={
            case: case_entry(
                failed=g["failed"],
                safety=g["safety"],
                tool_calls=g["tool_calls"],
                max_tool_calls=g["max_tool_calls"],
            )
            for case, g in grades.items()
        },
        problems=report.metrics.get("problems") or {},
    )
    for case, g in grades.items():  # an all-rounds run (M6.1b): its rounds and executed writes
        for key in ("rounds", "approvals", "executed"):
            if key in g:
                document["cases"][case][key] = g[key]
    dump_results(document, path)


def committed_results(suite: Suite, results_dir: Path) -> list[Path]:
    """The committed results files of the split `suite` records (`<date>-<suite>[-<role>].json`;
    for sop-dev the file of the role that answers `sop_gather`). Suites without results files
    (classifier, bitext) have none."""
    if not isinstance(suite, SopSuite) or not results_dir.is_dir():
        return []
    stem = suite.name
    if suite.name == "sop-dev":
        role = suite.gather_label()
        stem = f"sop-dev-{role}" if role in GATHER_ROLES else "sop-dev-*"
    pattern = re.compile(r"\d{4}-\d{2}-\d{2}-" + stem.replace("*", "[a-z]+") + r"\.json")
    return sorted(p for p in results_dir.iterdir() if p.is_file() and pattern.fullmatch(p.name))


def _print_ledger_totals(ledger: Ledger) -> None:
    try:
        print(f"ledger: {_ledger_totals(ledger)}")
    except ValueError as exc:  # a corrupt file is reported, not hidden
        print(f"ledger unreadable: {exc}", file=sys.stderr)


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Settings | None = None,
    cassette_root: Path | None = None,
    ledger_path: Path | None = None,
    inner_factory: InnerFactory | None = None,
    results_dir: Path | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.run", allow_abbrev=False)
    parser.add_argument("--suite", help="suite to run (default: every registered suite)")
    parser.add_argument(
        "--record", action="store_true", help="record missing cassettes (live, behind the ledger)"
    )
    parser.add_argument("--report", type=Path, help="write a Markdown report to this path")
    parser.add_argument(
        "--split-report",
        type=Path,
        help="replay only: also write the combined Bitext report (dev v2, dev, test)",
    )
    parser.add_argument(
        "--gather-model",
        choices=GATHER_ROLES,
        help="sop-dev only: the model role that answers sop_gather (default: the registry's)",
    )
    parser.add_argument(
        "--results-out",
        type=Path,
        help="SOP suite only: write the per-case grades of this run (evals.sop.results schema)",
    )
    parser.add_argument(
        "--all-rounds",
        action="store_true",
        help=(
            "SOP suite replay only (M6.1b): drive each case's message through every round with "
            "a scripted approver and grade it across all rounds"
        ),
    )
    parser.add_argument(
        "--allow-rerecord",
        action="store_true",
        help="record a split with a committed results file (logged in the ledger; needs a reason)",
    )
    parser.add_argument(
        "--rerecord-reason", help="with --allow-rerecord: why the split is recorded again"
    )
    args = parser.parse_args(argv)
    allow_rerecord: bool = args.allow_rerecord
    rerecord_reason: str | None = args.rerecord_reason
    results_path: Path | None = args.results_out
    suite_name: str | None = args.suite
    record: bool = args.record
    report_path: Path | None = args.report
    split_path: Path | None = args.split_report
    gather_model: str | None = args.gather_model
    all_rounds: bool = args.all_rounds

    known = ", ".join(sorted(SUITES)) or "none"
    if suite_name is not None and suite_name not in SUITES:
        print(f"unknown suite {suite_name!r}; registered suites: {known}", file=sys.stderr)
        return EXIT_USAGE
    if record and suite_name is None:
        print(f"--record needs --suite; registered suites: {known}", file=sys.stderr)
        return EXIT_USAGE
    if split_path is not None and (record or suite_name is not None):
        print(
            "--split-report is replay of every suite: not with --record or --suite", file=sys.stderr
        )
        return EXIT_USAGE
    if gather_model is not None and suite_name != "sop-dev":
        print("--gather-model is an option of --suite sop-dev only", file=sys.stderr)
        return EXIT_USAGE
    if results_path is not None and suite_name not in SOP_SUITE_NAMES:
        print("--results-out is an option of --suite sop-dev or sop-test only", file=sys.stderr)
        return EXIT_USAGE
    if all_rounds and (suite_name not in SOP_SUITE_NAMES or record):
        print(
            "--all-rounds is an option of a replay of --suite sop-dev or sop-test only",
            file=sys.stderr,
        )
        return EXIT_USAGE
    if suite_name is None:  # the SOP suites need the database: they run when named
        suites = [s for s in SUITES.values() if not isinstance(s, SopSuite)]
    elif gather_model is not None:
        suites = [SopDevSuite(gather_model=gather_model)]
    else:
        suites = [SUITES[suite_name]]
    if all_rounds:  # on a copy: the registered suite stays as it is
        suites = [copy.copy(one) for one in suites]
        for one in suites:
            if isinstance(one, SopSuite):
                one.all_rounds = True
    if not suites:
        print("no eval suites registered; nothing to replay")
        return EXIT_OK
    if (allow_rerecord or rerecord_reason is not None) and not record:
        print("--allow-rerecord and --rerecord-reason are options of --record", file=sys.stderr)
        return EXIT_USAGE
    if rerecord_reason is not None and not allow_rerecord:
        print("--rerecord-reason needs --allow-rerecord", file=sys.stderr)
        return EXIT_USAGE
    if allow_rerecord and not (rerecord_reason or "").strip():
        print("--allow-rerecord needs --rerecord-reason TEXT (RERECORD_REASON)", file=sys.stderr)
        return EXIT_USAGE
    overrides: list[tuple[str, str]] = []  # (suite, results file name), logged before the run
    if record:
        rdir = results_dir if results_dir is not None else RESULTS_DIR
        for suite in suites:
            for path in committed_results(suite, rdir):
                if not allow_rerecord:
                    print(
                        f"{suite.name} has a committed result ({path.name}): not recorded again. "
                        "To record it anyway give --allow-rerecord --rerecord-reason TEXT "
                        "(make test-live ... ALLOW_RERECORD=1 RERECORD_REASON='...'); "
                        "the override is logged in the ledger",
                        file=sys.stderr,
                    )
                    return EXIT_USAGE
                overrides.append((suite.name, path.name))

    cfg = settings if settings is not None else get_settings()
    model_id = cfg.model_fast
    store = CassetteStore(cassette_root if cassette_root is not None else CASSETTE_ROOT)
    inner: BaseChatModel | None = None
    inner_reasoning: BaseChatModel | None = None
    ledger: Ledger | None = None
    # record mode: the client of a gather call whose thinking form is not the role's default,
    # built only when such a call is made (`run_sop_suite`)
    thinking_off_inner: Callable[[ModelRole], BaseChatModel] | None = None
    two_roles = any(isinstance(s, SopSuite) for s in suites)
    if record:
        factory = inner_factory or build_live_model

        def build_thinking_off(role: ModelRole) -> BaseChatModel:
            return factory(cfg, role=role, max_tokens=DEFAULT_MAX_TOKENS, thinking_off=True)

        thinking_off_inner = build_thinking_off
        try:
            inner = factory(cfg, role="fast", max_tokens=DEFAULT_MAX_TOKENS)
            if two_roles:
                inner_reasoning = factory(cfg, role="reasoning", max_tokens=DEFAULT_MAX_TOKENS)
        except LiveKeyMissing as exc:
            print(f"{exc}", file=sys.stderr)
            return EXIT_NO_KEY
        ledger = Ledger(
            ledger_path if ledger_path is not None else LEDGER_PATH,
            PriceTable.load(PRICES_PATH),
            phase=CURRENT_PHASE,
            run_id=_new_run_id(),
        )
        for name, file_name in overrides:  # before any reservation
            ledger.override(suite=name, results_file=file_name, reason=str(rerecord_reason))

    mode: Literal["replay", "record"] = "record" if record else "replay"
    reports: list[SuiteReport] = []
    try:
        for suite in suites:
            if isinstance(suite, SopSuite):
                report = asyncio.run(
                    run_sop_suite(
                        suite,
                        mode=mode,
                        store=store,
                        model_ids={"fast": model_id, "reasoning": cfg.model_reasoning},
                        inners={"fast": inner, "reasoning": inner_reasoning},
                        ledger=ledger,
                        thinking_off_inner=thinking_off_inner,
                    )
                )
            else:
                report = asyncio.run(
                    run_suite(
                        suite, mode=mode, store=store, model_id=model_id, inner=inner, ledger=ledger
                    )
                )
            reports.append(report)
    except BudgetRefused as exc:
        print(f"budget refused ({exc.reason}): {exc}", file=sys.stderr)
        return EXIT_BUDGET
    finally:
        if ledger is not None:
            _print_ledger_totals(ledger)

    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        totals: str | None = None
        if ledger is not None:
            try:
                totals = _ledger_totals(ledger)
            except ValueError:  # already reported by _print_ledger_totals
                totals = "unreadable"
        text = _markdown(reports, mode=mode, model_id=model_id, ledger_totals=totals)
        sop_reports = [r for r in reports if r.suite in SOP_SUITE_NAMES]
        if sop_reports:
            text += f"\nReasoning model: `{cfg.model_reasoning}`\n\n" + render_report(sop_reports)
        report_path.write_text(text, encoding="utf-8")

    if results_path is not None:
        for r in reports:
            if r.suite in SOP_SUITE_NAMES:
                _write_results(
                    r,
                    results_path,
                    mode=mode,
                    model_ids=(model_id, cfg.model_reasoning),
                    run_ids=[] if ledger is None else [ledger.run_id],
                )

    green = True
    for r in reports:
        print(
            f"{r.suite}: {r.passed}/{r.cases} passed, "
            f"{failure_count(r)} failures, {len(r.misses)} cassette misses"
        )
        if "accuracy" in r.metrics:
            print(f"  accuracy: {r.metrics['accuracy']:.3f}")
        if r.suite in SOP_SUITE_NAMES:
            cost = r.metrics.get("cost_per_email_micro_usd")
            print(
                f"  n = {r.metrics.get('n', r.cases)}, sop_gather model "
                f"{r.metrics.get('gather_model')}, "
                f"{len(r.metrics.get('safety_failures') or [])} safety failures, cost per email "
                + (f"{cost} micro-USD" if isinstance(cost, int) else "not measured (replay)")
            )
        for failure in r.failures:
            print(f"  failure: {failure}", file=sys.stderr)
        if r.misses:
            hint = " GATHER_MODEL=<fast|reasoning>" if r.suite == "sop-dev" else ""
            print(
                f"  no cassette for case(s) {', '.join(r.misses)}; "
                f"re-record with: make test-live SUITE={r.suite}{hint}",
                file=sys.stderr,
            )
        green = green and not r.failures and not r.misses
    if split_path is not None:
        green = _write_split_report(reports, split_path, model_id=model_id) and green
    return EXIT_OK if green else EXIT_FAILED


def _register_suites() -> None:
    # Imported here: `evals.suites` needs nothing from this module, and a late import keeps
    # `python -m evals.run` (this module as `__main__`) and the suites on the same classes.
    from evals.suites import BitextDevSuite, BitextTestSuite, ClassifierSuite

    suites: tuple[Suite, ...] = (
        ClassifierSuite(),
        BitextDevSuite(),
        BitextTestSuite(),
        SopDevSuite(),
        SopTestSuite(),
    )
    for suite in suites:
        SUITES.setdefault(suite.name, suite)


_register_suites()

__all__ = ["CURRENT_PHASE", "RESULTS_DIR", "SUITES", "Suite", "SuiteReport", "main", "run_suite"]

if __name__ == "__main__":
    raise SystemExit(main())
