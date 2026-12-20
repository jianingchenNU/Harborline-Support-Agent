# ruff: noqa: E501, S603, S607, PT018
"""M5.4a T-PAT-1: `scripts/users.py` (plan §2.2), run as an operator would, on the dev Postgres.

Ruling 5 (2026-12-18): "tokens prefixed `hlpat_`, never logged, user id on every decision event."
Interface fixed for the implementer (plan §2.2): `uv run --frozen python scripts/users.py <cmd>`
with commands `create --email --name --roles r1,r2`, `issue-token --email --label [--days N]`
(prints the token once with `print`), `list-tokens --email`, `revoke-token --id`,
`deactivate --email`; it connects as the owner with `DATABASE_URL` from the environment/.env.
Every command exits 0 on success and non-zero with a message on stderr otherwise.
"""

from __future__ import annotations

import os
import re
import subprocess
import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import text

from fakes import deployed
from fakes import m54a_pg as pg

pytestmark = pytest.mark.integration
TOKEN = re.compile(r"hlpat_[A-Za-z0-9_-]{43}")


def users(*args: str) -> subprocess.CompletedProcess[str]:
    assert (pg.REPO / "scripts" / "users.py").is_file(), "scripts/users.py is missing"
    secret = pg.settings().database_url
    env = {**os.environ, "DATABASE_URL": deployed.checked_url(secret, "owner", "DATABASE_URL")}
    return subprocess.run(
        ["uv", "run", "--frozen", "python", str(pg.REPO / "scripts" / "users.py"), *args],
        cwd=pg.REPO, env=env, capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip


def email() -> str:
    return f"cli-{uuid.uuid4().hex[:10]}@m54a.test"


async def rows(sql: str, **params: Any) -> list[Any]:
    async with pg.rolled_back("owner") as c:
        return list((await c.execute(text(sql), params)).all())


def issue(addr: str, *extra: str) -> tuple[subprocess.CompletedProcess[str], str]:
    res = users("issue-token", "--email", addr, "--label", "m54a", *extra)
    found = TOKEN.findall(res.stdout)
    return res, (found[0] if found else "")


def test_the_script_exists() -> None:
    assert (pg.REPO / "scripts" / "users.py").is_file(), "scripts/users.py is missing"


async def test_create_issue_prints_the_token_once_and_stores_only_its_digest() -> None:
    addr = email()
    made = users("create", "--email", addr, "--name", "Cli Test", "--roles", "supervisor,finance")
    assert made.returncode == 0, made.stderr
    res, token = issue(addr)
    assert res.returncode == 0, res.stderr
    assert re.fullmatch(r"hlpat_[A-Za-z0-9_-]{43}", token), res.stdout
    assert res.stdout.count(token) == 1, "the token is printed exactly once"
    assert token not in res.stderr
    [row] = await rows(
        "SELECT p.token_sha256, p.created_at, p.expires_at, p.revoked_at, u.roles, u.active"
        " FROM app.personal_access_tokens p JOIN app.users u ON u.id = p.user_id WHERE u.email = :e",
        e=addr,
    )
    assert row.token_sha256 == pg.digest(token)
    assert timedelta(days=29) < row.expires_at - row.created_at <= timedelta(days=30)
    assert row.revoked_at is None and row.active is True
    assert sorted(row.roles) == ["finance", "supervisor"]
    audit = await rows(
        "SELECT a.action FROM app.pat_audit a JOIN app.users u ON u.id = a.user_id WHERE u.email = :e",
        e=addr,
    )
    assert [r.action for r in audit] == ["issued"]
    dump = await rows(
        "SELECT row_to_json(a)::text AS j FROM app.pat_audit a JOIN app.users u ON u.id = a.user_id WHERE u.email = :e",
        e=addr,
    )
    assert all(token not in r.j and pg.digest(token) not in r.j for r in dump)


async def test_days_above_30_is_refused_and_creates_nothing() -> None:
    addr = email()
    assert (
        users("create", "--email", addr, "--name", "Cli", "--roles", "specialist").returncode == 0
    )
    res, token = issue(addr, "--days", "31")
    assert res.returncode != 0 and not token
    assert not TOKEN.search(res.stderr)
    assert (
        await rows(
            "SELECT 1 FROM app.personal_access_tokens p JOIN app.users u ON u.id = p.user_id WHERE u.email = :e",
            e=addr,
        )
        == []
    )
    ok, token = issue(addr, "--days", "7")
    assert ok.returncode == 0 and token
    [row] = await rows(
        "SELECT p.expires_at - p.created_at AS d FROM app.personal_access_tokens p JOIN app.users u ON u.id = p.user_id WHERE u.email = :e",
        e=addr,
    )
    assert row.d == timedelta(days=7)


def test_unknown_user_and_invalid_role_are_refused() -> None:
    res, token = issue(email())
    assert res.returncode != 0 and not token
    bad = users("create", "--email", email(), "--name", "x", "--roles", "emperor")
    assert bad.returncode != 0
    assert (
        users(
            "create", "--email", "NotLower@M54a.test", "--name", "x", "--roles", "admin"
        ).returncode
        != 0
    )


async def test_list_revoke_and_deactivate() -> None:
    addr = email()
    assert (
        users("create", "--email", addr, "--name", "Cli", "--roles", "supervisor").returncode == 0
    )
    _, token = issue(addr)
    listed = users("list-tokens", "--email", addr)
    assert listed.returncode == 0
    assert token not in listed.stdout + listed.stderr
    assert pg.digest(token) not in listed.stdout + listed.stderr
    assert "m54a" in listed.stdout
    [row] = await rows(
        "SELECT p.id FROM app.personal_access_tokens p JOIN app.users u ON u.id = p.user_id WHERE u.email = :e",
        e=addr,
    )
    revoked = users("revoke-token", "--id", str(row.id))
    assert revoked.returncode == 0, revoked.stderr
    [after] = await rows(
        "SELECT revoked_at FROM app.personal_access_tokens WHERE id = :i", i=row.id
    )
    assert after.revoked_at is not None
    actions = await rows(
        "SELECT action FROM app.pat_audit WHERE pat_id = :i ORDER BY at, action", i=row.id
    )
    assert sorted(a.action for a in actions) == ["issued", "revoked"]
    assert users("deactivate", "--email", addr).returncode == 0
    [u] = await rows("SELECT active FROM app.users WHERE email = :e", e=addr)
    assert u.active is False


def test_the_token_is_never_in_any_other_output() -> None:
    addr = email()
    made = users("create", "--email", addr, "--name", "Cli", "--roles", "finance")
    res, token = issue(addr)
    for out in (made.stdout, made.stderr, res.stderr):
        assert token not in out
    lines = [line for line in res.stdout.splitlines() if token in line]
    assert len(lines) == 1, "only the one-time print contains the token (the audit line must not)"
