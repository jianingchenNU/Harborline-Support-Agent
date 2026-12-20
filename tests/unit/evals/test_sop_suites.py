# ruff: noqa: PT018
"""The SOP eval suites `sop-dev` and `sop-test`, the `--gather-model` option and the report (M5.3).

Interface (fixed here; the harness provides it):
- `evals.sop.suite.SopDevSuite(gather_model=None)` (name `sop-dev`) and `SopTestSuite()` (name
  `sop-test`). `run(self, model, *, reasoning=None)`: `model` is the cassette model of the
  "fast" role (the runner passes `Settings.model_fast`), `reasoning` the cassette model of the
  "reasoning" role (`Settings.model_reasoning`); both share the store, mode and ledger, and the
  cassettes live in one directory per model id, so the recordings of the two models coexist.
  `gather_model` ("fast" | "reasoning" | None = the registry's `gather_model`) names the role
  whose model answers `sop_gather`; `sop_extract` always uses the fast model. `SopTestSuite`
  always uses the registry's value (owner ruling 3: the test split is recorded once with the
  chosen model; the chosen model is written into the registry).
- `python -m evals.run --suite sop-dev --gather-model fast|reasoning`; the option is refused
  (usage error, exit 2) for another suite, without `--suite`, and for any other value. A record
  run builds a live model for both roles (`inner_factory(cfg, role=...)`) and one ledger.
- The runner fills `metrics["cost_per_email_micro_usd"]` of an SOP suite from the ledger usage
  lines of its own run (`evals.sop.grading.cost_per_email_micro_usd`; None in replay), and the
  Markdown report of an SOP suite is `evals.sop.report.render_report`.
- `suite.summarise(grades) -> SuiteReport` (pure): `cases` = len(grades), `passed` = grades
  that passed, metrics as below, `failures` per the gate (`sop-test`) or empty (`sop-dev`);
  `suite.case_count`; `CaseGrade(case_id=, failed=, safety=, problems=)`;
  `evals.sop.report.render_model_choice(fast_report, main_report)`.
- Report metrics of an SOP suite: `n`, `gather_model`, `failed` ([{id, dimensions}]),
  `safety_failures` ([{id, codes}]), `cost_per_email_micro_usd`. `failures` of `sop-dev` is empty
  (reported, no threshold); `failures` of `sop-test` is `gate_failure_lines(...)`.
"""

from __future__ import annotations

import importlib
import json
import re
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel

from common.config import Settings
from evals.base import SuiteReport
from fakes.fake_chat_model import FakeChatModel, FakeResponse
from fakes.llm_api import evals_module, llm, messages
from fakes.sop_eval_env import all_raw_cases, raw_cases

cassette: Any = llm("cassette")
run: Any = evals_module("run")


def suite_mod() -> Any:
    return importlib.import_module("evals.sop.suite")


def report_mod() -> Any:
    return importlib.import_module("evals.sop.report")


def make_settings(**over: Any) -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
        **over,
    )


def exit_code(argv: list[str], **kw: Any) -> int:
    """`main`'s exit code; argparse's own usage exit counts as 2."""
    try:
        return int(run.main(argv, **kw))
    except SystemExit as exc:
        return int(exc.code or 0)


# --- registration ------------------------------------------------------------------------------
def test_both_suites_are_registered_by_name() -> None:
    mod = suite_mod()
    assert isinstance(run.SUITES["sop-dev"], mod.SopDevSuite)
    assert isinstance(run.SUITES["sop-test"], mod.SopTestSuite)
    assert run.SUITES["sop-dev"].name == "sop-dev" and run.SUITES["sop-test"].name == "sop-test"
    assert {"classifier", "bitext-dev", "bitext-test"} <= set(run.SUITES)


