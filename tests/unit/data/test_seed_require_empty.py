"""Gate B1/N4: `make seed` must refuse a database that already holds seeded rows. No Docker."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import seed_odoo as seed_odoo_module
import snapshot_guard  # pyright: ignore[reportMissingImports]
from seed_odoo import SeedError, SeedRunner
from test_sanity import good_build

ROOT = Path(__file__).resolve().parents[3]
MAKEFILE = (ROOT / "Makefile").read_text(encoding="utf-8")
COMPOSE = ["docker", "compose", "-f", "c.yml"]
SQL = (
    "select (select count(*) from sale_order where x_seed_ref is not null) "
    "+ (select count(*) from res_partner where x_seed_ref is not null)"
)


class Recorder:
    """Recording `run`: psql calls answer `count`; everything else looks like a good seed."""

    def __init__(self, count: str = "0\n") -> None:
        self.count = count
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> Any:
        self.calls.append(list(argv))

        class Done:
            returncode = 0
            stderr = ""

        done = Done()
        if "psql" in argv:
            done.stdout = self.count  # type: ignore[attr-defined]
        else:
            done.stdout = (  # type: ignore[attr-defined]
                'HL_SEED_RESULT={"orders": 1}\nHL_SEED_TOTALS={"orders": 1}\n'
            )
        return done

    def psql_calls(self) -> list[list[str]]:
        return [c for c in self.calls if "psql" in c]


def _patch_runner(monkeypatch: pytest.MonkeyPatch, run: Recorder, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        seed_odoo_module,
        "SeedRunner",
        lambda compose, db="odoo": SeedRunner(compose, run=run, db=db),
    )


# --------------------------------------------------------------------------- psql_scalar


def test_psql_scalar_builds_the_psql_argv_and_parses_an_int() -> None:
    run = Recorder("17\n")
    runner: Any = SeedRunner(COMPOSE, run=run, db="mydb")
    assert runner.psql_scalar("select 17") == 17
    [argv] = run.calls
    assert argv == [
        *COMPOSE,
        "exec",
        "-T",
        "postgres",
        "psql",
        "-U",
        "postgres",
        "-d",
        "mydb",
        "-tA",
        "-c",
        "select 17",
    ]


# --------------------------------------------------------------------------- require_empty_database


def test_require_empty_database_raises_with_hint_and_count() -> None:
    run = Recorder("42\n")
    with pytest.raises(SeedError) as exc:
        seed_odoo_module.require_empty_database(SeedRunner(COMPOSE, run=run))
    assert "make odoo-fresh" in str(exc.value)
    assert "42" in str(exc.value)
    [argv] = run.calls
    assert argv[-1] == SQL
    assert argv[argv.index("-d") + 1] == "odoo"


def test_require_empty_database_returns_silently_when_zero() -> None:
    run = Recorder("0\n")
    assert seed_odoo_module.require_empty_database(SeedRunner(COMPOSE, run=run)) is None
    assert len(run.calls) == 1


# --------------------------------------------------------------------------- main --require-empty


def test_main_require_empty_non_empty_db_stops_after_one_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run = Recorder("5\n")
    _patch_runner(monkeypatch, run, tmp_path)
    code = seed_odoo_module.main(
        ["--build", str(good_build(tmp_path)), "--logistics", "--require-empty"]
    )
    err = capsys.readouterr().err
    assert code == 1
    assert err.strip().splitlines()[-1].startswith("seed: error:")
    assert "make odoo-fresh" in err
    assert "5" in err
    assert len(run.calls) == 1
    assert "psql" in run.calls[0]


def test_main_require_empty_empty_db_queries_first_then_seeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Recorder("0\n")
    _patch_runner(monkeypatch, run, tmp_path)
    seed_odoo_module.main(["--build", str(good_build(tmp_path)), "--require-empty"])
    assert "psql" in run.calls[0]
    assert len(run.psql_calls()) == 1
    assert len(run.calls) > 1
    assert any("shell" in c for c in run.calls[1:])


def test_main_without_the_flag_never_queries_postgres(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Recorder("99\n")
    _patch_runner(monkeypatch, run, tmp_path)
    seed_odoo_module.main(["--build", str(good_build(tmp_path))])
    assert run.psql_calls() == []
    assert run.calls


# --------------------------------------------------------------------------- Makefile wiring


def _recipe(target: str) -> str:
    m = re.search(rf"^{re.escape(target)}:[^\n]*\n((?:\t[^\n]*\n?|\n(?=\t))*)", MAKEFILE, re.M)
    return m.group(0) if m else ""


def test_make_seed_passes_require_empty() -> None:
    body = _recipe("seed")
    assert "seed_odoo.py" in body
    assert "--require-empty" in body


def test_make_seed_fixtures_does_not_pass_require_empty() -> None:
    body = _recipe("seed-fixtures")
    assert "seed_odoo.py" in body
    assert "--require-empty" not in body


# --------------------------------------------------------------------------- N4: same database


def test_guard_main_fingerprints_the_odoo_db_env_var(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ODOO_DB", "other_db")
    run = Recorder("1|2|x\n")
    assert snapshot_guard.main(["mark", "--marker", str(tmp_path / "m")], run=run) == 0
    assert run.calls
    for argv in run.calls:
        assert argv[argv.index("-d") + 1] == "other_db"


def test_guard_main_defaults_to_the_odoo_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ODOO_DB", raising=False)
    run = Recorder("1|2|x\n")
    assert snapshot_guard.main(["mark", "--marker", str(tmp_path / "m")], run=run) == 0
    assert all(argv[argv.index("-d") + 1] == "odoo" for argv in run.calls)
