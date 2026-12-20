# ruff: noqa: PT018
"""M5.2a follow-up (containers): commerce-mcp can use the Odoo adapter.

Owner ruling 2026-12-19: "Odoo adapter in the container: the API key file stays mode 0600 and
stays the only copy (no group-readable copy, no chmod); it is mounted read-only as that single
file into commerce-mcp only, never into api or worker, and never the whole .secrets directory.
Preferred way: in the dev compose file commerce-mcp runs as the host user's uid and gid
(non-secret values written by make env), still non-root. Also: an in-network Odoo address for
the container (a separate setting defaulting to http://odoo:8069; the host-side ODOO_URL in .env
is not reused), ODOO_DB, and when ERP_ADAPTER=odoo the service waits for Odoo to be healthy. Add
a tasks.md note under M9: production secrets handling replaces the dev uid approach."

Coordinator-verified facts folded in: `depends_on: odoo: {condition: service_healthy,
required: false}` makes `make up` (profile erp) wait for Odoo and `make up-lite` start without
it; a bind mount with a missing host source makes Docker create a root-owned directory, so the
key mount uses the long syntax with `bind: {create_host_path: false}` and `make env` creates the
host file empty with mode 0600 when it is missing (never reading or overwriting an existing one).

Interface fixed here:
- compose commerce-mcp: `user: "${HOST_UID:?run make env}:${HOST_GID:?run make env}"`,
  `HOME: /tmp`, `MCP_ODOO_URL: ${MCP_ODOO_URL:-http://odoo:8069}`, `ODOO_DB: ${ODOO_DB:-odoo}`,
  `ODOO_API_KEY_FILE: <container path>` with ONE long-syntax volume
  {type: bind, source: ../.secrets/odoo_api_key, target: <that path>, read_only: true,
  bind: {create_host_path: false}}. `.expires` is not read by commerce-mcp, so it is not mounted.
  The host `ODOO_URL` is not passed.
- `commerce_mcp.settings.McpSettings.mcp_odoo_url: str | None` (env MCP_ODOO_URL); build_app
  uses it (not `odoo_url`) for the JSON-2 client.
- scripts/dev_env.sh: writes HOST_UID and HOST_GID from `id -u` / `id -g` (`.env.example` lists
  them as `__DERIVED__`), exits non-zero without writing when either is 0; `SECRETS_DIR`
  (default `.secrets`) is where it ensures an empty 0600 `odoo_api_key` exists.
"""

from __future__ import annotations

import base64
import json
import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import SecretStr

from fakes.compose_env import COMPOSE_TEXT, REPO, SERVICES, env_of, mounts_of

KEY_SOURCE = "../.secrets/odoo_api_key"
SCRIPT = REPO / "scripts" / "dev_env.sh"
SECRET_VALUE = "odoo-key-DO-NOT-LEAK-93f1"


# ------------------------------------------------------------------ E: compose, static


def test_commerce_mcp_and_api_run_as_the_host_user_and_group_the_worker_does_not() -> None:
    """M5.4d (m5b-plan §9, Q-10): the api now also runs as the host uid/gid, to read the 0600
    approval signing key; the worker keeps the image's user and has no HOST_UID."""
    svc = SERVICES["commerce-mcp"]
    assert svc["user"] == "${HOST_UID:?run make env}:${HOST_GID:?run make env}"
    env = env_of("commerce-mcp")
    assert env["HOME"].startswith("/") and env["HOME"] != "/"
    assert SERVICES["api"]["user"] == "${HOST_UID:?run make env}:${HOST_GID:?run make env}"
    assert "user" not in SERVICES["worker"]  # keeps the image's user 10001
    assert "HOST_UID" not in json.dumps(SERVICES["worker"])


def test_the_key_is_mounted_into_commerce_mcp_alone_as_one_read_only_file() -> None:
    env = env_of("commerce-mcp")
    keys = [m for m in mounts_of("commerce-mcp") if "odoo_api_key" in m["source"]]
    assert len(keys) == 1, mounts_of("commerce-mcp")
    key = keys[0]
    assert key["source"] == KEY_SOURCE
    assert key["target"] == env["ODOO_API_KEY_FILE"]
    assert key["long"] and key["read_only"] is True
    assert key["create_host_path"] is False  # never let Docker create a root-owned directory
    assert not key["target"].endswith("/")


