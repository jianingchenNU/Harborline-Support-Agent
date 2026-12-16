# ruff: noqa: PT018, S603, S607
"""scripts/dev_env.sh, the one-time MCP_DATABASE_URL rewrite (M2 gate G12, round 2 R10).

Before the role split MCP_DATABASE_URL named the schema owner `mcp`. When MCP_MIGRATE_DATABASE_URL
is missing and MCP_DATABASE_URL still names role `mcp`, the script drops that line so both URLs
are derived (owner -> MCP_MIGRATE_DATABASE_URL, runtime -> `mcp_app`). The rewrite must leave no
temporary file behind, must work when that line is the only one in the file, and must never print
a secret. `ENV_FILE` points the script at a scratch file; PATH has no `uv`, so the script skips
the approval-key step (it would write the repo's .secrets)."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "dev_env.sh"
OLD_PASSWORD = "oldownerpw-7f3a"
OLD_LINE = f"MCP_DATABASE_URL=postgresql+asyncpg://mcp:{OLD_PASSWORD}@127.0.0.1:15432/harborline"


def run(tmp_path: Path, content: str) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    env_file = tmp_path / "scratch.env"
    env_file.write_text(content, encoding="utf-8")
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    env = {
        "PATH": "/usr/bin:/bin",  # openssl, mktemp, grep; no uv
        "HOME": str(tmp_path),
        "TMPDIR": str(tmpdir),
        "ENV_FILE": str(env_file),
    }
    assert shutil.which("uv", path=env["PATH"]) is None
    res = subprocess.run(
        ["bash", str(SCRIPT)], cwd=REPO, env=env, capture_output=True, text=True, timeout=60,
        check=False,
    )  # fmt: skip
    return res, env_file, tmpdir


def parse(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([A-Z0-9_]+)=(.*)$", line)
        if m:
            out[m[1]] = m[2]
    return out


def test_the_rewrite_leaves_no_temporary_file(tmp_path: Path) -> None:
    res, env_file, tmpdir = run(tmp_path, f"PG_PORT=15432\nMCP_DB_PASSWORD=ownerpw\n{OLD_LINE}\n")
    assert res.returncode == 0, res.stderr
    assert list(tmpdir.iterdir()) == []  # neither mktemp's file nor "<tmp>.new"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["scratch.env", "tmp"]
    values = parse(env_file)
    assert values["MCP_DATABASE_URL"].startswith("postgresql+asyncpg://mcp_app:")
    assert values["MCP_MIGRATE_DATABASE_URL"].startswith("postgresql+asyncpg://mcp:")


def test_the_rewrite_works_when_that_line_is_the_only_line(tmp_path: Path) -> None:
    """`grep -v` prints nothing (exit 1) when the line is the only one: the rewrite must not
    be skipped, nor leave the old line or a temp file behind."""
    res, env_file, tmpdir = run(tmp_path, OLD_LINE + "\n")
    assert res.returncode == 0, res.stderr
    assert list(tmpdir.iterdir()) == []
    values = parse(env_file)
    assert values["MCP_DATABASE_URL"].startswith("postgresql+asyncpg://mcp_app:")
    assert values["MCP_MIGRATE_DATABASE_URL"].startswith("postgresql+asyncpg://mcp:")
    assert "://mcp:" not in values["MCP_DATABASE_URL"]
    assert env_file.read_text(encoding="utf-8").count("MCP_DATABASE_URL=") == 1


def test_the_rewrite_never_prints_a_secret(tmp_path: Path) -> None:
    res, env_file, _ = run(tmp_path, f"MCP_DB_PASSWORD=ownerpw-12345\n{OLD_LINE}\n")
    assert res.returncode == 0, res.stderr
    shown = res.stdout + res.stderr
    assert OLD_PASSWORD not in shown and "ownerpw-12345" not in shown
    for value in parse(env_file).values():
        if len(value) >= 32:  # generated secrets, derived URLs
            assert value not in shown
    assert "mcp_app" in shown  # it does say what it did


def test_a_second_run_changes_nothing(tmp_path: Path) -> None:
    res, env_file, tmpdir = run(tmp_path, OLD_LINE + "\n")
    assert res.returncode == 0, res.stderr
    first = env_file.read_text(encoding="utf-8")
    again = subprocess.run(
        ["bash", str(SCRIPT)], cwd=REPO, capture_output=True, text=True, timeout=60, check=False,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "TMPDIR": str(tmpdir),
             "ENV_FILE": str(env_file)},
    )  # fmt: skip
    assert again.returncode == 0, again.stderr
    assert env_file.read_text(encoding="utf-8") == first
    assert list(tmpdir.iterdir()) == []


def test_a_runtime_url_is_left_alone(tmp_path: Path) -> None:
    line = "MCP_DATABASE_URL=postgresql+asyncpg://mcp_app:pw@127.0.0.1:15432/harborline"
    res, env_file, tmpdir = run(tmp_path, line + "\n")
    assert res.returncode == 0, res.stderr
    assert parse(env_file)["MCP_DATABASE_URL"].endswith("mcp_app:pw@127.0.0.1:15432/harborline")
    assert list(tmpdir.iterdir()) == []
