# ruff: noqa: S603, S607, PT018
"""M7.0: a second git worktree uses the main worktree's .env through a link (make link-env) and can
neither change it nor start the stack (scripts/link_env.sh, scripts/dev_env.sh)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture
def worktrees(tmp_path: Path) -> tuple[Path, Path]:
    main, second = tmp_path / "main", tmp_path / "second"
    (main / "scripts").mkdir(parents=True)
    for name in ("link_env.sh", "dev_env.sh"):
        shutil.copy2(REPO / "scripts" / name, main / "scripts" / name)
    shutil.copy2(REPO / ".env.example", main / ".env.example")
    (main / ".gitignore").write_text(".env\n.secrets/\n", encoding="utf-8")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t.example"]
    for args in (
        ["init", "-q"], ["add", "."], ["commit", "-q", "-m", "x", "--no-verify"],
        ["worktree", "add", "-q", str(second)],
    ):  # fmt: skip
        subprocess.run([*git, *args], cwd=main, check=True, capture_output=True)
    (main / ".env").write_text("APP_DB_PASSWORD=keep-me-as-i-am\n", encoding="utf-8")
    return main, second


def script(where: Path, name: str) -> subprocess.CompletedProcess[str]:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(where)}
    return subprocess.run(
        ["bash", f"scripts/{name}"], cwd=where, env=env, capture_output=True, text=True,
        timeout=60, check=False,
    )  # fmt: skip


def test_a_second_worktree_links_the_settings_and_cannot_change_them(
    worktrees: tuple[Path, Path],
) -> None:
    main, second = worktrees
    refused = script(second, "dev_env.sh")
    assert refused.returncode == 1 and "make link-env" in refused.stderr
    assert not (second / ".env").exists(), "no second set of passwords"
    linked = script(second, "link_env.sh")
    assert linked.returncode == 0, linked.stderr
    assert (second / ".env").is_symlink()
    assert (second / ".env").resolve() == (main / ".env").resolve()
    assert script(second, "link_env.sh").returncode == 0, "idempotent"
    refused = script(second, "dev_env.sh")
    assert refused.returncode == 1 and "main worktree" in refused.stderr
    assert (main / ".env").read_text(encoding="utf-8") == "APP_DB_PASSWORD=keep-me-as-i-am\n"
    assert not (second / ".secrets").exists()
    for done in (linked, refused):
        assert "keep-me-as-i-am" not in done.stdout + done.stderr


def test_link_env_never_replaces_a_file_and_refuses_in_the_main_worktree(
    worktrees: tuple[Path, Path],
) -> None:
    main, second = worktrees
    assert script(main, "link_env.sh").returncode == 1
    assert not (main / ".env").is_symlink()
    (second / ".env").write_text("X=1\n", encoding="utf-8")
    assert script(second, "link_env.sh").returncode == 1
    assert (second / ".env").read_text(encoding="utf-8") == "X=1\n"


def test_everything_that_starts_the_stack_goes_through_make_env() -> None:
    """`make env` refuses in a linked worktree, so its dependents do: up*, demo."""
    from fakes.m64_env import makefile_recipes

    for target, (needs, lines) in makefile_recipes().items():
        starts = any("$(COMPOSE)" in x and (" up " in x or "pg-bootstrap" in x) for x in lines)
        if starts:
            assert "env" in needs, target
