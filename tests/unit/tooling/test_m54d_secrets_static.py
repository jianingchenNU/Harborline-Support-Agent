# ruff: noqa: S603, S607, PT018, E501
"""M5.4d (static): the signing key lives in the api only; nothing else mints; the auto-execution
allowlist is empty by default and never written by `make env` (m5b-plan §9, §10; T-SEC-1, T-SEC-3,
T-SEC-6, T-AUTO-1).

Owner decisions binding these tests (quoted):
- mandate 2026-12-19: "Signing key readable by the API only; worker/agent can neither mint nor
  approve ... no token in checkpoints or logs ... Auto-execution allowlist empty by default; no
  real money path";
- ruling 5: "tokens prefixed `hlpat_`, never logged";
- container ruling 2026-12-19 (key files): "key file stays 0600 and is the only copy, mounted
  read-only as a single file into [the one service], which runs as the host uid/gid" (plan Q-10:
  the api runs as the host uid/gid to read the 0600 signing key);
- hard limit: "No start-up guard ... weakened".

Interface fixed here (plan §9, T-SEC-1): compose `api` has, in its OWN `environment` block (not in
the shared `x-app-env` anchor the worker merges), `APPROVAL_SIGNING_KEY_FILE` =
`/run/harborline/approval_signing_key.pem`, a single-file read-only long-syntax bind of
`../.secrets/approval_signing_key.pem` with `create_host_path: false`, and
`user: "${HOST_UID:?...}:${HOST_GID:?...}"`. No other service names the variable or the file.
`.env.example` keeps its (host side) `MCP_AUTO_EXECUTE_ACTIONS` out of the generated `.env`:
`make env` writes no line of that name (plan §10, N8).
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from fakes.compose_env import SERVICES, env_of, mounts_of

REPO = Path(__file__).resolve().parents[3]
COMPOSE = yaml.safe_load((REPO / "infra" / "compose.dev.yml").read_text("utf-8"))
SIGNING_TARGET = "/run/harborline/approval_signing_key.pem"
PEM = "approval_signing_key"


# --- T-SEC-1: compose --------------------------------------------------------------------------
def test_the_shared_app_env_anchor_does_not_carry_the_signing_key() -> None:
    """The worker merges `x-app-env`; the key setting must not ride along."""
    assert "APPROVAL_SIGNING_KEY_FILE" not in COMPOSE["x-app-env"]
    assert "APPROVAL_SIGNING_KEY_FILE" not in json.dumps(COMPOSE["x-app-env"])


def test_the_api_names_the_signing_key_file_in_its_own_environment() -> None:
    api_raw = SERVICES["api"]["environment"]
    assert api_raw["APPROVAL_SIGNING_KEY_FILE"] == SIGNING_TARGET  # a container path, literal
    assert env_of("api")["APPROVAL_SIGNING_KEY_FILE"] == SIGNING_TARGET


def test_the_api_mounts_the_signing_key_as_one_read_only_file() -> None:
    pems = [m for m in mounts_of("api") if PEM in m["source"] or PEM in m["target"]]
    assert len(pems) == 1, mounts_of("api")
    mount = pems[0]
    assert mount["source"] == "../.secrets/approval_signing_key.pem"
    assert mount["target"] == SIGNING_TARGET
    assert mount["read_only"] is True
    # long syntax with create_host_path false: a missing file is an error, never a root-owned
    # directory (the Odoo key pattern of 2026-12-19)
    assert mount["long"] is True and mount["create_host_path"] is False
    for m in mounts_of("api"):
        assert not re.search(r"\.secrets/?$", m["source"]), "never the whole secrets directory"


def test_the_api_runs_as_the_host_uid_and_gid_to_read_the_0600_key() -> None:
    user = str(SERVICES["api"].get("user", ""))
    assert re.fullmatch(r"\$\{HOST_UID:\?[^}]*\}:\$\{HOST_GID:\?[^}]*\}", user), user


def test_only_the_api_names_the_signing_key_variable_or_file() -> None:
    for name, service in SERVICES.items():
        text = json.dumps(service)
        if name == "api":
            continue
        assert "APPROVAL_SIGNING_KEY" not in text, f"{name} names the signing key variable"
        assert PEM not in text, f"{name} mentions the signing key file"


def test_the_worker_mounts_nothing_from_the_secrets_directory() -> None:
    for m in mounts_of("worker"):
        assert ".secrets" not in m["source"], m
    assert not any(".secrets" in str(v) for v in SERVICES["worker"].get("volumes") or [])


def test_commerce_mcp_mounts_only_the_jwks_and_the_odoo_key_from_secrets() -> None:
    sources = sorted(m["source"] for m in mounts_of("commerce-mcp") if ".secrets" in m["source"])
    assert sources == [
        "../.secrets/approval_verify_keys.json",
        "../.secrets/odoo_api_key",
    ]


def test_the_api_gets_no_verify_keys_setting_and_the_worker_neither_key_nor_jwks_privately() -> (
    None
):
    """The api signs, commerce-mcp verifies; the worker needs neither file."""
    assert "APPROVAL_VERIFY_KEYS_FILE" not in env_of("worker")
    assert "APPROVAL_SIGNING_KEY_FILE" not in env_of("worker")
    assert "APPROVAL_SIGNING_KEY_FILE" not in env_of("commerce-mcp")


@pytest.mark.parametrize(
    "dockerfile", ["apps/worker/Dockerfile", "services/commerce-mcp/Dockerfile"]
)
def test_the_worker_and_commerce_mcp_images_bake_in_no_api_code_and_no_secrets(
    dockerfile: str,
) -> None:
    lines = (REPO / dockerfile).read_text("utf-8").splitlines()
    copies = [ln for ln in lines if ln.strip().startswith(("COPY", "ADD"))]
    assert not any(".secrets" in ln for ln in lines)
    # the api's pyproject may be copied for the uv workspace; its source never is
    assert not any(re.search(r"COPY\s+apps/api\s", ln) for ln in copies), copies


# --- T-SEC-3: nothing outside the api mints ------------------------------------------------------
NON_API_SOURCES = (
    "packages/agent/src",
    "apps/worker/src",
    "packages/policy/src",
    "packages/common/src",
    "packages/erp_gateway/src",
    "packages/guards/src",
    "packages/rag/src",
    "services/commerce-mcp/src",
)
FORBIDDEN_NAMES = {"load_pem_private_key", "Ed25519PrivateKey", "sign_claims", "minting"}


def violations(source: str) -> list[str]:
    """What a module must not contain outside the api: an import of the `api` package, a name of
    the key-handling API, or `jwt.encode`."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [f"import {a.name}" for a in node.names if a.name.split(".")[0] == "api"]
            found += [
                f"import {a.name}"
                for a in node.names
                if a.name.rsplit(".", 1)[-1] in FORBIDDEN_NAMES
            ]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module.split(".")[0] == "api":
                found.append(f"from {module}")
            found += [
                f"from {module} import {a.name}" for a in node.names if a.name in FORBIDDEN_NAMES
            ]
        elif isinstance(node, ast.Attribute):
            if node.attr in FORBIDDEN_NAMES:
                found.append(f".{node.attr}")
            if (
                node.attr == "encode"
                and isinstance(node.value, ast.Name)
                and node.value.id == "jwt"
            ):
                found.append("jwt.encode")
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            found.append(node.id)
    return found


