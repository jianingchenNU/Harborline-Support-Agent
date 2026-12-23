# ruff: noqa: S603, PT018
"""M7.0: the log of `make check` names the commit and the tree, ends in PASS or FAIL, and holds no
secret, also when a failing test prints one."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from scripts import check

PASSWORD = "made-up-password"


@pytest.fixture
def scratch_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A git repository whose Makefile has one passing and one failing target; the failing one
    prints what a failing test could print."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "Makefile").write_text(
        "good:\n\t@echo fine\nbad:\n"
        f"\t@echo 'E  could not connect to postgresql://app:{PASSWORD}@127.0.0.1:1/x'\n"
        f"\t@echo 'E  assert password == {PASSWORD}'\n\t@exit 3\n",
        encoding="utf-8",
    )
    (repo / ".gitignore").write_text("logs/\n", encoding="utf-8")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t.example"]
    for args in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "x", "--no-verify"]):
        subprocess.run([*git, *args], cwd=repo, check=True, capture_output=True)
    monkeypatch.setattr(check, "REPO", repo)
    monkeypatch.setattr(check, "LOG_DIR", repo / "logs")
    monkeypatch.setattr(check, "secret_values", lambda: frozenset({PASSWORD}))
    return repo


def test_the_log_of_a_passing_run(scratch_repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main(("good",)) == 0
    lines = (scratch_repo / "logs" / "latest.log").read_text(encoding="utf-8").splitlines()
    commit, tree, status = check.state()
    assert status == "", "the log folder is ignored"
    assert lines[:3] == [f"commit {commit}", f"tree   {tree}", "dirty  no"]
    assert any(line.startswith("good") and "exit 0" in line for line in lines)
    assert lines[-1].startswith(f"PASS exit=0 commit={commit} tree={tree} dirty=no")
    assert capsys.readouterr().out.splitlines() == lines


def test_the_log_of_a_failing_run_says_fail_and_holds_no_secret(
    scratch_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (scratch_repo / "new.txt").write_text("x", encoding="utf-8")
    assert check.main(("bad", "good")) == 1
    text = (scratch_repo / "logs" / "latest.log").read_text(encoding="utf-8")
    lines = text.splitlines()
    assert "could not connect to <connection string>" in text
    assert "assert password == <secret>" in text
    assert PASSWORD not in text + capsys.readouterr().out
    assert any(line.startswith("bad") and "exit 2" in line for line in lines)  # make's own code
    assert any(line.startswith("good") and "exit 0" in line for line in lines), "later stages run"
    assert lines[2] == "dirty  yes" and "new.txt" in lines[3]
    assert lines[-1].startswith("FAIL exit=1")
