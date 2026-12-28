# ruff: noqa: PT018
"""The `make check` replay gate for the classifier and Bitext suites (M3.9).

Which tests need what:
- needs only the IMPLEMENTATION: the registry test, the miss-is-a-failure tests (empty cassette
  directory), and the no-skip guard;
- needs the RECORDING as well (committed cassettes, ledger lines, reports): everything that
  reads `evals/cassettes`, `evals/ledger/ledger.jsonl` or `evals/reports/`.

A cassette miss is a failure naming the cases to re-record, never a skip.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent.llm.cassette import CassetteEntry, CassetteStore
from common.config import Settings
from fakes.eval_support import (
    CASSETTE_ROOT,
    LEDGER_PATH,
    PRICES_PATH,
    REPORTS_DIR,
    bitext_rows,
    classifier_case_ids,
    evals_mod,
)

SUITE_NAMES = {"classifier", "bitext-dev", "bitext-test"}
BITEXT_NAMES = ("bitext-dev", "bitext-test")
RUN_CAP, PHASE_CAP, MAX_USAGE_LINES = 250_000, 1_000_000, 700
THRESHOLD = 0.85


def run_mod() -> Any:
    return evals_mod("run")


def settings() -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
    )


def case_ids(suite: str) -> list[str]:
    return classifier_case_ids() if suite == "classifier" else [r["id"] for r in bitext_rows(suite)]


def replay(suite: str, root: Path = CASSETTE_ROOT) -> Any:
    run = run_mod()
    return asyncio.run(
        run.run_suite(
            run.SUITES[suite],
            mode="replay",
            store=CassetteStore(root),
            model_id=settings().model_fast,
        )
    )


# --- registry and the no-skip rule ------------------------------------------------------------


def test_the_registry_holds_exactly_the_five_older_suites_the_six_m6_suites_and_the_demo() -> None:
    suites = run_mod().SUITES
    names = {
        "classifier",
        "bitext-dev",
        "bitext-test",
        "sop-dev",
        "sop-test",
        "reply-dev",
        "reply-test",
        "guard-dev",
        "guard-test",
        "kb-e2e-dev",
        "kb-e2e-test",
        "request-dev",  # M8.0b (m8-plan 4), added to the pinned registry
        "request-test",
        "guard-m8-test",
        "reply-m8-test",
        "golden-dev",  # M8.3
        "golden-test",
        "conversation-dev",  # M10
        "conversation-test",
        "demo",
    }
    assert set(suites) == names
    assert {name: s.name for name, s in suites.items()} == {n: n for n in names}


def test_this_file_never_skips_or_xfails() -> None:
    text = Path(__file__).read_text(encoding="utf-8")
    assert not re.search(r"pytest\.(?:skip|xfail|importorskip)|mark\.(?:skip|xfail)", text)
    assert not re.search(r"^\s*@pytest\.mark\.skip", text, re.MULTILINE)


# --- a miss is a failure (implementation only) ------------------------------------------------


@pytest.mark.parametrize("suite", sorted(SUITE_NAMES))
def test_replay_without_cassettes_reports_every_case_as_a_miss(suite: str, tmp_path: Path) -> None:
    report = replay(suite, tmp_path / "empty")
    ids = case_ids(suite)
    assert sorted(report.misses) == sorted(ids)
    assert report.passed == 0


@pytest.mark.parametrize("suite", sorted(SUITE_NAMES))
def test_main_exits_1_naming_the_cases_and_the_re_record_command(
    suite: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = run_mod().main(
        ["--suite", suite],
        settings=settings(),
        cassette_root=tmp_path / "empty",
        ledger_path=tmp_path / "ledger.jsonl",
    )
    out = capsys.readouterr()
    text = out.out + out.err
    assert code == 1
    assert f"make test-live SUITE={suite}" in text
    missing = [i for i in case_ids(suite) if i not in text]
    assert missing == [], f"cases not named: {missing[:5]}"
    assert not (tmp_path / "ledger.jsonl").exists()  # replay never writes the ledger


# --- replay of the committed cassettes (needs the recording) ----------------------------------


@pytest.fixture(scope="module")
def classifier_report() -> Any:
    return replay("classifier")


@pytest.fixture(scope="module")
def bitext_dev_report() -> Any:
    return replay("bitext-dev")


@pytest.fixture(scope="module")
def bitext_test_report() -> Any:
    return replay("bitext-test")


def test_bitext_dev_replay_has_no_miss_no_errored_case_and_no_threshold(
    bitext_dev_report: Any,
) -> None:
    r = bitext_dev_report
    assert r.misses == [], f"re-record with: make test-live SUITE=bitext-dev ({r.misses[:5]})"
    assert r.failures == [], "the dev sample carries no threshold"
    assert r.cases == 170
    assert 0.0 < r.metrics["accuracy"] <= 1.0  # reported, not gated


def test_bitext_test_replay_has_no_miss_and_reaches_the_threshold(bitext_test_report: Any) -> None:
    r = bitext_test_report
    assert r.misses == [], f"re-record with: make test-live SUITE=bitext-test ({r.misses[:5]})"
    assert r.failures == []
    assert r.cases == 170
    assert r.metrics["accuracy"] >= THRESHOLD


def test_the_old_bitext_suite_name_is_unknown_and_records_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_model(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a model must not be built for an unknown suite")

    for extra in ([], ["--record"]):
        code = run_mod().main(
            ["--suite", "bitext", *extra],
            settings=settings(),
            cassette_root=tmp_path / "cassettes",
            ledger_path=tmp_path / "ledger.jsonl",
            inner_factory=no_model,
        )
        err = capsys.readouterr().err
        assert code == 2
        assert "unknown suite" in err
    assert not (tmp_path / "cassettes").exists()
    assert not (tmp_path / "ledger.jsonl").exists()


@pytest.mark.parametrize("suite", sorted(SUITE_NAMES))
def test_make_eval_is_green_on_the_committed_cassettes(
    suite: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = run_mod().main(
        ["--suite", suite],
        settings=settings(),
        cassette_root=CASSETTE_ROOT,
        ledger_path=tmp_path / "ledger.jsonl",
    )
    out = capsys.readouterr()
    assert code == 0, out.out + out.err


# --- the committed cassettes -------------------------------------------------------------------


def _entries() -> list[tuple[Path, CassetteEntry]]:
    return [
        (p, CassetteEntry.model_validate_json(p.read_text(encoding="utf-8")))
        for p in sorted(CASSETTE_ROOT.rglob("*.json"))
    ]


def test_cassettes_exist_for_the_default_model() -> None:
    model = settings().model_fast
    paths = list((CASSETTE_ROOT / model).glob("*.json"))
    assert len(paths) >= 36 + 340, f"{len(paths)} cassettes under evals/cassettes/{model}"


SOP_SPLITS = {"sop-dev": "dev.jsonl", "sop-test": "test.jsonl"}
ALL_SUITE_NAMES = SUITE_NAMES | set(SOP_SPLITS)


def sop_case_ids(suite: str) -> set[str]:
    """Only the ids of the split's case file (never its expectations)."""
    path = Path(__file__).resolve().parents[3] / "evals" / "sop" / SOP_SPLITS[suite]
    lines = path.read_text(encoding="utf-8").splitlines()
    return {json.loads(ln)["id"] for ln in lines if ln.strip()}


