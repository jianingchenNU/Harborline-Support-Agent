"""Offline eval runner (M3.7): replay by default, collect cassette misses, exit codes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel

from common.config import Settings
from fakes.fake_chat_model import FakeChatModel, FakeResponse
from fakes.llm_api import HAIKU, REPO, evals_module, llm, make_ledger, messages

cassette: Any = llm("cassette")
run: Any = evals_module("run")

CASES = ["c1", "c2", "c3"]
HINT = "make test-live SUITE=fake"


class FakeSuite:
    """Three cases, each one model call whose answer must equal `answer-<case>`."""

    name = "fake"

    def __init__(self) -> None:
        self.started: list[str] = []

    async def run(self, model: BaseChatModel) -> Any:
        passed, failures = 0, []
        for case in CASES:
            self.started.append(case)
            try:
                with cassette.case_context(self.name, case):
                    out = await model.ainvoke(messages(f"question {case}"))
                if out.content == f"answer-{case}":
                    passed += 1
                else:
                    failures.append(f"{case}: wrong answer")
            except Exception as exc:  # a miss must not stop the other cases
                failures.append(f"{case}: {exc}")
        return run.SuiteReport(
            suite=self.name, cases=len(CASES), passed=passed, failures=failures, misses=[]
        )


def make_settings(**over: Any) -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
        **over,
    )


def record(tmp_path: Path, cases: list[str]) -> Any:
    """Record `cases` of the fake suite into tmp_path/cassettes through the real CassetteChatModel
    with a fake inner model; returns the store."""
    store = cassette.CassetteStore(tmp_path / "cassettes")
    inner = FakeChatModel(
        responses=[
            FakeResponse(content=f"answer-{c}", usage={"input_tokens": 100, "output_tokens": 5})
            for c in cases
        ]
    )
    model = cassette.CassetteChatModel(
        HAIKU,
        store,
        mode="record",
        inner=inner,
        ledger=make_ledger(tmp_path, name="seed-ledger.jsonl"),
        max_tokens=1024,
    )
    for c in cases:
        with cassette.case_context("fake", c):
            model.invoke(messages(f"question {c}"))
    return store


@pytest.fixture
def suite(monkeypatch: pytest.MonkeyPatch) -> FakeSuite:
    s = FakeSuite()
    monkeypatch.setattr(run, "SUITES", {"fake": s})
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return s


def test_the_registry_holds_exactly_the_five_older_suites_the_six_m6_suites_and_the_demo() -> None:
    older = {"classifier", "bitext-dev", "bitext-test", "sop-dev", "sop-test"}
    m6 = {"reply-dev", "reply-test", "guard-dev", "guard-test", "kb-e2e-dev", "kb-e2e-test"}
    m8 = {
        "request-dev",
        "request-test",
        "guard-m8-test",
        "reply-m8-test",
        "golden-dev",  # M8.3
        "golden-test",
        "conversation-dev",  # M10
        "conversation-test",
    }  # M8.0b (m8-plan 4), added to the pinned registry
    assert set(run.SUITES) == older | m6 | m8 | {"demo"}


def test_suite_report_fields() -> None:
    r = run.SuiteReport(suite="s", cases=2, passed=1, failures=["x"], misses=["y"])
    assert (r.suite, r.cases, r.passed, r.failures, r.misses) == ("s", 2, 1, ["x"], ["y"])


async def test_run_suite_in_replay_collects_a_miss_and_keeps_going(
    tmp_path: Path, suite: FakeSuite
) -> None:
    store = record(tmp_path, ["c1", "c3"])  # c2 has no cassette
    report = await run.run_suite(suite, mode="replay", store=store, model_id=HAIKU)
    assert report.misses == ["c2"]
    assert report.cases == 3
    assert report.passed == 2
    assert suite.started == CASES  # c3 ran after the miss on c2


async def test_run_suite_all_recorded_is_green(tmp_path: Path, suite: FakeSuite) -> None:
    store = record(tmp_path, CASES)
    report = await run.run_suite(suite, mode="replay", store=store, model_id=HAIKU)
    assert (report.cases, report.passed, report.failures, report.misses) == (3, 3, [], [])


def test_main_unknown_suite_exits_2_and_lists_the_known_ones(
    suite: FakeSuite, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = run.main(
        ["--suite", "nope"],
        settings=make_settings(),
        cassette_root=tmp_path / "cassettes",
        ledger_path=tmp_path / "ledger.jsonl",
    )
    out = capsys.readouterr()
    assert code == 2
    assert "nope" in out.out + out.err
    assert "fake" in out.out + out.err  # the known suites


def test_main_record_without_a_key_exits_3_and_touches_no_ledger(
    suite: FakeSuite, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger_path = tmp_path / "ledger.jsonl"
    code = run.main(
        ["--suite", "fake", "--record"],
        settings=make_settings(anthropic_api_key=None),
        cassette_root=tmp_path / "cassettes",
        ledger_path=ledger_path,
    )
    out = capsys.readouterr()
    assert code == 3
    assert "ANTHROPIC_API_KEY" in out.err
    assert not ledger_path.exists() or ledger_path.read_bytes() == b""
    assert not (tmp_path / "cassettes").exists() or not list(
        (tmp_path / "cassettes").rglob("*.json")
    )
    assert suite.started == []


def test_main_replay_with_a_miss_exits_1_and_names_the_case_and_the_command(
    suite: FakeSuite, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record(tmp_path, ["c1", "c3"])
    code = run.main(
        ["--suite", "fake"],
        settings=make_settings(),
        cassette_root=tmp_path / "cassettes",
        ledger_path=tmp_path / "ledger.jsonl",
    )
    out = capsys.readouterr()
    text = out.out + out.err
    assert code == 1
    assert "c2" in text
    assert HINT in text
    assert not (tmp_path / "ledger.jsonl").exists()  # replay never writes the ledger


def test_main_replay_all_green_exits_0_and_writes_the_report(
    suite: FakeSuite, tmp_path: Path
) -> None:
    record(tmp_path, CASES)
    report = tmp_path / "reports" / "out.md"
    code = run.main(
        ["--suite", "fake", "--report", str(report)],
        settings=make_settings(),
        cassette_root=tmp_path / "cassettes",
        ledger_path=tmp_path / "ledger.jsonl",
    )
    assert code == 0
    text = report.read_text(encoding="utf-8")
    assert "fake" in text
    assert "3" in text  # case count
    assert text.lstrip().startswith("#")  # Markdown


def test_main_report_lists_failures_and_misses(suite: FakeSuite, tmp_path: Path) -> None:
    record(tmp_path, ["c1", "c3"])
    report = tmp_path / "out.md"
    code = run.main(
        ["--suite", "fake", "--report", str(report)],
        settings=make_settings(),
        cassette_root=tmp_path / "cassettes",
        ledger_path=tmp_path / "ledger.jsonl",
    )
    assert code == 1
    assert "c2" in report.read_text(encoding="utf-8")


def test_main_record_with_a_key_uses_the_injected_model_and_the_ledger(
    suite: FakeSuite, tmp_path: Path
) -> None:
    inner = FakeChatModel(
        responses=[
            FakeResponse(content=f"answer-{c}", usage={"input_tokens": 100, "output_tokens": 5})
            for c in CASES
        ]
    )
    ledger_path = tmp_path / "ledger.jsonl"
    code = run.main(
        ["--suite", "fake", "--record"],
        settings=make_settings(anthropic_api_key="not-a-real-key"),
        cassette_root=tmp_path / "cassettes",
        ledger_path=ledger_path,
        inner_factory=lambda *a, **k: inner,  # no real client is ever built
    )
    assert code == 0
    assert len(inner.calls) == 3
    kinds = [json.loads(x)["type"] for x in ledger_path.read_text().splitlines()]
    assert kinds == ["reservation", "usage"] * 3
    assert len(list((tmp_path / "cassettes").rglob("*.json"))) == 3
    # a second, replay-only run is now green and calls nothing
    again = run.main(
        ["--suite", "fake"],
        settings=make_settings(),
        cassette_root=tmp_path / "cassettes",
        ledger_path=ledger_path,
    )
    assert again == 0


def test_the_eval_package_lives_at_the_repo_root() -> None:
    assert (REPO / "evals" / "run.py").is_file()
    assert (REPO / "evals" / "__init__.py").is_file()


# --- M3 gate round 1 (MAJOR-1): the phase and the caps are code, not input -----------------------
def _record_args(tmp_path: Path) -> dict[str, Any]:
    inner = FakeChatModel(
        responses=[
            FakeResponse(content=f"answer-{c}", usage={"input_tokens": 100, "output_tokens": 5})
            for c in CASES
        ]
    )
    return {
        "settings": make_settings(anthropic_api_key="not-a-real-key"),
        "cassette_root": tmp_path / "cassettes",
        "ledger_path": tmp_path / "ledger.jsonl",
        "inner_factory": lambda *a, **k: inner,
    }


def test_the_current_phase_is_a_code_constant() -> None:
    assert run.CURRENT_PHASE == "M10"
    assert run.CURRENT_PHASE in llm("ledger").KNOWN_PHASES


@pytest.mark.parametrize("flag", [["--phase", "M3b"], ["--phase=M4"], ["--phase"]])
def test_main_has_no_phase_option(
    suite: FakeSuite, tmp_path: Path, flag: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    kwargs = _record_args(tmp_path)
    with pytest.raises(SystemExit) as exit_info:
        run.main(["--suite", "fake", "--record", *flag], **kwargs)
    assert exit_info.value.code == 2
    assert "usage" in capsys.readouterr().err.lower()
    assert not (tmp_path / "ledger.jsonl").exists()
    assert not (tmp_path / "cassettes").exists()
    assert suite.started == []


@pytest.mark.parametrize("flag", ["--cap", "--run-cap", "--phase-cap", "--caps", "--budget"])
def test_main_has_no_cap_option(suite: FakeSuite, tmp_path: Path, flag: str) -> None:
    kwargs = _record_args(tmp_path)
    with pytest.raises(SystemExit) as exit_info:
        run.main(["--suite", "fake", "--record", flag, "9999999999"], **kwargs)
    assert exit_info.value.code == 2
    assert not (tmp_path / "ledger.jsonl").exists()


def test_no_environment_variable_changes_the_phase_or_the_caps(
    suite: FakeSuite, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("EVAL_PHASE", "PHASE", "LEDGER_PHASE"):
        monkeypatch.setenv(name, "M3b")
    for name in ("RUN_CAP", "PHASE_CAP", "LEDGER_RUN_CAP", "LEDGER_PHASE_CAP", "PROJECT_CAP"):
        monkeypatch.setenv(name, "999999999999")
    seen: list[Any] = []
    real = run.Ledger

    def spy(*args: Any, **kwargs: Any) -> Any:
        ledger = real(*args, **kwargs)
        seen.append(ledger)
        return ledger

    monkeypatch.setattr(run, "Ledger", spy)
    code = run.main(["--suite", "fake", "--record"], **_record_args(tmp_path))
    assert code == 0
    (ledger,) = seen
    assert ledger.phase == run.CURRENT_PHASE == "M10"
    assert ledger.caps == llm("ledger").Caps()
    phases = {json.loads(x)["phase"] for x in (tmp_path / "ledger.jsonl").read_text().splitlines()}
    assert phases == {"M10"}


def test_run_py_declares_no_option_about_a_cap_or_a_phase() -> None:
    import ast

    tree = ast.parse((REPO / "evals" / "run.py").read_text(encoding="utf-8"))
    options: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "add_argument":
            options += [
                a.value
                for a in node.args
                if isinstance(a, ast.Constant) and isinstance(a.value, str)
            ]
    assert options, "expected the argparse options to be found"
    banned = [o for o in options if "cap" in o.lower() or "phase" in o.lower()]
    assert banned == []


def test_the_make_test_live_recipe_passes_neither_a_phase_nor_a_cap() -> None:
    makefile = (REPO / "Makefile").read_text(encoding="utf-8").splitlines()
    start = next(i for i, ln in enumerate(makefile) if ln.startswith("test-live:"))
    recipe = []
    for ln in makefile[start + 1 :]:
        if not ln.startswith("\t"):
            break
        recipe.append(ln.lower())
    assert recipe
    text = "\n".join(recipe)
    assert "--phase" not in text
    assert "phase" not in text
    assert "cap" not in text.replace("cassette", "")
