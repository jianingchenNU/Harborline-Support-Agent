# ruff: noqa: PT018
"""`make test-live` refuses to re-record a split that already has a committed result (owner
ruling 2026-12-20): "make test-live refuses to record a split that already has a committed
result, unless an explicit override flag is given and logged in the ledger."

Contract (`evals.run.main`):
- a recording (`--record`) of `sop-test`, `sop-dev` (with `--gather-model`: that role's file)
  whose results file `<results_dir>/<date>-<suite>[-<role>].json` exists exits 2 (usage) at once,
  names the file, `--allow-rerecord` and `ALLOW_RERECORD=1` on stderr, and writes nothing: no
  ledger line, no cassette, no model client built, no suite run;
- `--allow-rerecord --rerecord-reason TEXT` (both; `main(results_dir=...)` names the directory,
  default `evals/results`) records, after ONE ledger line of `type` "override" written before any
  reservation: `id`, `run_id`, `phase`, `suite`, `results_file`, `reason`, `at`. The strict ledger
  parser accepts it and it counts as no cost;
- the flag needs `--record` and a reason; replay is never refused (results files are produced by
  replay); suites without a results file (classifier, bitext) are not guarded;
- `make test-live` passes the flag only when `ALLOW_RERECORD=1` (reason `RERECORD_REASON`).
No model is called: the SOP suite run is replaced by a fake and the inner model is a fake.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from common.config import Settings
from fakes.fake_chat_model import FakeChatModel
from fakes.llm_api import REPO, evals_module, llm

run: Any = evals_module("run")
PRICES = REPO / "evals" / "ledger" / "prices.yaml"


def make_settings() -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
        anthropic_api_key="not-a-real-key",
    )


class Env:
    """One main() call with every collaborator faked; remembers what happened and when."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.results = tmp / "results"
        self.results.mkdir()
        self.ledger = tmp / "ledger.jsonl"
        self.cassettes = tmp / "cassettes"
        self.clients_built = 0
        self.suites_run: list[str] = []
        self.ledger_at_run: list[str] = []

    def committed(self, name: str) -> None:
        (self.results / name).write_text("{}", encoding="utf-8")

    def call(self, *argv: str, with_results_dir: bool = True) -> int:
        def factory(*_a: Any, **_k: Any) -> FakeChatModel:
            self.clients_built += 1
            return FakeChatModel(responses=[])

        extra: dict[str, Any] = {"results_dir": self.results} if with_results_dir else {}
        return run.main(
            list(argv),
            settings=make_settings(),
            cassette_root=self.cassettes,
            ledger_path=self.ledger,
            inner_factory=factory,
            **extra,
        )

    def lines(self) -> list[dict[str, Any]]:
        if not self.ledger.exists():
            return []
        return [json.loads(x) for x in self.ledger.read_text().splitlines() if x]


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    e = Env(tmp_path)

    async def fake_run_sop_suite(suite: Any, **kwargs: Any) -> Any:
        e.suites_run.append(suite.name)
        e.ledger_at_run = e.ledger.read_text().splitlines() if e.ledger.exists() else []
        return run.SuiteReport(suite=suite.name, cases=0, passed=0, failures=[], misses=[])

    monkeypatch.setattr(run, "run_sop_suite", fake_run_sop_suite)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return e


REFUSED = [
    (["--suite", "sop-test"], "2026-12-20-sop-test.json"),
    (["--suite", "sop-dev", "--gather-model", "fast"], "2026-12-20-sop-dev-fast.json"),
    (["--suite", "sop-dev", "--gather-model", "reasoning"], "2026-12-20-sop-dev-reasoning.json"),
    (["--suite", "sop-dev"], "2026-12-20-sop-dev-fast.json"),
]


@pytest.mark.parametrize(("argv", "committed"), REFUSED)
def test_a_split_with_a_committed_result_is_not_recorded(
    env: Env, argv: list[str], committed: str, capsys: pytest.CaptureFixture[str]
) -> None:
    env.committed(committed)
    code = env.call(*argv, "--record")
    err = capsys.readouterr().err
    assert code == 2
    assert committed in err and "--allow-rerecord" in err and "ALLOW_RERECORD=1" in err
    assert env.lines() == []
    assert not env.cassettes.exists() or not list(env.cassettes.rglob("*.json"))
    assert env.clients_built == 0 and env.suites_run == []


def test_a_dev_role_without_its_own_committed_result_is_recorded(env: Env) -> None:
    env.committed("2026-12-20-sop-dev-reasoning.json")
    assert env.call("--suite", "sop-dev", "--gather-model", "fast", "--record") == 0
    assert env.suites_run == ["sop-dev"]
    assert [x["type"] for x in env.lines()] == []  # no override: nothing was overridden


