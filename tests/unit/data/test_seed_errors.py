"""Seed tooling failures end as ONE `seed: error: ...` line and exit 1, never a traceback."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import seed_odoo as seed_odoo_module
import snapshot_guard  # pyright: ignore[reportMissingImports]
from seed_odoo import SeedRunner
from test_sanity import _note, good_build, write  # pyright: ignore[reportPrivateUsage]

PSQL_STDERR = "psql: error: connection to server failed\nmore\n"


class Done:
    returncode = 0
    stderr = ""

    def __init__(self, stdout: str) -> None:
        self.stdout = stdout


class FakeRun:
    """psql answers `count` (or fails); the odoo shell fails when asked to."""

    def __init__(
        self, *, count: str = "0\n", psql_fails: bool = False, shell_fails: bool = False
    ) -> None:
        self.count = count
        self.psql_fails = psql_fails
        self.shell_fails = shell_fails

    def __call__(self, argv: list[str], **kwargs: Any) -> Any:
        if "psql" in argv:
            if self.psql_fails:
                raise subprocess.CalledProcessError(
                    2, argv, output="SECRET-ROW-DATA", stderr=PSQL_STDERR
                )
            return Done(self.count)
        if "shell" in argv:
            if self.shell_fails:
                raise subprocess.CalledProcessError(
                    3, argv, output="SECRET-ROW-DATA", stderr="boom line\n"
                )
            return Done('HL_SEED_RESULT={"orders": 1}\nHL_SEED_TOTALS={"orders": 1}\n')
        return Done("")


def _patch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, run: FakeRun) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        seed_odoo_module,
        "SeedRunner",
        lambda compose, db="odoo": SeedRunner(compose, run=run, db=db),
    )


def _final_line(err: str) -> str:
    lines = err.strip().splitlines()
    assert lines, "nothing on stderr"
    return lines[-1]


def test_require_empty_refusal_is_one_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, tmp_path, FakeRun(count="7\n"))
    code = seed_odoo_module.main(["--require-empty", "--build", str(good_build(tmp_path))])
    err = capsys.readouterr().err
    assert code == 1
    assert _final_line(err).startswith("seed: error:")
    assert "7 seeded rows" in _final_line(err)
    assert "Traceback" not in err


def test_psql_failure_is_one_line_with_first_stderr_line_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, tmp_path, FakeRun(psql_fails=True))
    code = seed_odoo_module.main(["--require-empty", "--build", str(good_build(tmp_path))])
    err = capsys.readouterr().err
    final = _final_line(err)
    assert code == 1
    assert final.startswith("seed: error:")
    assert "psql" in final
    assert "connection to server failed" in final
    assert "more" not in err
    assert "SECRET-ROW-DATA" not in err
    assert "Traceback" not in err
    assert len([ln for ln in err.splitlines() if ln.startswith("seed: error:")]) == 1


def test_odoo_shell_failure_ends_with_one_error_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, tmp_path, FakeRun(shell_fails=True))
    code = seed_odoo_module.main(["--build", str(good_build(tmp_path))])
    err = capsys.readouterr().err
    assert code == 1
    assert _final_line(err) == "seed: error: odoo shell exited with 3"
    assert "Traceback" not in err
    assert "SECRET-ROW-DATA" not in err


def test_sanity_gate_failure_is_one_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, tmp_path, FakeRun())
    bad = write(tmp_path / "bad", credit_notes=[_note(1, 100, order="SO-MISSING")])
    code = seed_odoo_module.main(["--build", str(bad)])
    err = capsys.readouterr().err
    assert code == 1
    assert _final_line(err).startswith("seed: error:")
    assert "Traceback" not in err


def test_success_path_still_returns_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, tmp_path, FakeRun())
    code = seed_odoo_module.main(["--require-empty", "--build", str(good_build(tmp_path))])
    err = capsys.readouterr().err
    assert code == 0
    assert "seed: error" not in err


@pytest.mark.parametrize(
    "exc",
    [
        FileNotFoundError(2, "No such file or directory", "docker"),
        subprocess.CalledProcessError(1, ["docker"], output="", stderr="daemon down\n"),
    ],
)
def test_snapshot_guard_unexpected_run_errors_are_one_line(
    exc: Exception, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(argv: list[str], **kwargs: Any) -> Any:
        raise exc

    code = snapshot_guard.main(["check", "--marker", str(tmp_path / "m")], run=run)
    err = capsys.readouterr().err
    assert code == 1
    assert len(err.strip().splitlines()) == 1
    assert err.startswith("snapshot guard: ")
    assert "Traceback" not in err
