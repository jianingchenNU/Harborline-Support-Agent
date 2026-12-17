"""Eval runner (M3.7): `python -m evals.run [--suite NAME] [--record] [--report PATH]`.

Default is offline replay from the committed cassettes (`make eval`): a case whose request has
no cassette is a failure that names the case and the command to re-record it. `--record`
(`make test-live SUITE=...`, the only live door) fills missing cassettes through the real
model behind the cost ledger. The caps are `Caps()`: no flag and no environment variable
changes them.

Exit codes: 0 green, 1 failures or cassette misses, 2 usage (unknown suite),
3 ANTHROPIC_API_KEY missing, 4 budget refused.
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from langchain_core.language_models import BaseChatModel

from agent.llm.cassette import DEFAULT_MAX_TOKENS, CassetteChatModel, CassetteStore
from agent.llm.ledger import BudgetRefused, Ledger
from agent.llm.live import LiveKeyMissing, build_live_model
from agent.llm.prices import PriceTable
from common.config import Settings, get_settings
from common.time import utcnow

EVALS_DIR = Path(__file__).resolve().parent
CASSETTE_ROOT = EVALS_DIR / "cassettes"
LEDGER_PATH = EVALS_DIR / "ledger" / "ledger.jsonl"
PRICES_PATH = EVALS_DIR / "ledger" / "prices.yaml"

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_NO_KEY, EXIT_BUDGET = 0, 1, 2, 3, 4


@dataclass
class SuiteReport:
    suite: str
    cases: int
    passed: int
    failures: list[str] = field(default_factory=list[str])
    misses: list[str] = field(default_factory=list[str])  # case ids without a cassette


class Suite(Protocol):
    """One eval suite. `run` wraps each case's model calls in
    `agent.llm.cassette.case_context(self.name, case_id)`."""

    name: str

    async def run(self, model: BaseChatModel) -> SuiteReport: ...


# Registered suites (classifier and bitext arrive in M3.9).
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


def _markdown(reports: Sequence[SuiteReport], *, mode: str, model_id: str) -> str:
    lines = [
        f"# Eval report {utcnow():%Y-%m-%d}",
        "",
        f"Mode: {mode}, model: `{model_id}`",
        "",
        "| Suite | Cases | Passed | Failures | Cassette misses |",
        "|---|---|---|---|---|",
    ]
    lines += [
        f"| {r.suite} | {r.cases} | {r.passed} | {len(r.failures)} | {len(r.misses)} |"
        for r in reports
    ]
    for r in reports:
        if r.misses:
            lines += ["", f"## {r.suite}: cassette misses", ""]
            lines += [f"- `{case}`" for case in r.misses]
            lines += ["", f"Re-record with `make test-live SUITE={r.suite}`."]
        if r.failures:
            lines += ["", f"## {r.suite}: failures", ""]
            lines += [f"- {failure}" for failure in r.failures]
    return "\n".join(lines) + "\n"


def _print_ledger_totals(ledger: Ledger) -> None:
    try:
        print(
            f"ledger: run {ledger.run_id} {ledger.run_total()} micro-USD, "
            f"phase {ledger.phase} {ledger.phase_total()}, project {ledger.project_total()}"
        )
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
    parser = argparse.ArgumentParser(prog="python -m evals.run")
    parser.add_argument("--suite", help="suite to run (default: every registered suite)")
    parser.add_argument(
        "--record", action="store_true", help="record missing cassettes (live, behind the ledger)"
    )
    parser.add_argument("--report", type=Path, help="write a Markdown report to this path")
    parser.add_argument("--phase", default="M3", help="ledger phase of a recording run")
    args = parser.parse_args(argv)
    suite_name: str | None = args.suite
    record: bool = args.record
    report_path: Path | None = args.report
    phase: str = args.phase

    known = ", ".join(sorted(SUITES)) or "none"
    if suite_name is not None and suite_name not in SUITES:
        print(f"unknown suite {suite_name!r}; registered suites: {known}", file=sys.stderr)
        return EXIT_USAGE
    if record and suite_name is None:
        print(f"--record needs --suite; registered suites: {known}", file=sys.stderr)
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
            phase=phase,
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
        report_path.write_text(_markdown(reports, mode=mode, model_id=model_id), encoding="utf-8")

    green = True
    for r in reports:
        print(
            f"{r.suite}: {r.passed}/{r.cases} passed, "
            f"{len(r.failures)} failures, {len(r.misses)} cassette misses"
        )
        for failure in r.failures:
            print(f"  failure: {failure}", file=sys.stderr)
        if r.misses:
            print(
                f"  no cassette for case(s) {', '.join(r.misses)}; "
                f"re-record with: make test-live SUITE={r.suite}",
                file=sys.stderr,
            )
        green = green and not r.failures and not r.misses and r.passed == r.cases
    return EXIT_OK if green else EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