def test_a_split_without_a_committed_result_is_recorded_without_an_override(env: Env) -> None:
    assert env.call("--suite", "sop-test", "--record") == 0
    assert env.suites_run == ["sop-test"]
    assert all(x["type"] != "override" for x in env.lines())


def test_replay_is_never_refused(env: Env) -> None:
    env.committed("2026-12-20-sop-test.json")
    env.call("--suite", "sop-test")  # exit code 0 or 1 (misses); not the guard's refusal
    assert env.suites_run == ["sop-test"] and not env.ledger.exists()


def test_a_suite_without_results_files_is_not_guarded(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.committed("2026-12-20-sop-test.json")
    seen: list[str] = []

    class Plain:
        name = "classifier"

        async def run(self, model: Any) -> Any:
            seen.append("ran")
            return run.SuiteReport(suite="classifier", cases=0, passed=0, failures=[], misses=[])

    monkeypatch.setattr(run, "SUITES", {"classifier": Plain()})
    assert env.call("--suite", "classifier", "--record") == 0 and seen == ["ran"]


@pytest.mark.parametrize(("argv", "committed"), REFUSED)
def test_the_flag_records_after_one_override_line_written_before_the_run(
    env: Env, argv: list[str], committed: str
) -> None:
    env.committed(committed)
    reason = "prompt sop_gather v6 needs a fresh recording"
    code = env.call(*argv, "--record", "--allow-rerecord", "--rerecord-reason", reason)
    assert code == 0
    assert env.suites_run == [argv[1]]
    (override,) = [x for x in env.lines() if x["type"] == "override"]
    assert override["suite"] == argv[1]
    assert override["results_file"] == committed
    assert override["reason"] == reason
    assert override["phase"] == run.CURRENT_PHASE
    assert re.fullmatch(r"\d{8}T\d{6}Z-[0-9a-f]+", override["run_id"])
    keys = {"type", "id", "run_id", "phase", "suite", "results_file", "reason", "at"}
    assert set(override) >= keys
    # written before the suite (so before any reservation), and as the first line of the file
    assert len(env.ledger_at_run) == 1 and json.loads(env.ledger_at_run[0]) == override
    assert env.lines()[0] == override


def test_the_strict_ledger_parser_accepts_the_override_line_and_it_costs_nothing(env: Env) -> None:
    env.committed("2026-12-20-sop-test.json")
    assert (
        env.call(
            "--suite", "sop-test", "--record", "--allow-rerecord", "--rerecord-reason", "because"
        )
        == 0
    )
    ledger_mod = llm("ledger")
    table = llm("prices").PriceTable.load(PRICES)
    ledger = ledger_mod.Ledger(env.ledger, table, phase=run.CURRENT_PHASE, run_id="check")
    assert ledger.project_total() == 0 and ledger.phase_total() == 0


@pytest.mark.parametrize(
    "extra",
    [
        ["--allow-rerecord"],  # no reason
        ["--allow-rerecord", "--rerecord-reason", "  "],  # a blank reason
        ["--rerecord-reason", "x"],  # a reason without the flag
    ],
)
def test_the_override_needs_the_flag_and_a_reason(env: Env, extra: list[str]) -> None:
    env.committed("2026-12-20-sop-test.json")
    assert env.call("--suite", "sop-test", "--record", *extra) == 2
    assert not env.ledger.exists() or env.ledger.read_bytes() == b""
    assert env.clients_built == 0 and env.suites_run == []


def test_the_flag_without_record_is_a_usage_error(env: Env) -> None:
    assert env.call("--suite", "sop-test", "--allow-rerecord", "--rerecord-reason", "x") == 2
    assert env.suites_run == []


def test_the_real_committed_results_refuse_with_the_default_results_dir(
    env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run.RESULTS_DIR == REPO / "evals" / "results"
    assert (REPO / "evals" / "results" / "2026-12-20-sop-test.json").is_file()
    code = env.call("--suite", "sop-test", "--record", with_results_dir=False)
    assert code == 2 and "2026-12-20-sop-test.json" in capsys.readouterr().err
    assert env.clients_built == 0 and env.suites_run == []


# --- the Make target --------------------------------------------------------------------------
def test_make_test_live_passes_the_override_only_when_asked() -> None:
    text = (REPO / "Makefile").read_text(encoding="utf-8")
    target = re.search(r"^test-live:.*?(?=^\S|\Z)", text, re.MULTILINE | re.DOTALL)
    assert target is not None
    recipe = target.group(0)
    assert re.search(r"\$\(if \$\(ALLOW_RERECORD\),[^)]*--allow-rerecord", recipe)
    assert re.search(r"--rerecord-reason", recipe) and "RERECORD_REASON" in recipe
    assert "ALLOW_RERECORD" in recipe.splitlines()[0]  # the help line names the override