def test_secret_mounts_are_exact_per_service() -> None:
    """M5.4d (m5b-plan §9, Q-10): commerce-mcp mounts exactly its JWKS and the Odoo key; the api
    mounts exactly the approval signing key (one read-only file); the worker mounts nothing from
    .secrets. No service mounts the whole directory."""
    sources = sorted(m["source"] for m in mounts_of("commerce-mcp"))
    assert sources == sorted(
        [KEY_SOURCE, "../.secrets/approval_verify_keys.json", "../data/build"]
    )  # in particular not the .expires file and not the signing key
    secrets = {
        name: sorted(m["source"] for m in mounts_of(name) if ".secrets" in m["source"])
        for name in SERVICES
    }
    assert secrets.pop("commerce-mcp") == sorted(
        [KEY_SOURCE, "../.secrets/approval_verify_keys.json"]
    )
    assert secrets.pop("api") == ["../.secrets/approval_signing_key.pem"]
    assert all(v == [] for v in secrets.values()), secrets  # the worker and all others
    api_key = next(m for m in mounts_of("api") if ".secrets" in m["source"])
    assert api_key["read_only"] is True
    for name in SERVICES:
        for m in mounts_of(name):
            assert not m["source"].rstrip("/").endswith(".secrets")
    for name in ("api", "worker"):
        env = env_of(name)
        assert not any(k.startswith("ODOO") or k.startswith("MCP_ODOO") for k in env), name
    assert "odoo_api_key" not in json.dumps({n: SERVICES[n] for n in ("api", "worker")})


def test_commerce_mcp_gets_the_in_network_odoo_address_and_the_database() -> None:
    raw = SERVICES["commerce-mcp"]["environment"]
    assert raw["MCP_ODOO_URL"] == "${MCP_ODOO_URL:-http://odoo:8069}"
    assert raw["ODOO_DB"] == "${ODOO_DB:-odoo}"
    assert "ODOO_URL" not in raw  # the host-side 127.0.0.1 address is not reused
    assert env_of("commerce-mcp")["MCP_ODOO_URL"] == "http://odoo:8069"


def test_commerce_mcp_waits_for_odoo_only_when_odoo_runs() -> None:
    dep = SERVICES["commerce-mcp"]["depends_on"]
    assert dep["odoo"]["condition"] == "service_healthy"
    assert dep["odoo"]["required"] is False  # make up-lite (no profile erp) still starts
    assert "erp" in SERVICES["odoo"]["profiles"]
    for name, cfg in dep.items():  # every other dependency is unconditional and not profile-gated
        if name != "odoo":
            assert "profiles" not in SERVICES[name], name
            assert cfg.get("required", True) is True


def test_compose_text_does_not_widen_the_key_file_mode_or_copy_it() -> None:
    for needle in ("chmod", "0640", "0644 ", "cp ", "group_add"):
        block = json.dumps(SERVICES["commerce-mcp"])
        assert needle not in block, needle
    assert COMPOSE_TEXT.count("odoo_api_key") >= 1


# ------------------------------------------------------------------ E: make env / dev_env.sh


