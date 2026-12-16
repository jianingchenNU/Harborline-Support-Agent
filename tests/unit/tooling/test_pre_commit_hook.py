"""M2.0a: git pre-commit hook (ruff check + ruff format --check on staged Python files)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
HOOK_SRC = REPO_ROOT / "scripts" / "git-hooks" / "pre-commit"

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")


def _git(repo: Path, *args: str) -> None:
    git = shutil.which("git") or "git"
    subprocess.run([git, *args], cwd=repo, check=True, capture_output=True, text=True)  # noqa: S603


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    return tmp_path


def _stage(repo: Path, name: str, content: str) -> None:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    _git(repo, "add", name)


def _run_hook(repo: Path) -> subprocess.CompletedProcess[str]:
    assert HOOK_SRC.is_file(), f"hook script missing: {HOOK_SRC}"
    assert os.access(HOOK_SRC, os.X_OK), "hook script is not executable"
    dest = repo / ".git" / "hooks" / "pre-commit"
    shutil.copy2(HOOK_SRC, dest)
    env = {**os.environ, "UV_PROJECT": str(REPO_ROOT)}
    return subprocess.run(  # noqa: S603
        [str(dest)], cwd=repo, env=env, capture_output=True, text=True, timeout=120
    )


@needs_git
def test_hook_rejects_badly_formatted_python(repo: Path) -> None:
    _stage(repo, "bad.py", "import os\nx=1\n")
    result = _run_hook(repo)
    assert result.returncode != 0, result.stdout + result.stderr


@needs_git
def test_hook_accepts_clean_python(repo: Path) -> None:
    _stage(repo, "good.py", "x = 1\n")
    result = _run_hook(repo)
    assert result.returncode == 0, result.stdout + result.stderr


@needs_git
def test_hook_ignores_non_python_files(repo: Path) -> None:
    _stage(repo, "notes.txt", "x=1   \n")
    result = _run_hook(repo)
    assert result.returncode == 0, result.stdout + result.stderr


def test_makefile_has_hooks_target() -> None:
    makefile = (REPO_ROOT / "Makefile").read_text()
    lines = makefile.splitlines()
    idx = next((i for i, line in enumerate(lines) if line.startswith("hooks:")), None)
    assert idx is not None, "Makefile has no `hooks:` target"
    recipe: list[str] = []
    for line in lines[idx + 1 :]:
        if not line.startswith("\t"):
            break
        recipe.append(line)
    assert any("core.hooksPath scripts/git-hooks" in line for line in recipe)


def test_readme_mentions_make_hooks() -> None:
    assert "make hooks" in (REPO_ROOT / "README.md").read_text()
