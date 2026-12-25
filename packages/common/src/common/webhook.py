"""The signature of the inbound email webhook (contracts/rest-api.md "Inbound email webhook")."""

from __future__ import annotations

import hashlib
import hmac

TIMESTAMP_HEADER = "X-Harborline-Timestamp"
SIGNATURE_HEADER = "X-Harborline-Signature"
SIGNATURE_SCHEME = "v1"


def sign(secret: str, timestamp: str, body: bytes) -> str:
    """`v1=` + hex(HMAC-SHA256(secret, timestamp + "." + body))."""
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return f"{SIGNATURE_SCHEME}={mac.hexdigest()}"


__all__ = ["SIGNATURE_HEADER", "SIGNATURE_SCHEME", "TIMESTAMP_HEADER", "sign"]