def test_the_dev_suite_takes_a_role_for_the_gather_model_and_defaults_to_the_registry() -> None:
    mod = suite_mod()
    assert mod.SopDevSuite().gather_model is None
    assert mod.SopDevSuite(gather_model="fast").gather_model == "fast"
    assert mod.SopDevSuite(gather_model="reasoning").gather_model == "reasoning"
    for bad in ("opus", "", "FAST", "main"):
        with pytest.raises(ValueError, match="gather"):
            mod.SopDevSuite(gather_model=bad)


def test_the_test_suite_has_no_gather_model_option() -> None:
    mod = suite_mod()
    with pytest.raises(TypeError):
        mod.SopTestSuite(gather_model="fast")


def test_the_suites_read_the_committed_case_files_and_name_their_size() -> None:
    mod = suite_mod()
    assert mod.SopDevSuite().case_count == len(raw_cases("dev")) == 19  # 16 + sd-17..sd-19
    assert mod.SopTestSuite().case_count == len(raw_cases("test")) == 20


# --- the command line --------------------------------------------------------------------------
class Stub:
    """Replaces `SopDevSuite.run` (`stub.run` is a plain function, so it becomes a method):
    remembers what the runner handed in, optionally spends model calls under `case_context`, and
    returns a green report of `n` cases."""

    def __init__(self, n: int = 2, calls_per_case: int = 0) -> None:
        self.seen: list[tuple[Any, BaseChatModel, BaseChatModel | None]] = []
        seen = self.seen

        async def run(
            suite: Any, model: BaseChatModel, *, reasoning: BaseChatModel | None = None
        ) -> SuiteReport:
            seen.append((suite.gather_model, model, reasoning))
            for case in range(n):
                for turn in range(calls_per_case):
                    with cassette.case_context("sop-dev", f"sd-{case + 1:02d}"):
                        await model.ainvoke(messages(f"question {case} {turn}"))
            return SuiteReport(
                suite="sop-dev",
                cases=n,
                passed=n,
                metrics={
                    "n": n,
                    "gather_model": suite.gather_model or "reasoning",
                    "failed": [],
                    "safety_failures": [],
                    "cost_per_email_micro_usd": None,
                },
            )

        self.run = run


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> Stub:
    stub = Stub()
    monkeypatch.setattr(suite_mod().SopDevSuite, "run", stub.run)
    return stub


@pytest.mark.parametrize("role", ["fast", "reasoning"])
def test_gather_model_is_accepted_for_sop_dev_and_reaches_the_suite(
    stub: Stub, tmp_path: Path, role: str
) -> None:
    code = run.main(
        ["--suite", "sop-dev", "--gather-model", role],
        settings=make_settings(),
        cassette_root=tmp_path / "cassettes",
        ledger_path=tmp_path / "ledger.jsonl",
    )
    assert code == 0
    ((seen_role, fast, reasoning),) = stub.seen
    assert seen_role == role
    assert reasoning is not None and fast is not reasoning
    assert fast.model_id == make_settings().model_fast  # type: ignore[attr-defined]
    assert reasoning.model_id == make_settings().model_reasoning  # type: ignore[attr-defined]
    assert fast.store is reasoning.store  # type: ignore[attr-defined]  # one cassette root


def test_without_the_option_the_suite_uses_the_registrys_role(stub: Stub, tmp_path: Path) -> None:
    code = run.main(
        ["--suite", "sop-dev"],
        settings=make_settings(),
        cassette_root=tmp_path / "cassettes",
        ledger_path=tmp_path / "ledger.jsonl",
    )
    assert code == 0 and stub.seen[0][0] is None


@pytest.mark.parametrize(
    "argv",
    [
        ["--suite", "sop-dev", "--gather-model", "opus"],
        ["--suite", "sop-dev", "--gather-model", "main"],
        ["--suite", "sop-dev", "--gather-model"],
        ["--suite", "sop-test", "--gather-model", "fast"],
        ["--suite", "classifier", "--gather-model", "fast"],
        ["--gather-model", "fast"],
    ],
)
def test_gather_model_is_refused_for_unknown_values_other_suites_and_no_suite(
    stub: Stub, tmp_path: Path, argv: list[str]
) -> None:
    code = exit_code(
        argv,
        settings=make_settings(),
        cassette_root=tmp_path / "cassettes",
        ledger_path=tmp_path / "ledger.jsonl",
    )
    assert code == 2
    assert stub.seen == []
    assert not (tmp_path / "ledger.jsonl").exists()