def m64_known() -> dict[str, set[str]]:
    """The case ids of the M6.4 suites (reply, guard, KB end-to-end, demo), from their case files;
    their coverage is demanded by test_m64_cassettes_committed, not here (a split may be recorded
    in part or not yet)."""
    from evals.golden.cases import load_cases as golden
    from fakes.m64_env import demo_cases, guard_pairs, reply_cases, request_cases, selection

    sel = selection()
    return {
        "reply-dev": {c["id"] for c in reply_cases("dev")},
        "reply-test": {c["id"] for c in reply_cases("test")},
        "guard-dev": {p["id"] for p in guard_pairs("dev")},
        "guard-test": {p["id"] for p in guard_pairs("test")},
        "kb-e2e-dev": set(sel["dev"]["answerable"] + sel["dev"]["unanswerable_passing_retrieval"]),
        "kb-e2e-test": set(sel["test"]["answerable"] + sel["test"]["unanswerable"]),
        "request-dev": {c["id"] for c in request_cases("dev")},
        "request-test": {c["id"] for c in request_cases("test")},
        "guard-m8-test": {p["id"] for p in guard_pairs("m8-test")},
        "reply-m8-test": {c["id"] for c in reply_cases("m8-test")},
        "golden-dev": {c.id for c in golden("dev")},
        "golden-test": {c.id for c in golden("test")},
        **{n: {c.id for c in golden(n)} for n in ("conversation-dev", "conversation-test")},
        "demo": {c["id"] for c in demo_cases()},
    }


