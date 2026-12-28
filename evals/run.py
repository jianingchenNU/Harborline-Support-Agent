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

M6.4 suites (`reply-dev`, `reply-test`, `guard-dev`, `guard-test`, `kb-e2e-dev`,
`kb-e2e-test`; M8.0b: `request-dev`, `request-test`; `NAMED_ONLY_SUITES` with the SOP suites:
never in a default replay) run on a cassette model per role like the SOP suites (the guard
suites ask "fast" only). Recording discipline
(m6-plan "Batches", change H): a recording runs under `Caps(run_micro_usd=
BATCH_CAP_MICRO_USD)` (USD 0.20; phase and project caps unchanged); a test split with a committed
results file is recorded once; `reply-dev` and `kb-e2e-dev` are limited to `MAX_DEV_ROUNDS`
committed rounds; `guard-dev` is not limited; each refusal is overridden only with the logged
`--allow-rerecord --rerecord-reason`. A recording writes the measurement to the next round's
results file (`evals.reporting.result_path`: `<date>-<suite>.json`, then `-r<n>`) and
`--report` renders the suite's report from that document and the ledger; `--results-out PATH`
writes the same document for a replay (a no-regression check).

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
from agent.llm.ledger import CURRENT_PHASE, BudgetRefused, Caps, Ledger
from agent.llm.live import LiveKeyMissing, build_live_model
from agent.llm.prices import PriceTable
from agent.llm.router import (
    LIVE_MAX_TOKENS,
    ROLES,
    ModelRole,
    cassette_router,
    thinking_off_variant,
)
from common.config import Settings, get_settings
from common.time import utcnow
from evals.base import Suite, SuiteReport
from evals.reporting import dump_results as dump_m64_results
from evals.reporting import read_ledger, result_path
from evals.reporting import results_document as m64_results_document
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
# M6.4: the reply, guard-alone and KB end-to-end suites. They run on a cassette model per role
# like the SOP suites, only when named (the reply and KB suites need the dev Postgres; the guard
# suites are named-only too, as the plan's recording discipline treats all six alike).
M64_SUITE_NAMES = frozenset(
    {
        "reply-dev",
        "reply-test",
        "guard-dev",
        "guard-test",
        "kb-e2e-dev",
        "kb-e2e-test",
        "request-dev",  # M8.0b: a draft a person asks for (no database)
        "request-test",
        "guard-m8-test",  # M8.0: the blind split
        "reply-m8-test",
        "golden-dev",  # M8.3: whole mails
        "golden-test",
        "conversation-dev",  # M10: the last mail of a conversation
        "conversation-test",
    }
)
# M6.4: the demo cassettes, recorded on the host through the worker's own start-up
# (`evals.demo.record`); named-only, recorded under the batch cap, never in `make eval`
DEMO_SUITE = "demo"
NAMED_ONLY_SUITES = SOP_SUITE_NAMES | M64_SUITE_NAMES | {DEMO_SUITE}
TWO_ROLE_SUITES = SOP_SUITE_NAMES | M64_SUITE_NAMES
# the suites whose runs ask the "reasoning" model (the guard suites ask "fast" only)
REASONING_SUITES = SOP_SUITE_NAMES | {
    "reply-dev",
    "reply-test",
    "reply-m8-test",
    "kb-e2e-dev",
    "kb-e2e-test",
    "request-dev",
    "request-test",
    "golden-dev",
    "golden-test",
    "conversation-dev",
    "conversation-test",
    DEMO_SUITE,
}
BATCHED_SUITES = M64_SUITE_NAMES | {DEMO_SUITE}
# the ungated M6.4 dev splits: their summary line counts failed cases (dev round 2)
UNGATED_DEV_SUITES = frozenset(
    {"reply-dev", "kb-e2e-dev", "guard-dev", "request-dev", "golden-dev", "conversation-dev"}
)
# m6-plan H: tuning stops after at most 3 dev rounds of the reply eval and 2 of the KB
# end-to-end eval (a round = one committed results file of the dev split); a further recording
# needs the logged override. A test split is recorded once. reply-dev 4: owner ruling 2026-12-21
# (the fourth round, on the M6.5 prompts, is the last). request-dev 2: m8-plan §4.
MAX_DEV_ROUNDS: dict[str, int] = {
    "reply-dev": 4,
    "kb-e2e-dev": 2,
    "request-dev": 2,
    "golden-dev": 2,
    "conversation-dev": 3,
}
ONCE_SUITES = frozenset(
    {
        "reply-test",
        "guard-test",
        "kb-e2e-test",
        "request-test",
        "guard-m8-test",
        "reply-m8-test",
        "golden-test",
        "conversation-test",
    }
)
# recorded with the answer length of live mode (M8.3)
LIVE_LENGTH_SUITES = frozenset(
    {"golden-dev", "golden-test", "conversation-dev", "conversation-test"}
)
# m6-plan "Batches: at most about USD 0.20 per run": the run cap of a recording of the M6.4
# suites (the phase and project caps are unchanged; the SOP recordings keep `Caps()`).
BATCH_CAP_MICRO_USD = 200_000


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


