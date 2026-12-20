"""M5.4d: the worker refuses to start when a signing key path is visible to it (m5b-plan §9,
T-SEC-2).

Owner decisions binding these tests (quoted):
- mandate 2026-12-19: "Signing key readable by the API only; worker/agent can neither mint nor
  approve";
- plan §9: "`worker.main.on_startup` raises when `APPROVAL_SIGNING_KEY_FILE` is set".

Interface fixed here: `worker.main.on_startup(ctx)` raises `RuntimeError` whose message names
`APPROVAL_SIGNING_KEY_FILE` as soon as `settings.approval_signing_key_file` is set (any value,
whether the file exists or not), BEFORE it opens a database connection, a pool or an MCP caller:
`ctx` stays empty. Without the variable the start-up is unchanged (the M5a/M5.4c tests).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from common.config import get_settings

pytestmark = pytest.mark.asyncio


@pytest.fixture
def worker_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.chdir(tmp_path)  # no .env
    for name in list(os.environ):
        if name.startswith(("APPROVAL_", "CHECKPOINT_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("VALKEY_URL", "redis://:secret@example.test:6390/2")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@h/db")
    # a start-up that got past the refusal would open a pool to this unreachable address
    monkeypatch.setenv("CHECKPOINT_DATABASE_URL", "postgresql://u:p@127.0.0.1:1/db")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.parametrize("where", ["existing", "missing", "relative"])
async def test_on_startup_refuses_when_a_signing_key_path_is_set(
    worker_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, where: str
) -> None:
    from worker.main import on_startup

    path = {
        "existing": tmp_path / "k.pem",
        "missing": tmp_path / "nope" / "k.pem",
        "relative": Path(".secrets/approval_signing_key.pem"),
    }[where]
    if where == "existing":
        path.write_text("placeholder", "utf-8")
    monkeypatch.setenv("APPROVAL_SIGNING_KEY_FILE", str(path))
    get_settings.cache_clear()
    ctx: dict[str, Any] = {}
    with pytest.raises(RuntimeError, match="APPROVAL_SIGNING_KEY_FILE"):
        await on_startup(ctx)
    assert ctx == {}, "nothing was opened before the refusal"


async def test_the_refusal_message_holds_no_path_content(
    worker_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from worker.main import on_startup

    path = tmp_path / "k.pem"
    path.write_text("-----BEGIN PRIVATE KEY-----\nSECRETBODY\n-----END PRIVATE KEY-----\n", "utf-8")
    monkeypatch.setenv("APPROVAL_SIGNING_KEY_FILE", str(path))
    get_settings.cache_clear()
    with pytest.raises(RuntimeError) as err:
        await on_startup({})
    assert "SECRETBODY" not in str(err.value) + repr(err.value)


async def test_the_compose_worker_environment_never_sets_the_variable() -> None:
    from fakes.compose_env import env_of

    assert "APPROVAL_SIGNING_KEY_FILE" not in env_of("worker")