def test_every_cassette_belongs_to_a_known_case_and_suite_and_none_is_orphaned() -> None:
    """The SOP suites: a cassette names only ids of its own split's file; a split may be
    recorded in part or not yet (sop-test is recorded once, later), so no coverage demand."""
    known = {name: set(case_ids(name)) for name in SUITE_NAMES}
    known.update({name: sop_case_ids(name) for name in SOP_SPLITS})
    m64 = m64_known()
    known.update(m64)
    seen: dict[str, set[str]] = {name: set() for name in known}
    for path, entry in _entries():
        assert entry.suite in known, f"{path.name}: unknown or retired suite {entry.suite!r}"
        assert entry.case_ids, f"{path.name}: names no case"
        unknown = set(entry.case_ids) - known[entry.suite]
        assert not unknown, f"{path.name}: unknown case ids {sorted(unknown)}"
        seen[entry.suite] |= set(entry.case_ids)
        assert path.parent.name == entry.model
    for suite, ids in known.items():
        if suite in SOP_SPLITS or suite in m64:
            continue
        assert ids <= seen[suite], f"{suite}: no cassette names {sorted(ids - seen[suite])[:5]}"


# Gate fix 2, owner ruling R8 (quoted): "The coverage check (every case of a recorded split has a
# cassette) is added now that both recordings exist." The cases that make no model call at all
# (the sender is not verified: nothing is gathered or extracted) are listed explicitly; every
# other case of a split must be named by at least one cassette of its suite and model.
NO_MODEL_CALL: dict[str, set[str]] = {"sop-dev": {"sd-12"}, "sop-test": {"st-20"}}
HAIKU, SONNET = "claude-haiku-5-5", "claude-sonnet-5-5"
SOP_COVERAGE = [
    ("sop-dev", HAIKU),  # gather model fast: gather and extraction on the fast model
    ("sop-dev", SONNET),  # gather model reasoning: its gather turns are recorded on sonnet
    ("sop-test", HAIKU),  # the chosen model, recorded once
]


@pytest.mark.parametrize(("suite", "model"), SOP_COVERAGE)
def test_every_case_of_a_recorded_sop_split_that_calls_a_model_has_a_cassette(
    suite: str, model: str
) -> None:
    covered = {
        case
        for _, entry in _entries()
        if entry.suite == suite and entry.model == model
        for case in entry.case_ids
    }
    missing = sorted(sop_case_ids(suite) - NO_MODEL_CALL[suite] - covered)
    assert not missing, f"{suite} on {model}: no cassette for {missing}"


@pytest.mark.parametrize("suite", sorted(NO_MODEL_CALL))
def test_the_cases_listed_as_making_no_model_call_have_no_cassette_at_all(suite: str) -> None:
    named = {case for _, entry in _entries() if entry.suite == suite for case in entry.case_ids}
    assert not named & NO_MODEL_CALL[suite], "a listed case has a cassette: take it off the list"
    assert NO_MODEL_CALL[suite] <= sop_case_ids(suite)


def test_no_credential_in_a_committed_cassette() -> None:
    from agent.llm.cassette import scan_for_credentials

    paths = list(CASSETTE_ROOT.rglob("*.json"))
    assert paths, "no committed cassette"
    for path in paths:
        assert scan_for_credentials(path.read_text(encoding="utf-8")) == [], path.name


# --- the committed ledger ----------------------------------------------------------------------


def _ledger() -> list[dict[str, Any]]:
    return [json.loads(ln) for ln in LEDGER_PATH.read_text(encoding="utf-8").splitlines() if ln]