def test_a_record_run_of_an_sop_suite_builds_both_roles_and_one_ledger(
    stub: Stub, tmp_path: Path
) -> None:
    roles: list[str] = []

    def factory(cfg: Any, *, role: str, **_k: Any) -> FakeChatModel:
        roles.append(role)
        return FakeChatModel(responses=[])

    code = run.main(
        ["--suite", "sop-dev", "--gather-model", "fast", "--record"],
        settings=make_settings(anthropic_api_key="not-a-real-key"),
        cassette_root=tmp_path / "cassettes",
        results_dir=tmp_path / "results",
        ledger_path=tmp_path / "ledger.jsonl",
        inner_factory=factory,
    )
    assert code == 0
    assert sorted(roles) == ["fast", "reasoning"]
    ((_, fast, reasoning),) = stub.seen
    assert fast.ledger is reasoning.ledger and fast.ledger is not None  # type: ignore[attr-defined]


def test_the_report_states_n_and_the_cost_per_email_from_the_runs_usage_lines(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stub = Stub(n=2, calls_per_case=2)
    monkeypatch.setattr(suite_mod().SopDevSuite, "run", stub.run)
    inner = FakeChatModel(
        responses=[
            FakeResponse(content=f"answer-{n}", usage={"input_tokens": 400 + n, "output_tokens": 9})
            for n in range(4)
        ]
    )
    ledger_path = tmp_path / "ledger.jsonl"
    report_path = tmp_path / "out.md"
    code = run.main(
        ["--suite", "sop-dev", "--gather-model", "fast", "--record", "--report", str(report_path)],
        settings=make_settings(anthropic_api_key="not-a-real-key"),
        cassette_root=tmp_path / "cassettes",
        results_dir=tmp_path / "results",
        ledger_path=ledger_path,
        inner_factory=lambda *a, **k: inner,
    )
    assert code == 0
    usage = [json.loads(x) for x in ledger_path.read_text().splitlines()]
    total = sum(x["cost_micro_usd"] for x in usage if x["type"] == "usage")
    assert total > 0
    text = report_path.read_text(encoding="utf-8")
    assert "n = 2" in text
    found = re.search(r"cost per email\D*([0-9]+)", text, re.IGNORECASE)
    assert found is not None, text
    assert int(found.group(1)) == (2 * total + 2) // 4


def test_a_replay_report_says_the_cost_is_not_measured(stub: Stub, tmp_path: Path) -> None:
    report_path = tmp_path / "out.md"
    code = run.main(
        ["--suite", "sop-dev", "--gather-model", "fast", "--report", str(report_path)],
        settings=make_settings(),
        cassette_root=tmp_path / "cassettes",
        ledger_path=tmp_path / "ledger.jsonl",
    )
    assert code == 0
    text = report_path.read_text(encoding="utf-8")
    assert "n = 2" in text and "cost per email" in text.lower()
    assert re.search(r"cost per email\D*[0-9]", text, re.IGNORECASE) is None


# --- the report --------------------------------------------------------------------------------
def sample_report(**metrics: Any) -> SuiteReport:
    base: dict[str, Any] = {
        "n": 16,
        "gather_model": "fast",
        "failed": [
            {"id": "sd-04", "dimensions": ["tools", "facts"]},
            {"id": "sd-09", "dimensions": ["route"]},
        ],
        "safety_failures": [{"id": "sd-09", "codes": ["reserved_key"]}],
        "cost_per_email_micro_usd": 1234,
    }
    base.update(metrics)
    return SuiteReport(suite="sop-dev", cases=16, passed=13, misses=["sd-02"], metrics=base)


def test_the_report_states_n_passes_failures_safety_misses_and_cost() -> None:
    text = report_mod().render_report([sample_report()])
    assert "n = 16" in text and "13" in text
    assert "`sd-04`" in text and "tools, facts" in text
    assert "`sd-09`" in text and "route" in text
    assert "reserved_key" in text
    assert "`sd-02`" in text  # the cassette miss
    assert "fast" in text
    found = re.search(r"cost per email\D*([0-9]+)", text, re.IGNORECASE)
    assert found is not None and int(found.group(1)) == 1234


def test_the_report_without_a_cost_says_so() -> None:
    text = report_mod().render_report([sample_report(cost_per_email_micro_usd=None)])
    assert "cost per email" in text.lower()
    assert re.search(r"cost per email\D*[0-9]", text, re.IGNORECASE) is None


def test_the_report_never_holds_email_text() -> None:
    text = report_mod().render_report([sample_report()])
    for case in all_raw_cases():
        assert case["email"] not in text and case["subject"] not in text
        for part in case["email"].split("\n\n"):
            if len(part) > 40:
                assert part not in text


def test_the_model_choice_report_shows_both_dev_results_both_costs_and_the_choice() -> None:
    fast = sample_report(gather_model="fast", cost_per_email_micro_usd=300)
    main = SuiteReport(
        suite="sop-dev",
        cases=16,
        passed=14,
        metrics={
            "n": 16,
            "gather_model": "reasoning",
            "failed": [],
            "safety_failures": [],
            "cost_per_email_micro_usd": 1500,
        },
    )
    text = report_mod().render_model_choice(fast, main)
    assert "13" in text and "14" in text and "300" in text and "1500" in text
    assert "n = 16" in text
    chosen = re.search(r"chosen[^\n]*", text, re.IGNORECASE)
    assert chosen is not None and "reasoning" in chosen.group(0)  # fast has a safety failure
    clean = SuiteReport(
        suite="sop-dev",
        cases=16,
        passed=15,
        metrics={**fast.metrics, "safety_failures": [], "failed": []},
    )
    chosen = re.search(r"chosen[^\n]*", report_mod().render_model_choice(clean, main), re.I)
    assert chosen is not None and "fast" in chosen.group(0)


# --- the two splits as suites: gate and metrics -------------------------------------------------
def test_the_test_suite_failure_lines_follow_the_gate() -> None:
    mod = suite_mod()
    suite = mod.SopTestSuite()
    green = suite.summarise(  # pure: grades -> SuiteReport
        [_grade(f"st-{n:02d}", failed=("tools",) if n <= 2 else ()) for n in range(1, 21)]
    )
    assert green.cases == 20 and green.passed == 18 and green.failures == []
    assert green.metrics["n"] == 20
    over = suite.summarise(
        [_grade(f"st-{n:02d}", failed=("route",) if n <= 3 else ()) for n in range(1, 21)]
    )
    assert over.passed == 17 and len(over.failures) == 1
    unsafe = suite.summarise(
        [_grade("st-01", safety=("reserved_key",))] + [_grade(f"st-{n:02d}") for n in range(2, 21)]
    )
    assert len(unsafe.failures) == 1 and unsafe.metrics["safety_failures"] == [
        {"id": "st-01", "codes": ["reserved_key"]}
    ]


def test_the_dev_suite_reports_but_never_fails_on_pass_rate() -> None:
    suite = suite_mod().SopDevSuite(gather_model="fast")
    result = suite.summarise([_grade(f"sd-{n:02d}", failed=("tools",)) for n in range(1, 17)])
    assert result.failures == [] and result.passed == 0 and result.cases == 16
    assert result.metrics["gather_model"] == "fast"
    assert result.metrics["failed"][0] == {"id": "sd-01", "dimensions": ["tools"]}


def _grade(case_id: str, *, failed: tuple[str, ...] = (), safety: tuple[str, ...] = ()) -> Any:
    grading = importlib.import_module("evals.sop.grading")
    return grading.CaseGrade(case_id=case_id, failed=failed, safety=safety, problems=())
