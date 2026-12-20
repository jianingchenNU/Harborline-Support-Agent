# ruff: noqa: PT018, E501
"""M5.4d: the api refuses to START when its approval signing key is unset, unreadable or not an
Ed25519 PEM key (m5b-plan §3.5, §9; T-SEC-1).

Owner decisions binding these tests (quoted):
- mandate 2026-12-19: "Signing key readable by the API only";
- hard limit: "No start-up guard ... weakened" (the webhook-secret guard stays as it is);
- ruling 5: "never logged" (neither the key nor its path contents reach the error or the log).

Interface fixed here (the exact one the implementation must provide):
- `api.app.create_app(settings=None, *, ..., require_signing_key: bool = False)`. With
  `require_signing_key=True` a missing, unreadable, non-PEM or non-Ed25519 key raises
  `api.app.StartupError` (a RuntimeError) whose message names `APPROVAL_SIGNING_KEY_FILE` and holds
  no key material. The default stays False: the unit and integration tests that build an app
  with an explicit test key or none (and the M5.4b "no key -> mint_failed 500" path) are
  unaffected, so M5.4a-c tests keep their meaning.
- The process entry point `api.asgi` (module level, `uvicorn api.asgi:app`) passes
  `require_signing_key=True`: importing it with production-like settings and no usable key
  raises `StartupError`; with a valid key it yields a FastAPI app.
- Plan §3.5 says "the API refuses to start when it is unset": an unset
  APPROVAL_SIGNING_KEY_FILE is a refusal at the process level too (dev included; `make env`
  creates the file and compose sets the variable).
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from common.config import get_settings
from fakes.intake_env import make_settings

SECRET = "webhook-secret-0123456789abcdef-0123"  # >= 32 bytes


def pem_of(key: Any) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def write_key(directory: Path, key: Any | None = None, name: str = "k.pem") -> Path:
    path = directory / name
    path.write_bytes(pem_of(key or Ed25519PrivateKey.generate()))
    path.chmod(0o600)
    return path


def app_module() -> Any:
    return importlib.import_module("api.app")


def create(path: Path | None, **kw: Any) -> Any:
    extra: dict[str, Any] = {} if path is None else {"approval_signing_key_file": path}
    return app_module().create_app(
        make_settings(**extra), checks={}, require_signing_key=True, **kw
    )


# --- create_app(require_signing_key=True) ----------------------------------------------------------
def test_a_valid_ed25519_key_starts(tmp_path: Path) -> None:
    assert create(write_key(tmp_path)) is not None


def test_an_unset_key_file_refuses_to_start() -> None:
    with pytest.raises(app_module().StartupError, match="APPROVAL_SIGNING_KEY_FILE"):
        create(None)


@pytest.mark.parametrize("case", ["missing", "directory", "empty", "garbage", "truncated"])
def test_an_unreadable_or_invalid_key_file_refuses_to_start(tmp_path: Path, case: str) -> None:
    path = tmp_path / "k.pem"
    if case == "directory":
        path.mkdir()
    elif case == "empty":
        path.write_bytes(b"")
    elif case == "garbage":
        path.write_bytes(b"-----BEGIN PRIVATE KEY-----\nnot a key\n-----END PRIVATE KEY-----\n")
    elif case == "truncated":
        path.write_bytes(pem_of(Ed25519PrivateKey.generate())[:60])
    with pytest.raises(app_module().StartupError, match="APPROVAL_SIGNING_KEY_FILE"):
        create(path)


@pytest.mark.parametrize("kind", ["rsa", "p256"])
def test_a_key_of_another_algorithm_refuses_to_start(tmp_path: Path, kind: str) -> None:
    key = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        if kind == "rsa"
        else ec.generate_private_key(ec.SECP256R1())
    )
    with pytest.raises(app_module().StartupError, match="APPROVAL_SIGNING_KEY_FILE"):
        create(write_key(tmp_path, key))


def test_an_unreadable_mode_refuses_to_start(tmp_path: Path) -> None:
    """The container user cannot read a key it does not own (host uid/gid pattern): refuse."""
    assert os.geteuid() != 0, "the tests run as the host user, never root"
    path = write_key(tmp_path)
    path.chmod(0o000)
    try:
        with pytest.raises(app_module().StartupError, match="APPROVAL_SIGNING_KEY_FILE"):
            create(path)
    finally:
        path.chmod(0o600)


def test_the_error_and_the_logs_hold_no_key_material(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    key = Ed25519PrivateKey.generate()
    path = write_key(tmp_path, key)
    body = path.read_text("utf-8").split("\n")[1]  # a base64 line of the key
    path.write_bytes(path.read_bytes()[:-20])  # corrupt the end
    caplog.set_level(logging.DEBUG)
    with pytest.raises(app_module().StartupError) as err:
        create(path)
    shown = str(err.value) + repr(err.value) + caplog.text
    assert body not in shown and "BEGIN PRIVATE KEY" not in shown
    assert err.value.__cause__ is None or body not in repr(err.value.__cause__)


def test_without_the_flag_the_existing_behaviour_is_unchanged(tmp_path: Path) -> None:
    """Unit tests build apps with no key or an explicit one; the default must not refuse."""
    mod = app_module()
    assert mod.create_app(make_settings(), checks={}) is not None
    assert (
        mod.create_app(make_settings(approval_signing_key_file=tmp_path / "missing.pem"), checks={})
        is not None
    )


def test_the_webhook_secret_guard_still_comes_first_and_is_unweakened() -> None:
    with pytest.raises(app_module().StartupError, match="EMAIL_WEBHOOK_SECRET"):
        app_module().create_app(make_settings(None), checks={}, require_signing_key=True)


# --- the process entry point ------------------------------------------------------------------------
@pytest.fixture
def process_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """No .env, production-like variables, `api.asgi` re-imported fresh per test."""
    monkeypatch.chdir(tmp_path)
    for name in list(os.environ):
        if name.startswith(("APPROVAL_", "EMAIL_", "DATABASE_", "VALKEY_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@h/db")
    monkeypatch.setenv("VALKEY_URL", "redis://h:6379/1")
    monkeypatch.setenv("EMAIL_WEBHOOK_SECRET", SECRET)
    get_settings.cache_clear()
    sys.modules.pop("api.asgi", None)
    yield tmp_path
    sys.modules.pop("api.asgi", None)
    get_settings.cache_clear()


def import_asgi() -> Any:
    return importlib.import_module("api.asgi")


def test_the_process_refuses_to_start_without_a_key_file_setting(process_env: Path) -> None:
    with pytest.raises(app_module().StartupError, match="APPROVAL_SIGNING_KEY_FILE"):
        import_asgi()


def test_the_process_refuses_to_start_with_a_missing_or_invalid_file(
    process_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APPROVAL_SIGNING_KEY_FILE", str(process_env / "nope.pem"))
    get_settings.cache_clear()
    with pytest.raises(app_module().StartupError, match="APPROVAL_SIGNING_KEY_FILE"):
        import_asgi()
    sys.modules.pop("api.asgi", None)
    bad = process_env / "bad.pem"
    bad.write_text("nonsense", "utf-8")
    monkeypatch.setenv("APPROVAL_SIGNING_KEY_FILE", str(bad))
    get_settings.cache_clear()
    with pytest.raises(app_module().StartupError, match="APPROVAL_SIGNING_KEY_FILE"):
        import_asgi()


def test_the_process_starts_with_a_valid_key(
    process_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import FastAPI

    monkeypatch.setenv("APPROVAL_SIGNING_KEY_FILE", str(write_key(process_env)))
    get_settings.cache_clear()
    assert isinstance(import_asgi().app, FastAPI)


def test_the_compose_api_environment_with_its_mounted_key_starts_the_process(
    process_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the container sees: the compose `api` environment, the key file in place of the mount."""
    from fakes.compose_env import env_of

    env = env_of("api")
    assert env.get("APPROVAL_SIGNING_KEY_FILE"), "compose api sets APPROVAL_SIGNING_KEY_FILE"
    key_path = write_key(process_env)
    env["APPROVAL_SIGNING_KEY_FILE"] = str(key_path)  # the host stand-in of the mounted file
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    from fastapi import FastAPI

    assert isinstance(import_asgi().app, FastAPI)
