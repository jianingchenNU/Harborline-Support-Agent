"""Dev approval-token keys (Ed25519): `python scripts/approval_keys.py ensure [--dir .secrets]`.

Idempotent: if either file is missing, writes a new keypair as
* `approval_signing_key.pem`: the private key, PKCS8 PEM, mode 0600 (read by the API only);
* `approval_verify_keys.json`: a JWKS with the public key, mode 0644 (read by commerce-mcp),
  `{"kty": "OKP", "crv": "Ed25519", "x", "kid", "alg": "EdDSA", "use": "sig"}` with
  kid = "hl-" + sha256(raw public key).hex()[:16].
Existing files are never touched (refuses if only one of the two exists). Key material is never
printed. Production keys come from the secret store, not from this script.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

SIGNING_KEY_FILE = "approval_signing_key.pem"
VERIFY_KEYS_FILE = "approval_verify_keys.json"


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def kid_for(public_raw: bytes) -> str:
    return "hl-" + hashlib.sha256(public_raw).hexdigest()[:16]


def _write(path: Path, data: bytes, mode: int) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.chmod(path, mode)  # umask-independent


def ensure(directory: Path) -> str:
    """Create the keypair if absent; returns a one-line status (no key material)."""
    pem_path, jwks_path = directory / SIGNING_KEY_FILE, directory / VERIFY_KEYS_FILE
    have_pem, have_jwks = pem_path.exists(), jwks_path.exists()
    if have_pem and have_jwks:
        return f"approval keys present in {directory} (unchanged)"
    if have_pem != have_jwks:
        present = pem_path if have_pem else jwks_path
        raise SystemExit(
            f"approval_keys: only {present.name} exists in {directory}; "
            "move it away to generate a new pair (refusing to mix keys)"
        )
    if not directory.exists():
        directory.mkdir(parents=True, mode=0o700)
    key = Ed25519PrivateKey.generate()
    public_raw = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    kid = kid_for(public_raw)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    jwks = {
        "keys": [
            {
                "kty": "OKP",
                "crv": "Ed25519",
                "x": _b64u(public_raw),
                "kid": kid,
                "alg": "EdDSA",
                "use": "sig",
            }
        ]
    }
    _write(pem_path, pem, 0o600)
    _write(jwks_path, (json.dumps(jwks, indent=2) + "\n").encode(), 0o644)
    return f"approval keys created in {directory} (kid {kid})"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="command", required=True)
    p_ensure = sub.add_parser("ensure", help="create the dev keypair if missing")
    p_ensure.add_argument("--dir", type=Path, default=Path(".secrets"))
    args = parser.parse_args(argv)
    if args.command == "ensure":
        print(f"approval_keys: {ensure(args.dir)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
