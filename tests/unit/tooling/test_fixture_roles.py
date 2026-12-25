"""Owner ruling R6 (gate round 2, G4): no fixture connects to Postgres as a role that is not
checked through `fakes.deployed`, and only the listed tests set the model settings of a
service by hand.

Static: every function under `tests/fakes` and `tests/integration` that reads a Postgres URL
setting (`database_url`, `mcp_database_url`, `checkpoint_database_url`) must read it through
`deployed.checked_url(...)` or call `deployed.check_role(...)`. A new fixture that builds its
own DSN from a setting without the check fails here.
"""

from __future__ import annotations

import ast
from pathlib import Path

TESTS = Path(__file__).resolve().parents[2]
URL_SETTINGS = {"database_url", "mcp_database_url", "checkpoint_database_url"}
CHECKS = {"checked_url", "check_role"}
SCANNED = ("fakes", "integration")
# tests that must set a deployed service's model settings by hand, and why
MODEL_SETTING_OVERRIDES = {
    "fakes/public_demo_steps.py": "M9.1: the settings of infra/compose.prod.yml, not the dev stack",
    "unit/agent/llm/test_runtime_live.py": "tests the live-mode guard of Settings itself",
    "unit/agent/llm/test_runtime_baseline.py": "tests the live runtime router",
    "unit/agent/llm/test_live_guard.py": "tests the model_mode values of Settings",
    "unit/agent/llm/test_live_thinking_off.py": "tests the live model builder",
    "unit/tooling/test_container_models_replay.py": "tests compose interpolation of model_mode",
    "unit/evals/test_suites_replay.py": "the eval harness replays; it is not a deployed service",
    "unit/evals/test_run.py": "the eval harness is not a deployed service",
    "bdd/test_classification_live.py": "the @live scenarios",
    "fakes/live_demo_steps.py": "the API of make demo-live (M8.1); no model behind it is real",
}


def functions(path: Path) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]


def reads_url_setting(fn: ast.AST) -> bool:
    return any(
        isinstance(n, ast.Attribute) and n.attr in URL_SETTINGS and isinstance(n.ctx, ast.Load)
        for n in ast.walk(fn)
    )


def names_a_check(fn: ast.AST) -> bool:
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if name in CHECKS:
                return True
    return False


def test_every_fixture_that_reads_a_postgres_url_setting_checks_the_role() -> None:
    unchecked: list[str] = []
    for folder in SCANNED:
        for path in sorted((TESTS / folder).rglob("*.py")):
            if path.name == "deployed.py":
                continue
            for fn in functions(path):
                if reads_url_setting(fn) and not names_a_check(fn):
                    unchecked.append(f"{path.relative_to(TESTS)}::{fn.name}")
    assert not unchecked, (
        "these functions read a Postgres URL setting without deployed.checked_url / check_role "
        f"(R6): {unchecked}"
    )


def test_the_scan_sees_the_known_fixtures() -> None:
    """Guard against a vacuous pass: the scan finds the engines this task fixed."""
    found = {
        f"{p.relative_to(TESTS)}::{fn.name}"
        for folder in SCANNED
        for p in (TESTS / folder).rglob("*.py")
        for fn in functions(p)
        if reads_url_setting(fn) and names_a_check(fn)
    }
    for expected in (
        "fakes/evidence_pg.py::mcp_app_engine",
        "integration/test_checkpoint_storage_pg.py::mcp_app_engine",
        "integration/test_checkpoint_storage_pg.py::app_engine",
        "fakes/durable_env.py::worker_dsn",
    ):
        assert expected in found, expected


def test_worker_settings_of_the_worker_container_test_come_from_the_deployed_table() -> None:
    text = (TESTS / "unit/worker/test_container_replay_miss.py").read_text(encoding="utf-8")
    assert 'deployed.settings_values("worker")' in text
    assert "model_mode=" not in text


def test_only_the_listed_tests_set_model_mode_by_hand() -> None:
    """A test of `unit/worker`, `integration` or `fakes` that builds Settings with a literal
    `model_mode=` bypasses the deployed table; the listed tests do so on purpose."""
    stray = []
    for folder in ("unit/worker", "integration", "fakes"):
        for path in sorted((TESTS / folder).rglob("*.py")):
            rel = str(path.relative_to(TESTS))
            if (
                "model_mode=" in path.read_text(encoding="utf-8")
                and rel not in MODEL_SETTING_OVERRIDES
            ):
                stray.append(rel)
    assert not stray, stray
    for rel in MODEL_SETTING_OVERRIDES:
        assert (TESTS / rel).is_file(), rel