FAILED_RUN = "20261220T064941Z-037614"  # the sonnet gather run: every request was refused


def _closing(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [x for x in lines if x["type"] in ("usage", "failure")]


def test_ledger_every_reservation_has_exactly_one_closing_line_and_each_closing_a_reservation() -> (
    None
):
    lines = _ledger()
    reservations = [x["id"] for x in lines if x["type"] == "reservation"]
    closing = [x["id"] for x in _closing(lines)]
    assert any(x["type"] == "usage" for x in lines), "the recording left no usage line"
    assert len(set(reservations)) == len(reservations)
    assert len(set(closing)) == len(closing), "a reservation is closed twice"
    assert set(closing) <= set(reservations), "closing line without a reservation"
    assert set(reservations) <= set(closing), "unsettled reservation"
    assert {x["type"] for x in lines} <= {"reservation", "usage", "failure", "override"}
    # a logged re-recording: a reason, no model and no cost
    overrides = [x for x in lines if x["type"] == "override"]
    assert all(x["reason"].strip() and x["results_file"] for x in overrides)
    assert not any({"model", "cost_micro_usd"} & set(x) for x in overrides)


def test_ledger_the_failed_sonnet_run_is_closed_by_13_failure_lines_of_the_reserved_cost() -> None:
    lines = [x for x in _ledger() if x["run_id"] == FAILED_RUN]
    failures = [x for x in lines if x["type"] == "failure"]
    reservations = {x["id"]: x for x in lines if x["type"] == "reservation"}
    assert len(failures) == 13
    assert {x["error"] for x in failures} == {"AnthropicInvalidRequestError"}
    assert {x["id"] for x in failures} == set(reservations)
    assert all(x["cost_micro_usd"] == reservations[x["id"]]["cost_micro_usd"] for x in failures)
    assert sum(x["cost_micro_usd"] for x in failures) == sum(
        r["cost_micro_usd"] for r in reservations.values()
    )
    assert all(set(x) >= {"run_id", "phase", "suite", "case_id", "model", "at"} for x in failures)
    assert all(isinstance(x["error"], str) and " " not in x["error"] for x in failures)


def test_ledger_m3_spend_is_within_the_caps() -> None:
    lines = _ledger()
    spent = _closing(lines)  # a failed request counts as spent (billing not stated)
    m3 = sum(x["cost_micro_usd"] for x in spent if x["phase"] == "M3")
    assert 0 < m3 <= PHASE_CAP, f"M3 spent {m3} micro-USD"
    per_run: dict[str, int] = {}
    for x in spent:
        per_run[x["run_id"]] = per_run.get(x["run_id"], 0) + x["cost_micro_usd"]
    over = {k: v for k, v in per_run.items() if v > RUN_CAP}
    assert over == {}, f"runs over USD 0.25: {over}"


def test_ledger_m4_total_is_within_the_cap() -> None:
    """Expected M4 live spend is zero; the cap (USD 1.00) holds for zero and for any recording."""
    spent = _closing(_ledger())
    m4 = sum(x["cost_micro_usd"] for x in spent if x["phase"] == "M4")
    assert m4 <= PHASE_CAP, f"M4 spent {m4} micro-USD"


def test_ledger_has_at_most_the_m3_usage_lines_and_one_per_cassette_at_least() -> None:
    """MAX_USAGE_LINES bounds the M3 suites (classifier, bitext*) only; the SOP suites (phase M5)
    have their own spend caps below."""
    lines = _ledger()
    usages = [x for x in lines if x["type"] == "usage"]
    assert usages, "the recording left no usage line"
    m3 = [x for x in usages if x["suite"] in SUITE_NAMES | {"bitext"}]
    assert len(m3) <= MAX_USAGE_LINES, len(m3)
    assert len(usages) >= len(list(CASSETTE_ROOT.rglob("*.json")))


def test_ledger_m5_spend_is_within_the_caps() -> None:
    """M5 phase (usage + failure) at most USD 3.00; every run (usage + failure) at most USD 0.25."""
    spent = _closing(_ledger())
    m5 = sum(x["cost_micro_usd"] for x in spent if x["phase"] == "M5")
    assert m5 <= 3_000_000, f"M5 spent {m5} micro-USD"
    per_run: dict[str, int] = {}
    for x in spent:
        per_run[x["run_id"]] = per_run.get(x["run_id"], 0) + x["cost_micro_usd"]
    over = {k: v for k, v in per_run.items() if v > RUN_CAP}
    assert over == {}, f"runs over USD 0.25: {over}"


def test_ledger_models_are_priced() -> None:
    priced = set(yaml.safe_load(PRICES_PATH.read_text(encoding="utf-8"))["models"])
    used = {x["model"] for x in _ledger() if x["type"] != "override"}
    assert used and used <= priced, sorted(used - priced)


# --- the eval reports (needs the recording) ---------------------------------------------------


def _latest_report(suite: str) -> str:
    found = sorted(REPORTS_DIR.glob(f"*-{suite}.md"))
    assert found, f"evals/reports has no *-{suite}.md"
    return found[-1].read_text(encoding="utf-8")


@pytest.mark.parametrize("suite", sorted(SUITE_NAMES))
def test_the_committed_report_states_the_replay_result(suite: str) -> None:
    text = _latest_report(suite)
    row = re.search(rf"\|\s*{suite}\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|", text)
    assert row, f"no table row for {suite} in the report"
    r = replay(suite)
    assert tuple(int(g) for g in row.groups()) == (
        r.cases,
        r.passed,
        len(r.failures),
        len(r.misses),
    )


@pytest.mark.parametrize("suite", sorted(SUITE_NAMES))
def test_the_committed_report_states_the_classify_prompt_version(suite: str) -> None:
    assert re.search(r"`classify`\s+3\b", _latest_report(suite))


@pytest.mark.parametrize("suite", BITEXT_NAMES)
def test_the_committed_bitext_report_states_the_replayed_accuracy(suite: str) -> None:
    text = _latest_report(suite)
    r = replay(suite)
    assert f"{r.metrics['accuracy']:.3f}" in text


def test_ledger_every_phase_is_known_and_within_the_phase_cap_and_the_project_cap() -> None:
    ledger_mod: Any = importlib.import_module("agent.llm.ledger")
    known_phases: frozenset[str] = ledger_mod.KNOWN_PHASES
    caps = ledger_mod.Caps()
    lines = _ledger()
    assert {x["phase"] for x in lines} <= known_phases, "a ledger line has an unknown phase"
    settled: dict[str, int] = {x["id"]: x["cost_micro_usd"] for x in lines if x["type"] == "usage"}
    totals: dict[str, int] = {}
    for x in lines:
        if x["type"] == "reservation":
            cost: int = settled[x["id"]] if x["id"] in settled else int(x["cost_micro_usd"])
            totals[x["phase"]] = totals.get(x["phase"], 0) + cost
    over = {p: v for p, v in totals.items() if v > caps.phase_micro_usd[p]}
    assert over == {}, f"phase total over its cap: {over}"
    assert sum(totals.values()) <= caps.project_micro_usd


def test_ledger_suite_names_are_known_or_the_historical_bitext_run() -> None:
    historical = {x["run_id"] for x in _ledger() if x["suite"] == "bitext"}
    assert len(historical) <= 1, "the retired suite name `bitext` belongs to the single v2 run"
    if historical:
        (run_id,) = historical
        assert run_id == "20261217T070141Z-1224c6"
        assert {x["suite"] for x in _ledger() if x["run_id"] == run_id} == {"bitext"}
    assert {x["suite"] for x in _ledger()} <= ALL_SUITE_NAMES | set(m64_known()) | {"bitext"}


@pytest.mark.parametrize("suite", BITEXT_NAMES)
def test_each_bitext_sample_was_recorded_once(suite: str) -> None:
    runs = {x["run_id"] for x in _ledger() if x["suite"] == suite}
    assert len(runs) <= 1, f"{suite} recorded in {len(runs)} runs: {sorted(runs)}"


def test_classifier_has_at_most_the_three_old_rounds_and_the_fourth_one() -> None:
    runs = {x["run_id"] for x in _ledger() if x["suite"] == "classifier"}
    assert len(runs) <= 4, sorted(runs)  # owner: a fourth round is allowed for prompt v3
