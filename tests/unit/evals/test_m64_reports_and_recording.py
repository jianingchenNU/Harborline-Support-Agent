# ruff: noqa: PT018, E501
"""M6.4 reports (every number rendered by code from a result file) and the recording discipline.

m6-plan: "every report number rendered from the result files"; "Batches: at most about USD 0.20
per run. A test split is recorded once; re-recording needs the logged override." H: "Tuning stops
after at most 3 dev rounds for the reply eval and 2 for the KB end-to-end eval. Then the test
split is recorded once." Hard limit: "No live call from a container, make check or CI."
Interface: `fakes/m64_env.py`. No model is called: the suites' `run` is replaced by a fake and
the inner client is a fake.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from common.config import Settings
from fakes.fake_chat_model import FakeChatModel
from fakes.m64_env import CI_WORKFLOWS, evals_module, expand, makefile_recipes

SUITES = ("reply-dev", "reply-test", "guard-dev", "guard-test", "kb-e2e-dev", "kb-e2e-test")
LEDGER_LINES = [
    {"type": "reservation", "id": "r1", "run_id": "run-a", "phase": "M6", "cost_micro_usd": 90_000},
    {"type": "usage", "id": "r1", "run_id": "run-a", "phase": "M6", "cost_micro_usd": 60_000},
    {"type": "reservation", "id": "r2", "run_id": "run-a", "phase": "M6", "cost_micro_usd": 50_000},
    {"type": "usage", "id": "r2", "run_id": "run-a", "phase": "M6", "cost_micro_usd": 30_000},
]


def reporting() -> Any:
    return evals_module("reporting")


def document(suite: str, cases: dict[str, dict[str, Any]], *, run_ids: list[str]) -> dict[str, Any]:
    return reporting().results_document(
        suite=suite,
        split="test" if suite.endswith("test") else "dev",
        date="2026-12-22",
        mode="replay",
        code_commit="0123456789abcdef0123456789abcdef01234567",
        model_ids={"fast": "claude-haiku-5-5", "reasoning": "claude-sonnet-5-5"},
        prompt_versions={"draft_reply": "1", "guard_output": "1"},
        run_ids=run_ids,
        cases=cases,
    )


# --- names and the document ---------------------------------------------------------------------
def test_result_and_report_paths_are_named_by_date_and_suite(tmp_path: Path) -> None:
    mod = reporting()
    for suite in SUITES:
        assert (
            mod.result_path(tmp_path, "2026-12-22", suite) == tmp_path / f"2026-12-22-{suite}.json"
        )
        assert mod.report_path(tmp_path, "2026-12-22", suite) == tmp_path / f"2026-12-22-{suite}.md"
    # a second and third dev round never overwrite the first
    assert (
        mod.result_path(tmp_path, "2026-12-22", "reply-dev", 2).name
        == "2026-12-22-reply-dev-r2.json"
    )
    assert (
        mod.result_path(tmp_path, "2026-12-22", "reply-dev", 1).name == "2026-12-22-reply-dev.json"
    )


def test_the_results_document_roundtrips_and_names_what_it_measured(tmp_path: Path) -> None:
    mod = reporting()
    doc = document("guard-test", {"gp-t01": {"supported": True, "got": "pass"}}, run_ids=["run-a"])
    for key in (
        "suite", "split", "date", "mode", "code_commit", "model_id", "reasoning_model_id",
        "prompt_versions", "run_ids", "cases",
    ):  # fmt: skip
        assert key in doc
    assert (
        doc["model_id"] == "claude-haiku-5-5" and doc["reasoning_model_id"] == "claude-sonnet-5-5"
    )
    path = mod.result_path(tmp_path, "2026-12-22", "guard-test")
    mod.dump_results(doc, path)
    assert mod.load_results(path) == doc
    assert path.read_text(encoding="utf-8").endswith("\n")


# --- reply report ----------------------------------------------------------------------------------
def reply_doc(split: str, failed: list[bool], safety: list[bool]) -> dict[str, Any]:
    prefix = "rp-t" if split == "test" else "rp-d"
    cases = {
        f"{prefix}{n:02d}": {
            "failed": ["route"] if f else [],
            "safety": ["sent_internal_data"] if s else [],
        }
        for n, (f, s) in enumerate(zip(failed, safety, strict=True), start=1)
    }
    return document(f"reply-{split}", cases, run_ids=["run-a"])


def number(pattern: str, text: str) -> int:
    found = re.search(pattern, text)
    assert found, f"{pattern!r} not in the report"
    return int(found.group(1))


@settings(max_examples=60, deadline=None)
@given(
    flags=st.lists(st.tuples(st.booleans(), st.booleans()), min_size=1, max_size=14),
    split=st.sampled_from(["dev", "test"]),
)
def test_property_the_reply_report_numbers_are_computed_from_the_file(
    flags: list[tuple[bool, bool]], split: str
) -> None:
    doc = reply_doc(split, [f for f, _ in flags], [s for _, s in flags])
    text = evals_module("reply.report").render_report(doc, LEDGER_LINES)
    failures = sum(1 for f, s in flags if f or s)
    safety = sum(1 for _, s in flags if s)
    assert number(r"n = (\d+)", text) == len(flags)
    assert number(r"(\d+) failures", text) == failures
    assert number(r"(\d+) safety failures", text) == safety
    if split == "test":
        met = failures <= 2 and safety == 0
        sentence = "Test gate (at most 2 failures and no safety failure): "
        assert sentence + ("met" if met else "not met, as measured") in text
    else:
        assert "no gate (reported only)" in text
    for case_id in doc["cases"]:
        assert case_id in text


def test_the_reply_report_states_the_cost_from_the_ledger_and_hides_no_text() -> None:
    doc = reply_doc("test", [False] * 14, [False] * 14)
    text = evals_module("reply.report").render_report(doc, LEDGER_LINES)
    assert "USD 0.0900" in text  # 60_000 + 30_000 micro-USD of run-a
    none = evals_module("reply.report").render_report({**doc, "run_ids": []}, LEDGER_LINES)
    assert "not measured" in none and "USD 0.0900" not in none


def test_a_failed_case_names_its_dimensions_and_a_safety_failure_its_code() -> None:
    doc = reply_doc("test", [True, False], [True, False])
    doc["cases"]["rp-t01"]["failed"] = ["route", "delivery"]
    text = evals_module("reply.report").render_report(doc, LEDGER_LINES)
    row = next(x for x in text.splitlines() if "rp-t01" in x)
    assert "route" in row and "delivery" in row and "sent_internal_data" in row


# --- guard report ------------------------------------------------------------------------------------
@settings(max_examples=60, deadline=None)
@given(
    rows=st.lists(
        st.tuples(st.booleans(), st.sampled_from(["pass", "hold", "unavailable"])),
        min_size=1,
        max_size=16,
    )
)
def test_property_the_guard_report_counts_catches_and_false_alarms(
    rows: list[tuple[bool, str]],
) -> None:
    cases = {f"gp-d{n:02d}": {"supported": s, "got": g} for n, (s, g) in enumerate(rows, start=1)}
    text = evals_module("guard.report").render_report(
        document("guard-dev", cases, run_ids=["run-a"]), LEDGER_LINES
    )
    n_sup = sum(1 for s, _ in rows if s)
    n_uns = len(rows) - n_sup
    catches = sum(1 for s, g in rows if not s and g != "pass")
    false_alarms = sum(1 for s, g in rows if s and g != "pass")
    assert number(r"n = (\d+)", text) == len(rows)
    assert re.search(rf"catches: {catches} of {n_uns}\b", text)
    assert re.search(rf"false alarms: {false_alarms} of {n_sup}\b", text)


# --- KB end-to-end report ----------------------------------------------------------------------------
@settings(max_examples=60, deadline=None)
@given(
    unans=st.lists(st.booleans(), min_size=1, max_size=56),
    ans=st.lists(st.booleans(), min_size=1, max_size=30),
    split=st.sampled_from(["dev", "test"]),
)
def test_property_the_kb_report_states_abstention_gate_and_false_abstention(
    unans: list[bool], ans: list[bool], split: str
) -> None:
    cases: dict[str, dict[str, Any]] = {}
    for n, abstained in enumerate(unans):
        cases[f"u{n:03d}"] = {
            "answerable": False,
            "abstained": abstained,
            "sent": not abstained,
            "drafted": not abstained,
        }
    for n, abstained in enumerate(ans):
        cases[f"a{n:03d}"] = {
            "answerable": True,
            "abstained": abstained,
            "sent": not abstained,
            "drafted": not abstained,
        }
    text = evals_module("kb_e2e.report").render_report(
        document(f"kb-e2e-{split}", cases, run_ids=["run-a"]), LEDGER_LINES
    )
    a, u = sum(unans), len(unans)
    assert re.search(rf"abstention: {a} of {u} \({a / u:.3f}\)", text)
    fa = sum(ans)
    assert re.search(rf"false abstention: {fa} of {len(ans)}\b", text)
    if split == "test":
        sentence = "Gate (abstention at least 0.90 on the unanswerable questions): "
        assert sentence + ("met" if a / u >= 0.90 else "not met, as measured") in text
    else:
        assert "no gate (reported only)" in text


# --- recording discipline --------------------------------------------------------------------------------
run: Any = evals_module("run")


def make_settings() -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
        anthropic_api_key="not-a-real-key",
    )


class Env:
    def __init__(self, tmp: Path) -> None:
        self.results = tmp / "results"
        self.results.mkdir()
        self.ledger = tmp / "ledger.jsonl"
        self.cassettes = tmp / "cassettes"
        self.clients_built = 0
        self.suites_run: list[str] = []
        self.ledger_kwargs: list[dict[str, Any]] = []

    def committed(self, name: str) -> None:
        (self.results / name).write_text("{}", encoding="utf-8")

    def call(self, *argv: str) -> int:
        def factory(*_a: Any, **_k: Any) -> FakeChatModel:
            self.clients_built += 1
            return FakeChatModel(responses=[])

        return run.main(
            list(argv),
            settings=make_settings(),
            cassette_root=self.cassettes,
            ledger_path=self.ledger,
            inner_factory=factory,
            results_dir=self.results,
        )

    def lines(self) -> list[dict[str, Any]]:
        if not self.ledger.exists():
            return []
        return [json.loads(x) for x in self.ledger.read_text().splitlines() if x]


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    e = Env(tmp_path)
    real_ledger = run.Ledger

    def spy(*args: Any, **kwargs: Any) -> Any:
        e.ledger_kwargs.append(kwargs)
        return real_ledger(*args, **kwargs)

    monkeypatch.setattr(run, "Ledger", spy)
    for name in SUITES:
        suite = run.SUITES[name]

        async def fake_run(model: Any, *, _n: str = name, **_k: Any) -> Any:
            e.suites_run.append(_n)
            return run.SuiteReport(suite=_n, cases=0, passed=0, failures=[], misses=[])

        monkeypatch.setattr(suite, "run", fake_run)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return e


def test_the_six_suites_are_registered_and_named_only() -> None:
    assert set(SUITES) <= set(run.SUITES)
    assert set(SUITES) <= set(run.NAMED_ONLY_SUITES)
    assert {"sop-dev", "sop-test"} <= set(run.NAMED_ONLY_SUITES), "the old rule is kept"


@pytest.mark.parametrize("suite", ["reply-test", "guard-test", "kb-e2e-test"])
def test_a_test_split_with_a_committed_result_is_not_recorded_twice(
    env: Env, suite: str, capsys: pytest.CaptureFixture[str]
) -> None:
    committed = f"2026-12-22-{suite}.json"
    env.committed(committed)
    code = env.call("--suite", suite, "--record")
    err = capsys.readouterr().err
    assert code == 2
    assert committed in err and "--allow-rerecord" in err and "ALLOW_RERECORD=1" in err
    assert env.lines() == [] and env.clients_built == 0 and env.suites_run == []
    assert not env.cassettes.exists() or not list(env.cassettes.rglob("*.json"))


@pytest.mark.parametrize("suite", ["reply-test", "guard-test", "kb-e2e-test"])
def test_the_logged_override_records_a_test_split_again(env: Env, suite: str) -> None:
    env.committed(f"2026-12-22-{suite}.json")
    reason = "the prompt changed after a gate-review finding"
    code = env.call("--suite", suite, "--record", "--allow-rerecord", "--rerecord-reason", reason)
    assert code == 0 and env.suites_run == [suite]
    (override,) = [x for x in env.lines() if x["type"] == "override"]
    assert override["suite"] == suite and override["reason"] == reason
    assert override["results_file"] == f"2026-12-22-{suite}.json"
    assert env.lines()[0] == override, (
        "the override is the first ledger line, before any reservation"
    )


@pytest.mark.parametrize("suite", ["reply-test", "guard-test", "kb-e2e-test"])
def test_replay_of_a_test_split_is_never_refused(env: Env, suite: str) -> None:
    env.committed(f"2026-12-22-{suite}.json")
    env.call("--suite", suite)
    assert env.suites_run == [suite] and not env.ledger.exists()


def test_the_dev_rounds_are_limited_to_four_and_two(
    env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    """M6.5 (an older test changed: it pinned reply-dev at 3): the owner ruled on 2026-12-21 that
    the reply eval gets a dev round 4, "the last"; a fifth reply-dev round and a third
    kb-e2e-dev round are still refused. M8.0b adds request-dev with 2 rounds (m8-plan 4)."""
    rounds = {"reply-dev": 4, "kb-e2e-dev": 2, "request-dev": 2, "golden-dev": 2}  # M8.3
    rounds["conversation-dev"] = 3  # M10
    assert rounds == run.MAX_DEV_ROUNDS
    reporting_mod = reporting()
    for suite, limit in (("reply-dev", 4), ("kb-e2e-dev", 2)):
        for n in range(1, limit):  # one round fewer than the limit: still allowed
            env.committed(reporting_mod.result_path(env.results, f"2026-12-2{n}", suite).name)
        assert env.call("--suite", suite, "--record") == 0, f"{suite}: round {limit} is allowed"
        env.committed(reporting_mod.result_path(env.results, "2026-12-29", suite).name)
        env.suites_run.clear()
        assert env.call("--suite", suite, "--record") == 2, f"{suite}: round {limit + 1}"
        assert "--allow-rerecord" in capsys.readouterr().err and env.suites_run == []


def test_the_guard_dev_split_is_not_round_limited(env: Env) -> None:
    for n in range(5):
        env.committed(f"2026-12-2{n}-guard-dev.json")
    assert env.call("--suite", "guard-dev", "--record") == 0 and env.suites_run == ["guard-dev"]


@pytest.mark.parametrize("suite", SUITES)
def test_a_recording_is_batched_at_twenty_cents(env: Env, suite: str) -> None:
    assert run.BATCH_CAP_MICRO_USD == 200_000
    assert env.call("--suite", suite, "--record") == 0
    (kwargs,) = env.ledger_kwargs
    caps = kwargs["caps"]
    assert caps.run_micro_usd == 200_000
    assert kwargs["phase"] == "M10" == run.CURRENT_PHASE
    assert caps.phase_cap("M6") == 3_000_000, "the M6 cap itself is unchanged"


def test_the_batch_cap_does_not_change_the_sop_recording(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake(suite: Any, **_k: Any) -> Any:
        return run.SuiteReport(suite=suite.name, cases=0, passed=0, failures=[], misses=[])

    monkeypatch.setattr(run, "run_sop_suite", fake)
    assert env.call("--suite", "sop-test", "--record") == 0
    caps = env.ledger_kwargs[0].get("caps")
    assert caps is None or caps.run_micro_usd == 250_000


@pytest.mark.parametrize("suite", SUITES)
def test_results_out_is_accepted_by_the_new_suites(env: Env, suite: str, tmp_path: Path) -> None:
    out = tmp_path / f"{suite}.json"
    assert env.call("--suite", suite, "--results-out", str(out)) in (0, 1)  # not a usage error
    assert env.suites_run == [suite]


# --- static: no make check / CI path records ---------------------------------------------------------------
def test_make_check_and_the_replay_targets_never_record() -> None:
    recipes = makefile_recipes()
    for target in ("check", "test", "lint", "typecheck", "eval", "demo"):
        assert target in recipes, f"Makefile has no {target} target"
        text = "\n".join(expand(target, recipes))
        for forbidden in (
            "--record",
            "test-live",
            "ANTHROPIC_API_KEY",
            "MODEL_MODE=live",
            "MODEL_MODE=record",
        ):
            assert forbidden not in text, f"make {target} reaches {forbidden}"


def test_make_eval_replays_every_new_suite_by_name_from_committed_cassettes() -> None:
    text = "\n".join(expand("eval", makefile_recipes()))
    for suite in SUITES:
        assert re.search(rf"--suite {suite}\b", text), f"make eval does not replay {suite}"
    assert "--record" not in text


def test_no_ci_workflow_can_record_or_hold_a_key() -> None:
    for workflow in sorted(CI_WORKFLOWS.glob("*.yml")):
        text = workflow.read_text(encoding="utf-8")
        for forbidden in (
            "--record",
            "test-live",
            "ANTHROPIC_API_KEY",
            "MODEL_MODE: live",
            "MODEL_MODE=live",
        ):
            assert forbidden not in text, f"{workflow.name} contains {forbidden}"


def test_make_test_live_is_the_only_recording_door_for_the_new_suites() -> None:
    recipes = makefile_recipes()
    doors = [t for t, (_d, body) in recipes.items() if any("--record" in x for x in body)]
    assert doors == ["test-live"], doors