def test_the_scanner_flags_what_it_is_meant_to_flag() -> None:
    assert violations("import jwt\njwt.encode({}, k)")
    assert violations("from api.approvals.minting import sign_claims")
    assert violations("import api.approvals.minting")
    assert violations(
        "from cryptography.hazmat.primitives.serialization import load_pem_private_key"
    )
    assert violations("from x import Ed25519PrivateKey")
    assert violations("serialization.load_pem_private_key(b'')")
    assert violations("import jwt\njwt.decode(t, k, algorithms=['EdDSA'])") == []
    assert (
        violations("from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey")
        == []
    )


def test_the_scan_finds_the_one_module_that_loads_the_key() -> None:
    """Positive control: the api's minting module is what the scanner is looking for."""
    hits = {
        str(p.relative_to(REPO))
        for p in (REPO / "apps/api/src").rglob("*.py")
        if {".load_pem_private_key", "jwt.encode"} & set(violations(p.read_text("utf-8")))
    }
    assert hits == {"apps/api/src/api/approvals/minting.py"}


@pytest.mark.parametrize("root", NON_API_SOURCES)
def test_no_module_outside_the_api_imports_minting_or_loads_a_private_key(root: str) -> None:
    base = REPO / root
    assert base.is_dir(), root
    bad = {
        str(p.relative_to(REPO)): v
        for p in sorted(base.rglob("*.py"))
        if "migrations" not in p.parts and (v := violations(p.read_text("utf-8")))
    }
    assert bad == {}