async def run_m64_suite(
    suite: Suite,
    *,
    mode: Literal["replay", "record"],
    store: CassetteStore,
    model_ids: dict[str, str],
    inners: dict[str, BaseChatModel | None],
    ledger: Ledger | None = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> SuiteReport:
    """Run an M6.4 suite on one cassette model per role (one store, one mode, one ledger); the
    misses of both models are reported."""
    roles = ["fast"] if suite.name not in REASONING_SUITES else ["fast", "reasoning"]
    models = [
        CassetteChatModel(
            model_ids[role],
            store,
            mode=mode,
            inner=inners[role],
            ledger=ledger,
            max_tokens=max_tokens,
        )
        for role in roles
    ]
    fast, reasoning = models[0], models[-1]  # a guard suite asks the "fast" model only
    configured = copy.copy(suite)  # the registered suite stays as it is
    report = await configured.run(fast, reasoning=reasoning)  # type: ignore[call-arg]
    report.misses = list(dict.fromkeys([*report.misses, *fast.misses, *reasoning.misses]))
    return report


async def run_demo_suite(
    suite: Suite,
    *,
    mode: Literal["replay", "record"],
    store: CassetteStore,
    model_ids: dict[str, str],
    inners: dict[str, BaseChatModel | None],
    ledger: Ledger | None = None,
    thinking_off_inner: Callable[[ModelRole], BaseChatModel] | None = None,
) -> SuiteReport:
    """The demo suite on the containers' cassette router (`cassette_router`): what it records on
    the host is what `build_runtime_router` replays in the worker container."""
    router = cassette_router(
        store,
        mode=mode,
        model_ids={"fast": model_ids["fast"], "reasoning": model_ids["reasoning"]},
        inners={r: m for r, m in inners.items() if m is not None},  # type: ignore[misc]
        ledger=ledger,
        thinking_off_inner=thinking_off_inner,
    )
    configured = copy.copy(suite)  # the registered suite stays as it is
    return await configured.run(router, record=mode == "record")  # type: ignore[call-arg]


def round_run_ids(
    suite: Suite, results_dir: Path, ledger_lines: Sequence[dict[str, Any]], own_run: str
) -> list[str]:
    """The runs a recording's results name (M6.4 dev round 2, lead ruling item 6): in ledger
    order, every run of the same suite after the last committed round that no committed results
    file of the suite names (a run refused at the batch cap writes no results; the resumed run
    names it), then its own run."""
    named: set[str] = set()
    for path in committed_results(suite, results_dir):
        try:
            named.update(str(x) for x in json.loads(path.read_text(encoding="utf-8"))["run_ids"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    ordered: list[str] = []
    last_named = -1
    for line in ledger_lines:
        run_id = line.get("run_id")
        if line.get("suite") != suite.name or not isinstance(run_id, str):
            continue
        if run_id in named:
            last_named = len(ordered)
            ordered.append(run_id)
        elif run_id not in ordered:
            ordered.append(run_id)
    earlier = [
        r for r in dict.fromkeys(ordered[last_named + 1 :]) if r not in named and r != own_run
    ]
    return [*earlier, own_run]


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


def _m64_document(
    report: SuiteReport, *, mode: str, model_ids: tuple[str, str], run_ids: Sequence[str]
) -> dict[str, Any]:
    """The results document of an M6.4 suite run (`evals.reporting`): its per-case grades."""
    grades: dict[str, dict[str, Any]] = report.metrics.get("grades") or {}
    return m64_results_document(
        suite=report.suite,
        split="test" if report.suite.endswith("-test") else "dev",
        date=f"{utcnow():%Y-%m-%d}",
        mode=mode,
        code_commit=_head_commit(),
        model_ids={"fast": model_ids[0], "reasoning": model_ids[1]},
        prompt_versions=report.prompt_versions,
        run_ids=run_ids,
        cases=grades,
    )


def render_m64(results: dict[str, Any], ledger_lines: Sequence[dict[str, Any]]) -> str:
    """The report of an M6.4 results document, by its suite's own renderer."""
    from evals.golden.report import render_report as golden_report
    from evals.guard.report import render_report as guard_report
    from evals.kb_e2e.report import render_report as kb_report
    from evals.reply.report import render_report as reply_report
    from evals.request.report import render_report as request_report

    suite = str(results.get("suite"))
    if suite.startswith(("golden-", "conversation-")):
        return golden_report(results, ledger_lines)
    if suite.startswith("reply-"):
        return reply_report(results, ledger_lines)
    if suite.startswith("guard-"):
        return guard_report(results, ledger_lines)
    if suite.startswith("request-"):
        return request_report(results, ledger_lines)
    return kb_report(results, ledger_lines)


def committed_results(suite: Suite, results_dir: Path) -> list[Path]:
    """The committed results files of the split `suite` records (`<date>-<suite>[-<role>].json`;
    for sop-dev the file of the role that answers `sop_gather`; for an M6.4 suite
    `<date>-<suite>[-r<n>].json`, every round). Suites without results files (classifier,
    bitext) have none."""
    if not results_dir.is_dir():
        return []
    if suite.name in M64_SUITE_NAMES:
        pattern = re.compile(r"\d{4}-\d{2}-\d{2}-" + re.escape(suite.name) + r"(-r\d+)?\.json")
    elif isinstance(suite, SopSuite):
        stem = suite.name
        if suite.name == "sop-dev":
            role = suite.gather_label()
            stem = f"sop-dev-{role}" if role in GATHER_ROLES else "sop-dev-*"
        pattern = re.compile(r"\d{4}-\d{2}-\d{2}-" + stem.replace("*", "[a-z]+") + r"\.json")
    else:
        return []
    return sorted(p for p in results_dir.iterdir() if p.is_file() and pattern.fullmatch(p.name))


def recording_refusal(suite: Suite, results_dir: Path) -> tuple[list[Path], str] | None:
    """The committed files that bar a new recording of `suite`, and why (None: it may record):
    an SOP split or an M6.4 test split with a committed result is recorded once; the reply and
    KB end-to-end dev splits are limited to `MAX_DEV_ROUNDS` rounds; guard-dev is not
    limited."""
    files = committed_results(suite, results_dir)
    if not files:
        return None
    if suite.name in MAX_DEV_ROUNDS:
        limit = MAX_DEV_ROUNDS[suite.name]
        if len(files) < limit:
            return None
        return [files[-1]], (
            f"{suite.name} has {len(files)} committed rounds ({', '.join(p.name for p in files)})"
            f", the limit of the dev split is {limit}"
        )
    if suite.name in M64_SUITE_NAMES and suite.name not in ONCE_SUITES:
        return None
    return files, f"{suite.name} has a committed result ({', '.join(p.name for p in files)})"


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
    if results_path is not None and suite_name not in TWO_ROLE_SUITES:
        print(
            "--results-out is an option of --suite with an SOP, reply, guard or KB end-to-end "
            "suite only",
            file=sys.stderr,
        )
        return EXIT_USAGE
    if all_rounds and (suite_name not in SOP_SUITE_NAMES or record):
        print(
            "--all-rounds is an option of a replay of --suite sop-dev or sop-test only",
            file=sys.stderr,
        )
        return EXIT_USAGE
    if suite_name is None:  # the SOP and M6.4 suites run only when named
        suites = [s for s in SUITES.values() if s.name not in NAMED_ONLY_SUITES]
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
    rdir = results_dir if results_dir is not None else RESULTS_DIR
    if record:
        for suite in suites:
            refusal = recording_refusal(suite, rdir)
            if refusal is None:
                continue
            files, why = refusal
            if not allow_rerecord:
                print(
                    f"{why}: not recorded again. "
                    "To record it anyway give --allow-rerecord --rerecord-reason TEXT "
                    "(make test-live ... ALLOW_RERECORD=1 RERECORD_REASON='...'); "
                    "the override is logged in the ledger",
                    file=sys.stderr,
                )
                return EXIT_USAGE
            overrides += [(suite.name, path.name) for path in files]

    cfg = settings if settings is not None else get_settings()
    model_id = cfg.model_fast
    store = CassetteStore(cassette_root if cassette_root is not None else CASSETTE_ROOT)
    inner: BaseChatModel | None = None
    inner_reasoning: BaseChatModel | None = None
    ledger: Ledger | None = None
    # record mode: the client of a gather call whose thinking form is not the role's default,
    # built only when such a call is made (`run_sop_suite`)
    thinking_off_inner: Callable[[ModelRole], BaseChatModel] | None = None
    two_roles = any(s.name in REASONING_SUITES for s in suites)
    m64_only = all(s.name in BATCHED_SUITES for s in suites)
    long = all(s.name in LIVE_LENGTH_SUITES for s in suites)
    max_tokens = LIVE_MAX_TOKENS if long else DEFAULT_MAX_TOKENS
    if record:
        factory = inner_factory or build_live_model

        def build_thinking_off(role: ModelRole) -> BaseChatModel:
            return factory(cfg, role=role, max_tokens=DEFAULT_MAX_TOKENS, thinking_off=True)

        thinking_off_inner = build_thinking_off
        try:
            inner = factory(cfg, role="fast", max_tokens=max_tokens)
            if two_roles:
                inner_reasoning = factory(cfg, role="reasoning", max_tokens=max_tokens)
        except LiveKeyMissing as exc:
            print(f"{exc}", file=sys.stderr)
            return EXIT_NO_KEY
        ledger_path_ = ledger_path if ledger_path is not None else LEDGER_PATH
        prices = PriceTable.load(PRICES_PATH)
        if m64_only:  # m6-plan "Batches": the M6.4 recordings run under the batch cap
            ledger = Ledger(
                ledger_path_,
                prices,
                phase=CURRENT_PHASE,
                run_id=_new_run_id(),
                caps=Caps(run_micro_usd=BATCH_CAP_MICRO_USD),
            )
        else:
            ledger = Ledger(ledger_path_, prices, phase=CURRENT_PHASE, run_id=_new_run_id())
        for name, file_name in overrides:  # before any reservation
            ledger.override(suite=name, results_file=file_name, reason=str(rerecord_reason))

    mode: Literal["replay", "record"] = "record" if record else "replay"
    reports: list[SuiteReport] = []
    try:
        for suite in suites:
            if suite.name == DEMO_SUITE:
                report = asyncio.run(
                    run_demo_suite(
                        suite,
                        mode=mode,
                        store=store,
                        model_ids={"fast": model_id, "reasoning": cfg.model_reasoning},
                        inners={"fast": inner, "reasoning": inner_reasoning},
                        ledger=ledger,
                        thinking_off_inner=thinking_off_inner,
                    )
                )
            elif suite.name in M64_SUITE_NAMES:
                report = asyncio.run(
                    run_m64_suite(
                        suite,
                        max_tokens=max_tokens,
                        mode=mode,
                        store=store,
                        model_ids={"fast": model_id, "reasoning": cfg.model_reasoning},
                        inners={"fast": inner, "reasoning": inner_reasoning},
                        ledger=ledger,
                    )
                )
            elif isinstance(suite, SopSuite):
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

    ledger_file = ledger_path if ledger_path is not None else LEDGER_PATH
    m64_docs: dict[str, dict[str, Any]] = {}
    for r in reports:
        if r.suite not in M64_SUITE_NAMES:
            continue
        run_ids: list[str] = []
        if ledger is not None:  # a recording names its round's runs (a resumed round: all)
            run_ids = round_run_ids(SUITES[r.suite], rdir, read_ledger(ledger_file), ledger.run_id)
        m64_docs[r.suite] = _m64_document(
            r, mode=mode, model_ids=(model_id, cfg.model_reasoning), run_ids=run_ids
        )
    written: dict[str, Path] = {}  # suite -> the results file of this recording's round
    if record:  # the measurement of an M6.4 recording: the next round's results file
        for name, document in m64_docs.items():
            round_no = len(committed_results(SUITES[name], rdir)) + 1
            path = result_path(rdir, str(document["date"]), name, round_no)
            dump_m64_results(document, path)
            written[name] = path
            print(f"{name}: results written to {path}")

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
        if m64_docs:  # rendered by code from the results document and the ledger
            lines = read_ledger(ledger_file)
            text = "\n".join(render_m64(doc, lines) for doc in m64_docs.values())
        if len(written) == 1:  # a recording's report follows its round: never another's file
            ((name, results_file),) = written.items()
            round_name = re.compile(r"\d{4}-\d{2}-\d{2}-" + re.escape(name) + r"(-r\d+)?")
            if round_name.fullmatch(report_path.stem):  # make test-live's dated name
                report_path = report_path.parent / f"{results_file.stem}.md"
        report_path.write_text(text, encoding="utf-8")
        if written:
            print(f"report written to {report_path}")

    if results_path is not None:
        for document in m64_docs.values():
            dump_m64_results(document, results_path)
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
        if r.suite in UNGATED_DEV_SUITES:  # no gate: how many cases failed, never "0 failures"
            counted = f"{r.cases - r.passed} failed"
        else:
            counted = f"{failure_count(r)} failures"
        print(f"{r.suite}: {r.passed}/{r.cases} passed, {counted}, {len(r.misses)} cassette misses")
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
        if r.suite in M64_SUITE_NAMES:
            numbers = {
                k: v
                for k, v in r.metrics.items()
                if k not in ("grades", "failed") and v is not None
            }
            print(f"  {json.dumps(numbers, sort_keys=True, default=str)}")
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
    from evals.demo.suite import DemoSuite
    from evals.golden.suite import (
        ConversationDevSuite,
        ConversationTestSuite,
        GoldenDevSuite,
        GoldenTestSuite,
    )
    from evals.guard.suite import GuardDevSuite, GuardM8TestSuite, GuardTestSuite
    from evals.kb_e2e.suite import KbE2eDevSuite, KbE2eTestSuite
    from evals.reply.suite import ReplyDevSuite, ReplyM8TestSuite, ReplyTestSuite
    from evals.request.suite import RequestDevSuite, RequestTestSuite
    from evals.suites import BitextDevSuite, BitextTestSuite, ClassifierSuite

    suites: tuple[Suite, ...] = (
        ClassifierSuite(),
        BitextDevSuite(),
        BitextTestSuite(),
        SopDevSuite(),
        SopTestSuite(),
        ReplyDevSuite(),
        ReplyTestSuite(),
        GuardDevSuite(),
        GuardTestSuite(),
        KbE2eDevSuite(),
        KbE2eTestSuite(),
        RequestDevSuite(),
        RequestTestSuite(),
        GuardM8TestSuite(),
        ReplyM8TestSuite(),
        GoldenDevSuite(),
        GoldenTestSuite(),
        ConversationDevSuite(),
        ConversationTestSuite(),
        DemoSuite(),
    )
    for suite in suites:
        SUITES.setdefault(suite.name, suite)


_register_suites()

__all__ = [
    "BATCH_CAP_MICRO_USD",
    "CURRENT_PHASE",
    "MAX_DEV_ROUNDS",
    "NAMED_ONLY_SUITES",
    "RESULTS_DIR",
    "SUITES",
    "Suite",
    "SuiteReport",
    "committed_results",
    "main",
    "recording_refusal",
    "run_suite",
]

if __name__ == "__main__":
    raise SystemExit(main())
