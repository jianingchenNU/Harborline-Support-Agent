# ruff: noqa: PT018, S603, S607
"""scripts/approval_keys.py (M2.3): idempotent dev key generation, never prints key material.

`uv run --frozen python scripts/approval_keys.py ensure --dir <d>` writes
approval_signing_key.pem (PKCS8, 0600) and approval_verify_keys.json (JWKS, one key, kid
"hl-" + sha256(raw pub)[:16]); existing files are left untouched. scripts/dev_env.sh calls it."""

from __future__ import annotations

import importlib
import json
import os
import stat
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives import serialization

from common.money import Money

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "approval_keys.py"
NOW = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)


def _ensure(directory: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["uv", "run", "--frozen", "python", str(SCRIPT), "ensure", "--dir", str(directory)],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _snapshot(d: Path) -> dict[str, tuple[bytes, int]]:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(d.iterdir())}


def test_ensure_creates_both_files(tmp_path: Path) -> None:
    d = tmp_path / "keys"
    res = _ensure(d)
    assert res.returncode == 0, res.stderr
    pem, jwks = d / "approval_signing_key.pem", d / "approval_verify_keys.json"
    assert pem.is_file() and jwks.is_file()
    assert stat.S_IMODE(os.stat(pem).st_mode) == 0o600
    doc = json.loads(jwks.read_text())
    assert len(doc["keys"]) == 1
    key = doc["keys"][0]
    assert key["kty"] == "OKP" and key["crv"] == "Ed25519" and key["alg"] == "EdDSA"
    assert key["use"] == "sig" and key["kid"].startswith("hl-") and len(key["kid"]) == 3 + 16


def test_jwks_verifies_token_signed_with_pem(tmp_path: Path) -> None:
    assert _ensure(tmp_path).returncode == 0
    tokens = importlib.import_module("commerce_mcp.tokens")
    keys = tokens.KeySet.from_jwks_file(tmp_path / "approval_verify_keys.json")
    kid = json.loads((tmp_path / "approval_verify_keys.json").read_text())["keys"][0]["kid"]
    private = serialization.load_pem_private_key(
        (tmp_path / "approval_signing_key.pem").read_bytes(), password=None
    )
    scope = tokens.ApprovalScope(
        action_type="cancel_order",
        entity_type="sale.order",
        entity_id="SO-1",
        amount=Money(amount_minor=100, currency="USD"),
        ticket_id="T-1",
        idempotency_key="idk-1",
        version="1",
        payload_hash="ph-1",
    )
    iat = int(NOW.timestamp())
    claims: dict[str, Any] = {
        "iss": "harborline-api",
        "aud": "commerce-mcp",
        "iat": iat,
        "nbf": iat,
        "exp": iat + 300,
        "jti": "j-1",
        "apr_id": "APR-1",
        "ticket_id": "T-1",
        "action_type": "cancel_order",
        "entity_type": "sale.order",
        "entity_id": "SO-1",
        "amount_minor": 100,
        "currency": "USD",
        "idk": "idk-1",
        "ver": "1",
        "ph": "ph-1",
        "approver_ids": ["sam"],
        "approver_roles": ["supervisor"],
    }
    token = jwt.encode(claims, private, algorithm="EdDSA", headers={"kid": kid})  # pyright: ignore[reportArgumentType]
    grant = tokens.verify_approval_token(token, keys, expected=scope, now=NOW)
    assert grant.kid == kid


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    assert _ensure(tmp_path).returncode == 0
    before = _snapshot(tmp_path)
    res = _ensure(tmp_path)
    assert res.returncode == 0, res.stderr
    assert _snapshot(tmp_path) == before


def test_output_has_no_key_material(tmp_path: Path) -> None:
    first, second = _ensure(tmp_path), _ensure(tmp_path)
    assert first.returncode == 0
    x = json.loads((tmp_path / "approval_verify_keys.json").read_text())["keys"][0]["x"]
    pem_body = "".join(
        (tmp_path / "approval_signing_key.pem").read_text().strip().splitlines()[1:-1]
    )
    for res in (first, second):
        out = res.stdout + res.stderr
        assert "PRIVATE KEY" not in out
        assert x not in out
        assert pem_body not in out


def test_dev_env_calls_approval_keys() -> None:
    assert "approval_keys.py" in (REPO / "scripts" / "dev_env.sh").read_text()


@pytest.mark.skipif(not SCRIPT.parent.exists(), reason="scripts dir missing")
def test_script_exists() -> None:
    assert SCRIPT.is_file()