def test_only_the_api_minting_module_uses_the_private_key_api_inside_the_api() -> None:
    key_api = {"load_pem_private_key", "Ed25519PrivateKey", "jwt.encode", ".load_pem_private_key"}
    bad = {
        str(p.relative_to(REPO)): hits
        for p in sorted((REPO / "apps/api/src").rglob("*.py"))
        if p.name != "minting.py"
        and (hits := [x for x in violations(p.read_text("utf-8")) if x in key_api])
    }
    assert bad == {}, "api.approvals.minting is the only module that loads the private key"


@pytest.mark.parametrize(
    "pyproject",
    [
        "apps/worker/pyproject.toml",
        "packages/agent/pyproject.toml",
        "packages/policy/pyproject.toml",
        "packages/common/pyproject.toml",
        "services/commerce-mcp/pyproject.toml",
    ],
)
def test_nothing_that_runs_in_the_worker_or_commerce_mcp_depends_on_the_api(
    pyproject: str,
) -> None:
    text = (REPO / pyproject).read_text("utf-8")
    assert "harborline-api" not in text, pyproject
    assert "apps/api" not in text


# --- T-SEC-6: only execute_actions sends writes ----------------------------------------------------
def test_mcp_caller_write_is_called_only_from_the_execute_actions_node() -> None:
    callers: set[str] = set()
    for root in ("packages", "apps", "services/commerce-mcp/src"):
        for path in (REPO / root).rglob("*.py"):
            if "migrations" in path.parts or "tests" in path.parts:
                continue
            for node in ast.walk(ast.parse(path.read_text("utf-8"))):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "write"
                    and node.args
                    and isinstance(node.args[0], ast.Name)
                    and node.args[0].id == "name"
                ):
                    callers.add(str(path.relative_to(REPO)))
    assert callers == {"packages/agent/src/agent/nodes/execute_actions.py"}


def test_the_sop_tool_allowlist_is_read_only() -> None:
    from agent.sop.allowlist import allowed_tools  # noqa: F401  (the module exists since M5a)
    from agent.tools.mcp_caller import READ_ONLY_TOOLS
    from policy.sops.registry import default_sop_registry

    write_tools = {
        "cancel_order", "request_order_change", "create_rma", "create_claim",
        "issue_credit_note", "issue_refund", "send_document", "update_contact",
    }  # fmt: skip
    assert not (READ_ONLY_TOOLS & write_tools)
    for spec in default_sop_registry().specs():
        assert set(spec.read_tools) <= set(READ_ONLY_TOOLS) | {"kb_search"}, spec.sop_id