def _run_env(
    tmp_path: Path, *, shim_id: str | None = None
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    env_file = tmp_path / "scratch.env"
    env_file.write_text("", encoding="utf-8")
    secrets = tmp_path / "secrets"  # never the real .secrets
    path = "/usr/bin:/bin"
    if shim_id is not None:
        shim = tmp_path / "bin"
        shim.mkdir()
        (shim / "id").write_text(f"#!/bin/sh\necho {shim_id}\n", encoding="utf-8")
        (shim / "id").chmod(0o755)
        path = f"{shim}:{path}"
    env = {
        "PATH": path,  # no uv: the approval-key step is skipped
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "ENV_FILE": str(env_file),
        "SECRETS_DIR": str(secrets),
    }
    res = subprocess.run(  # noqa: S603
        ["bash", str(SCRIPT)],  # noqa: S607
        cwd=REPO, env=env, capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    return res, env_file, secrets


def _parse(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([A-Z0-9_]+)=(.*)$", line)
        if m:
            out[m[1]] = m[2]
    return out


def test_env_example_lists_the_host_uid_and_gid_as_derived() -> None:
    lines = [x.strip() for x in (REPO / ".env.example").read_text("utf-8").splitlines()]
    assert "HOST_UID=__DERIVED__" in lines and "HOST_GID=__DERIVED__" in lines


def test_make_env_writes_the_invoking_users_uid_and_gid(tmp_path: Path) -> None:
    res, env_file, _ = _run_env(tmp_path)
    if os.getuid() == 0:
        assert res.returncode != 0  # refuses root
        return
    assert res.returncode == 0, res.stderr
    values = _parse(env_file)
    assert values["HOST_UID"] == str(os.getuid())
    assert values["HOST_GID"] == str(os.getgid())
    assert values["HOST_UID"] != "0" and values["HOST_GID"] != "0"


@pytest.mark.parametrize("which", ["uid", "gid"])
def test_make_env_refuses_root(tmp_path: Path, which: str) -> None:
    # the shim answers 0 for the chosen id and the real value for the other
    res, env_file, _ = _run_env_root(tmp_path, which)
    assert res.returncode != 0
    assert "root" in (res.stdout + res.stderr).lower()
    assert "HOST_UID=0" not in env_file.read_text("utf-8")
    assert "HOST_GID=0" not in env_file.read_text("utf-8")


def _run_env_root(
    tmp_path: Path, which: str
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    flag = "-u" if which == "uid" else "-g"
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "id").write_text(
        f'#!/bin/sh\nif [ "$1" = "{flag}" ]; then echo 0; else echo 1000; fi\n', encoding="utf-8"
    )
    (shim / "id").chmod(0o755)
    env_file = tmp_path / "scratch.env"
    env_file.write_text("", encoding="utf-8")
    env = {
        "PATH": f"{shim}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "ENV_FILE": str(env_file),
        "SECRETS_DIR": str(tmp_path / "secrets"),
    }
    res = subprocess.run(  # noqa: S603
        ["bash", str(SCRIPT)],  # noqa: S607
        cwd=REPO, env=env, capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    return res, env_file, tmp_path / "secrets"


def test_make_env_creates_a_missing_key_file_empty_with_mode_0600(tmp_path: Path) -> None:
    if os.getuid() == 0:
        return  # the script refuses root; covered above
    res, _, secrets = _run_env(tmp_path)
    assert res.returncode == 0, res.stderr
    key = secrets / "odoo_api_key"
    assert key.is_file() and key.read_bytes() == b""
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert key.stat().st_uid == os.getuid()


def test_make_env_never_reads_or_overwrites_an_existing_key_file(tmp_path: Path) -> None:
    if os.getuid() == 0:
        return
    secrets = tmp_path / "secrets"
    secrets.mkdir(mode=0o700)
    key = secrets / "odoo_api_key"
    key.write_text(SECRET_VALUE, encoding="utf-8")
    key.chmod(0o600)
    before = key.stat()
    res, _, _ = _run_env(tmp_path)
    assert res.returncode == 0, res.stderr
    assert key.read_text("utf-8") == SECRET_VALUE
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert key.stat().st_ino == before.st_ino  # same file, written in place or untouched
    assert SECRET_VALUE not in res.stdout + res.stderr


# ------------------------------------------------------------------ F: McpSettings and build_app


def _jwks(path: Path) -> Path:
    pub = (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    )
    x = base64.urlsafe_b64encode(pub).rstrip(b"=").decode()
    key = {"kty": "OKP", "crv": "Ed25519", "x": x, "kid": "k1", "alg": "EdDSA", "use": "sig"}
    path.write_text(json.dumps({"keys": [key]}), encoding="utf-8")
    return path


def _settings(tmp_path: Path, key_file: Path, **over: Any) -> Any:
    from commerce_mcp.settings import McpSettings

    return McpSettings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        mcp_database_url="postgresql+asyncpg://mcp_app:x@h/db",  # pyright: ignore[reportArgumentType]
        mcp_service_token="t" * 40,  # pyright: ignore[reportArgumentType]
        logistics_url="http://logistics-mock:8070",
        erp_adapter="odoo",
        mcp_odoo_url="http://odoo:8069",  # pyright: ignore[reportCallIssue]
        odoo_db="odoo",
        odoo_api_key_file=key_file,
        approval_verify_keys_file=_jwks(tmp_path / "jwks.json"),
        **over,
    )


@pytest.fixture
def asgi_mod(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """`commerce_mcp.asgi` imported fresh (it builds its module-level app from the environment,
    here the fake adapter on an empty seed directory), then used with explicit settings."""
    import importlib
    import sys

    for key in list(os.environ):
        monkeypatch.delenv(key, raising=False)
    seed = tmp_path / "seed"
    seed.mkdir()
    for k, v in {
        "MCP_DATABASE_URL": "postgresql+asyncpg://mcp_app:x@h/db",
        "MCP_SERVICE_TOKEN": "t" * 40,
        "LOGISTICS_URL": "http://logistics-mock:8070",
        "ERP_ADAPTER": "fake",
        "ERP_FAKE_SEED_DIR": str(seed),
    }.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(tmp_path)
    importlib.import_module("commerce_mcp.settings").get_mcp_settings.cache_clear()
    monkeypatch.delitem(sys.modules, "commerce_mcp.asgi", raising=False)
    mod = importlib.import_module("commerce_mcp.asgi")
    monkeypatch.delitem(sys.modules, "commerce_mcp.asgi", raising=False)
    return mod


@pytest.fixture
def recorded_client(asgi_mod: Any, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    calls: list[tuple[str, str, str]] = []

    class RecordingJson2Client:
        def __init__(self, base_url: str, database: str, api_key: SecretStr, **_: Any) -> None:
            calls.append((base_url, database, api_key.get_secret_value()))

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(asgi_mod, "Json2Client", RecordingJson2Client)
    return calls


def test_mcp_settings_read_the_in_network_odoo_url_from_mcp_odoo_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from commerce_mcp.settings import McpSettings

    monkeypatch.setenv("MCP_DATABASE_URL", "postgresql+asyncpg://mcp_app:x@h/db")
    monkeypatch.setenv("MCP_ODOO_URL", "http://odoo:8069")
    monkeypatch.setenv("ODOO_URL", "http://127.0.0.1:18069")  # the host-side value
    s = McpSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert s.mcp_odoo_url == "http://odoo:8069"  # pyright: ignore[reportAttributeAccessIssue]


def test_build_app_with_the_odoo_adapter_uses_the_in_network_url_and_key(
    tmp_path: Path, asgi_mod: Any, recorded_client: list[tuple[str, str, str]]
) -> None:
    from starlette.applications import Starlette

    key = tmp_path / "odoo_api_key"
    key.write_text(SECRET_VALUE + "\n", encoding="utf-8")
    key.chmod(0o600)
    app = asgi_mod.build_app(_settings(tmp_path, key, odoo_url="http://127.0.0.1:18069"))
    assert isinstance(app, Starlette)
    assert recorded_client == [("http://odoo:8069", "odoo", SECRET_VALUE)]


def test_unreadable_key_file_is_refused_naming_the_variable_not_the_key(
    tmp_path: Path,
    asgi_mod: Any,
    monkeypatch: pytest.MonkeyPatch,
    recorded_client: list[tuple[str, str, str]],
) -> None:
    key = tmp_path / "odoo_api_key"
    key.write_text(SECRET_VALUE, encoding="utf-8")
    real_read_text = Path.read_text

    def deny(self: Path, *a: Any, **k: Any) -> str:
        if self == key:
            raise PermissionError(13, "Permission denied", str(self))
        return real_read_text(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", deny)
    with pytest.raises(RuntimeError) as err:
        asgi_mod.build_app(_settings(tmp_path, key))
    assert "ODOO_API_KEY_FILE" in str(err.value)
    assert SECRET_VALUE not in str(err.value)
    assert recorded_client == []


def test_empty_key_file_is_refused_naming_the_variable(
    tmp_path: Path, asgi_mod: Any, recorded_client: list[tuple[str, str, str]]
) -> None:
    key = tmp_path / "odoo_api_key"
    key.write_text("", encoding="utf-8")
    key.chmod(0o600)
    with pytest.raises(RuntimeError) as err:
        asgi_mod.build_app(_settings(tmp_path, key))
    assert "ODOO_API_KEY_FILE" in str(err.value)
    assert recorded_client == []


def test_missing_key_file_is_refused_naming_the_variable(
    tmp_path: Path, asgi_mod: Any, recorded_client: list[tuple[str, str, str]]
) -> None:
    with pytest.raises(RuntimeError) as err:
        asgi_mod.build_app(_settings(tmp_path, tmp_path / "absent"))
    assert "ODOO_API_KEY_FILE" in str(err.value)
    assert recorded_client == []
