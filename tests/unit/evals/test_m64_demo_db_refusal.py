"""M6.4, owner ruling 2026-12-21: the demo driver and the recorder run on the demo database only.

Interface: `driver.DemoDatabase.current_database(self) -> str` (sync, `select current_database()`
on the settings' database), `driver.database_problem(name) -> str | None` (None only for
`harborline_demo`), and the recorder's `Probes.current_database() -> str`. When the name is
anything else, or cannot be read, the driver exits 2 and the recorder refuses (EXIT_REFUSED, 2)
BEFORE anything is posted; the message names `harborline_demo` and the name found, never a URL or
a password. The reply-rate-limit refusal is unchanged (its tests are in test_m64_demo_clock.py).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from test_m64_demo_recording import FakeProbes, Runner, refusals, run_main

from fakes.m64_env import EVALS, evals_module

PASSWORD = "s3cret-Pw-NEVER-SHOWN"


def driver() -> Any:
    from evals.demo import driver as module

    return module


@pytest.mark.parametrize(
    "name", ["harborline", "odoo", "postgres", "harborline_demo_template", "Harborline_Demo", ""]
)
def test_database_problem_names_what_was_found_and_what_is_required(name: str) -> None:
    problem = driver().database_problem(name)
    assert problem is not None
    assert "harborline_demo" in problem
    if name:
        assert name in problem


def test_only_the_demo_database_is_accepted() -> None:
    assert driver().database_problem("harborline_demo") is None


class Boom(Exception):
    pass


def run_driver_main(
    monkeypatch: pytest.MonkeyPatch, current: Any
) -> tuple[int, list[str], list[str]]:
    import common.config as config

    d = driver()
    # `evals.demo.record` binds `preflight` by name at import: import it before the stubs
    # below, or a first import inside `main` keeps the stub for every later test
    evals_module("demo.record")
    posted: list[str] = []

    class Poster:
        def __init__(self, *a: Any, **k: Any) -> None:
            posted.append("poster")

    class FakeSettings:
        email_webhook_secret = SecretStr("w" * 40)
        database_url = SecretStr(f"postgresql+asyncpg://u:{PASSWORD}@127.0.0.1:1/harborline")

    def run_demo(cases: Any, **kw: Any) -> int:
        posted.append("run_demo")
        return 0

    monkeypatch.setattr(d, "WebhookPoster", Poster)
    monkeypatch.setattr(d, "preflight", lambda cases, seed_dir: [])
    monkeypatch.setattr(d, "current_fingerprint", lambda: "fp")
    monkeypatch.setattr(d, "check_recorded", lambda path, fp: [])
    monkeypatch.setattr(d, "run_demo", run_demo)
    monkeypatch.setattr(d.DemoDatabase, "current_database", current, raising=False)
    monkeypatch.setattr(config, "get_settings", lambda: FakeSettings())
    monkeypatch.setenv(d.PAT_ENV, "hlpat_" + "A" * 43)
    return d.main([]), [], posted


def test_the_driver_refuses_with_two_on_the_dev_database_before_posting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _lines, posted = run_driver_main(monkeypatch, lambda self: "harborline")
    seen = capsys.readouterr()
    assert code == 2
    assert posted == [], "nothing is constructed or posted"
    text = seen.out + seen.err
    assert "harborline_demo" in text
    assert PASSWORD not in text
    assert "postgresql" not in text


def test_the_driver_refuses_when_the_database_name_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(self: Any) -> str:
        raise Boom(f"cannot connect postgresql://u:{PASSWORD}@127.0.0.1:1/harborline")

    code, _lines, posted = run_driver_main(monkeypatch, fail)
    seen = capsys.readouterr()
    assert code == 2
    assert posted == []
    assert PASSWORD not in seen.out + seen.err, "an exception text carried the connection string"


def test_the_driver_goes_on_when_the_database_is_the_demo_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _lines, posted = run_driver_main(monkeypatch, lambda self: "harborline_demo")
    capsys.readouterr()
    assert code == 0
    assert "run_demo" in posted


def test_the_database_check_comes_before_the_poster_in_main() -> None:
    import ast

    src = (EVALS / "demo" / "driver.py").read_text(encoding="utf-8")
    main = next(
        n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef) and n.name == "main"
    )
    first_check = min(
        n.lineno
        for n in ast.walk(main)
        if isinstance(n, ast.Attribute | ast.Name)
        and getattr(n, "attr", getattr(n, "id", "")) in ("current_database", "database_problem")
    )
    first_poster = min(
        n.lineno
        for n in ast.walk(main)
        if isinstance(n, ast.Name) and n.id in ("WebhookPoster", "run_demo")
    )
    assert first_check < first_poster


# --- the recorder ----------------------------------------------------------------------------
def test_a_clean_stack_on_the_demo_database_has_no_refusal() -> None:
    assert refusals_for(FakeProbes()) == []


def refusals_for(probes: Any) -> list[str]:
    from test_m64_demo_recording import make_settings

    return refusals(make_settings(), probes)


@pytest.mark.parametrize("name", ["harborline", "odoo", "harborline_demo_template", ""])
def test_the_recorder_refuses_any_other_database(name: str) -> None:
    problems = refusals_for(FakeProbes(database=name))
    assert any("harborline_demo" in p for p in problems), problems
    if name:
        assert any(name in p for p in problems if "harborline_demo" in p)
    assert all("postgresql" not in p for p in problems)


def test_the_recorder_refuses_when_the_database_cannot_be_read() -> None:
    class Broken(FakeProbes):
        def current_database(self) -> str:
            raise Boom(f"postgresql://u:{PASSWORD}@x/harborline")

    problems = refusals_for(Broken())
    assert problems
    assert PASSWORD not in "\n".join(problems)
    assert any("database" in p.lower() for p in problems)


def test_the_recorder_exits_two_before_the_runner_runs_on_the_dev_database(
    tmp_path: Path,
) -> None:
    runner = Runner()
    code, lines, ran, _recorded = run_main(
        tmp_path, FakeProbes(database="harborline"), runner=runner
    )
    assert code == 2
    assert ran.calls == [], "no model, no post"
    assert any("harborline_demo" in x for x in lines)
    assert PASSWORD not in "\n".join(lines)


def test_the_other_refusals_are_still_reported_with_the_database_one() -> None:
    problems = refusals_for(FakeProbes(database="harborline", alive=True, as_of=date(2026, 1, 1)))
    assert len(problems) >= 3