# --- T-AUTO-1: the allowlist is empty by default and `make env` never writes it ------------------
def test_compose_passes_each_auto_execute_allowlist_to_its_own_service_only_and_empty() -> None:
    """M6.1c (owner decision 3): MCP_AUTO_EXECUTE_ACTIONS is commerce-mcp's, AGENT_AUTO_EXECUTE_
    ACTIONS the worker's; no other service sees either, and the worker never gets the server's."""
    for name, service in SERVICES.items():
        text = json.dumps(service)
        if name == "commerce-mcp":
            assert (
                service["environment"]["MCP_AUTO_EXECUTE_ACTIONS"]
                == "${MCP_AUTO_EXECUTE_ACTIONS:-}"
            )
            assert env_of(name)["MCP_AUTO_EXECUTE_ACTIONS"] == ""  # unset on the host: empty
            assert "AGENT_AUTO_EXECUTE" not in text
        elif name == "worker":
            assert (
                service["environment"]["AGENT_AUTO_EXECUTE_ACTIONS"]
                == "${AGENT_AUTO_EXECUTE_ACTIONS:-}"
            )
            assert env_of(name)["AGENT_AUTO_EXECUTE_ACTIONS"] == ""  # unset on the host: empty
            assert "MCP_AUTO_EXECUTE" not in text, "the worker never gets the server's allowlist"
        else:
            assert "AUTO_EXECUTE" not in text, f"{name} sets an auto-execution allowlist"
    assert "AUTO_EXECUTE" not in json.dumps(COMPOSE["x-app-env"])


def test_the_example_env_has_no_auto_execute_value_and_the_settings_default_is_empty() -> None:
    from commerce_mcp.settings import McpSettings
    from common.config import Settings

    for line in (REPO / ".env.example").read_text("utf-8").splitlines():
        m = re.match(r"^\s*#?\s*(MCP|AGENT)_AUTO_EXECUTE_ACTIONS=(.*)$", line)
        if m:
            assert m.group(2).strip() == "", "no example value for an auto-execution allowlist"
    text = (REPO / ".env.example").read_text("utf-8")
    assert re.search(r"^# AGENT_AUTO_EXECUTE_ACTIONS=$", text, flags=re.M), "commented, empty line"
    assert not re.search(r"^AGENT_AUTO_EXECUTE_ACTIONS=", text, flags=re.M), "never active"
    assert Settings.model_fields["mcp_auto_execute_actions"].default == frozenset()
    assert Settings.model_fields["agent_auto_execute_actions"].default == frozenset()
    assert McpSettings.model_fields["mcp_auto_execute_actions"].default == frozenset()


def test_make_env_never_writes_the_auto_execute_allowlist(tmp_path: Path) -> None:
    """N8: the generated .env has no MCP_AUTO_EXECUTE_ACTIONS line (empty or not); an operator who
    wants an allowlist writes it by hand. PATH has no uv: the key step is skipped."""
    env_file = tmp_path / "scratch.env"
    secrets = tmp_path / "secrets"
    run = subprocess.run(
        ["bash", str(REPO / "scripts" / "dev_env.sh")],
        cwd=REPO,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
            "ENV_FILE": str(env_file),
            "SECRETS_DIR": str(secrets),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    assert "MCP_AUTO_EXECUTE_ACTIONS" not in env_file.read_text("utf-8")
    assert "AGENT_AUTO_EXECUTE_ACTIONS" not in env_file.read_text("utf-8")
    assert "AUTO_EXECUTE_ACTIONS" not in run.stdout + run.stderr
    # an existing value of the operator is kept as it is
    env_file.write_text("MCP_AUTO_EXECUTE_ACTIONS=send_document\n", "utf-8")
    again = subprocess.run(
        ["bash", str(REPO / "scripts" / "dev_env.sh")],
        cwd=REPO,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
            "ENV_FILE": str(env_file),
            "SECRETS_DIR": str(secrets),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert again.returncode == 0, again.stderr
    assert "MCP_AUTO_EXECUTE_ACTIONS=send_document\n" in env_file.read_text("utf-8")
    env_file.write_text("AGENT_AUTO_EXECUTE_ACTIONS=send_document\n", "utf-8")
    kept = subprocess.run(
        ["bash", str(REPO / "scripts" / "dev_env.sh")],
        cwd=REPO,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
            "ENV_FILE": str(env_file),
            "SECRETS_DIR": str(secrets),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert kept.returncode == 0, kept.stderr
    assert "AGENT_AUTO_EXECUTE_ACTIONS=send_document\n" in env_file.read_text("utf-8")
