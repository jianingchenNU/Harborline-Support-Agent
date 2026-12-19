"""Eval runner (M3.7): `python -m evals.run [--suite NAME] [--record] [--report PATH]
[--split-report PATH]`.

Default is offline replay from the committed cassettes (`make eval`): a case whose request has
no cassette is a failure that names the case and the command to re-record it. `--record`
(`make test-live SUITE=...`, the only live door) fills missing cassettes through the real
model behind the cost ledger. The caps are `Caps()` and the ledger phase is `CURRENT_PHASE`:
no flag and no environment variable changes either.

A run is green when no suite reports a failure or a cassette miss. `passed` may be lower than
`cases` in a Bitext suite: `passed` counts the correct utterances. `bitext-test` fails when its
accuracy is below the threshold; `bitext-dev` has no threshold and is only reported.

`--split-report PATH` (replay of every suite only; not with `--suite` or `--record`) also writes
the combined Bitext report: dev sample under prompt 2 (frozen), dev and test sample under the
current prompt. It is not written, and the run exits 1, when `bitext-dev` or `bitext-test` has
a cassette miss or a case that could not be classified.

Exit codes: 0 green, 1 failures or cassette misses, 2 usage (unknown suite),
3 ANTHROPIC_API_KEY missing, 4 budget refused.
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal

from langchain_core.language_models import BaseChatModel

from agent.llm.cassette import DEFAULT_MAX_TOKENS, CassetteChatModel, CassetteStore
from agent.llm.ledger import BudgetRefused, Ledger
from agent.llm.live import LiveKeyMissing, build_live_model
from agent.llm.prices import PriceTable
from common.config import Settings, get_settings
from common.time import utcnow
from evals.base import Suite, SuiteReport

EVALS_DIR = Path(__file__).resolve().parent
CASSETTE_ROOT = EVALS_DIR / "cassettes"
LEDGER_PATH = EVALS_DIR / "ledger" / "ledger.jsonl"
PRICES_PATH = EVALS_DIR / "ledger" / "prices.yaml"

# The ledger phase of every recording run. Changing the phase or a cap is a code change the
# owner reviews: there is no command-line option and no environment variable for either.
CURRENT_PHASE = "M5"  # since task M5.0 (phase cap USD 3.00); "M4" before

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
        f"| {r.suite} | {r.cases} | {r.passed} | {len(r.failures)} | {len(r.misses)} |"
        for r in reports
    ]
    for r in reports:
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
    args = parser.parse_args(argv)
    suite_name: str | None = args.suite
    record: bool = args.record
    report_path: Path | None = args.report
    split_path: Path | None = args.split_report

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
    suites = [SUITES[suite_name]] if suite_name is not None else list(SUITES.values())
    if not suites:
        print("no eval suites registered; nothing to replay")
        return EXIT_OK

    cfg = settings if settings is not None else get_settings()
    model_id = cfg.model_fast
    store = CassetteStore(cassette_root if cassette_root is not None else CASSETTE_ROOT)
    inner: BaseChatModel | None = None
    ledger: Ledger | None = None
    if record:
        try:
            inner = (inner_factory or build_live_model)(
                cfg, role="fast", max_tokens=DEFAULT_MAX_TOKENS
            )
        except LiveKeyMissing as exc:
            print(f"{exc}", file=sys.stderr)
            return EXIT_NO_KEY
        ledger = Ledger(
            ledger_path if ledger_path is not None else LEDGER_PATH,
            PriceTable.load(PRICES_PATH),
            phase=CURRENT_PHASE,
            run_id=_new_run_id(),
        )

    mode: Literal["replay", "record"] = "record" if record else "replay"
    reports: list[SuiteReport] = []
    try:
        for suite in suites:
            reports.append(
                asyncio.run(
                    run_suite(
                        suite, mode=mode, store=store, model_id=model_id, inner=inner, ledger=ledger
                    )
                )
            )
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
        report_path.write_text(
            _markdown(reports, mode=mode, model_id=model_id, ledger_totals=totals),
            encoding="utf-8",
        )

    green = True
    for r in reports:
        print(
            f"{r.suite}: {r.passed}/{r.cases} passed, "
            f"{len(r.failures)} failures, {len(r.misses)} cassette misses"
        )
        if "accuracy" in r.metrics:
            print(f"  accuracy: {r.metrics['accuracy']:.3f}")
        for failure in r.failures:
            print(f"  failure: {failure}", file=sys.stderr)
        if r.misses:
            print(
                f"  no cassette for case(s) {', '.join(r.misses)}; "
                f"re-record with: make test-live SUITE={r.suite}",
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

    for suite in (ClassifierSuite(), BitextDevSuite(), BitextTestSuite()):
        SUITES.setdefault(suite.name, suite)


_register_suites()

__all__ = ["CURRENT_PHASE", "SUITES", "Suite", "SuiteReport", "main", "run_suite"]

if __name__ == "__main__":
    raise SystemExit(main())
