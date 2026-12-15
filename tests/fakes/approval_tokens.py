"""Test-side approval-token signer (M2.3): a real Ed25519 keypair per instance plus helpers that
forge bad tokens. Test code only; the production verifier is `commerce_mcp.tokens`.

`TestSigner(kid=...)`: `.keyset()` -> KeySet, `.jwks()` -> dict, `.mint(scope, roles=...)` -> str.
`scope` is duck-typed (`commerce_mcp.tokens.ApprovalScope`: action_type, entity_type, entity_id,
amount (Money | None), ticket_id, idempotency_key, version, payload_hash)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import importlib
import json
import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ISS = "harborline-api"
AUD = "commerce-mcp"
REQUIRED_CLAIMS = (
    "iss",
    "aud",
    "iat",
    "nbf",
    "exp",
    "jti",
    "apr_id",
    "ticket_id",
    "action_type",
    "entity_type",
    "entity_id",
    "amount_minor",
    "currency",
    "idk",
    "ver",
    "ph",
    "approver_ids",
    "approver_roles",
)


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class TestSigner:
    __test__ = False  # not a pytest class

    def __init__(self, kid: str = "hl-test-key-1") -> None:
        self.kid = kid
        self._key = Ed25519PrivateKey.generate()

    # --- keys -----------------------------------------------------------------------------
    def public_raw(self) -> bytes:
        return self._key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )

    def private_pem(self) -> bytes:
        return self._key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )

    def jwk(self) -> dict[str, str]:
        return {
            "kty": "OKP",
            "crv": "Ed25519",
            "x": _b64u(self.public_raw()),
            "kid": self.kid,
            "alg": "EdDSA",
            "use": "sig",
        }

    def jwks(self) -> dict[str, Any]:
        return {"keys": [self.jwk()]}

    def keyset(self) -> Any:
        return importlib.import_module("commerce_mcp.tokens").KeySet.from_jwks(self.jwks())

    # --- claims ---------------------------------------------------------------------------
    def claims(
        self,
        scope: Any,
        *,
        roles: Iterable[str],
        approver_ids: Sequence[str] = ("sam",),
        apr_id: str | None = None,
        jti: str | None = None,
        iat: datetime | None = None,
        ttl: int = 600,
        now: datetime | None = None,
        **overrides: Any,
    ) -> dict[str, Any]:
        issued = iat or now or datetime.now(UTC)
        stamp = int(issued.timestamp())
        amount = scope.amount
        claims: dict[str, Any] = {
            "iss": ISS,
            "aud": AUD,
            "iat": stamp,
            "nbf": stamp,
            "exp": stamp + ttl,
            "jti": jti or str(uuid.uuid4()),
            "apr_id": apr_id or f"APR-{uuid.uuid4().hex[:8]}",
            "ticket_id": scope.ticket_id,
            "action_type": scope.action_type,
            "entity_type": scope.entity_type,
            "entity_id": scope.entity_id,
            "amount_minor": None if amount is None else amount.amount_minor,
            "currency": None if amount is None else amount.currency,
            "idk": scope.idempotency_key,
            "ver": scope.version,
            "ph": scope.payload_hash,
            "approver_ids": list(approver_ids),
            "approver_roles": list(roles),
        }
        claims.update(overrides)
        return claims

    def _sign(self, claims: dict[str, Any], *, kid: str | None) -> str:
        headers = {} if kid is None else {"kid": kid}
        return jwt.encode(claims, self._key, algorithm="EdDSA", headers=headers)

    def mint(
        self,
        scope: Any,
        *,
        roles: Iterable[str],
        approver_ids: Sequence[str] = ("sam",),
        apr_id: str | None = None,
        jti: str | None = None,
        iat: datetime | None = None,
        ttl: int = 600,
        now: datetime | None = None,
        omit: Iterable[str] = (),
        **claim_overrides: Any,
    ) -> str:
        """A correctly signed token; `claim_overrides` replace claims, `omit` drops them."""
        claims = self.claims(
            scope,
            roles=roles,
            approver_ids=approver_ids,
            apr_id=apr_id,
            jti=jti,
            iat=iat,
            ttl=ttl,
            now=now,
            **claim_overrides,
        )
        for name in omit:
            claims.pop(name, None)
        return self._sign(claims, kid=self.kid)

    # --- forged tokens --------------------------------------------------------------------
    def mint_with_kid(self, scope: Any, *, kid: str | None, roles: Iterable[str]) -> str:
        """Valid signature, but the header carries `kid` (None -> no kid at all)."""
        return self._sign(self.claims(scope, roles=roles, now=datetime.now(UTC)), kid=kid)

    def forge_alg_none(
        self, scope: Any, *, roles: Iterable[str], now: datetime | None = None
    ) -> str:
        claims = self.claims(scope, roles=roles, now=now or datetime.now(UTC))
        header = {"alg": "none", "typ": "JWT", "kid": self.kid}
        body = _b64u(json.dumps(claims).encode())
        return f"{_b64u(json.dumps(header).encode())}.{body}."

    def forge_hs256_with_public_key(
        self, scope: Any, *, roles: Iterable[str], now: datetime | None = None
    ) -> str:
        """Algorithm-confusion token: HS256 keyed with the public key's raw bytes."""
        claims = self.claims(scope, roles=roles, now=now or datetime.now(UTC))
        header = {"alg": "HS256", "typ": "JWT", "kid": self.kid}
        signing_input = f"{_b64u(json.dumps(header).encode())}.{_b64u(json.dumps(claims).encode())}"
        sig = hmac.new(self.public_raw(), signing_input.encode(), hashlib.sha256).digest()
        return f"{signing_input}.{_b64u(sig)}"

    def tamper(self, token: str, **changes: Any) -> str:
        """Edit payload claims but keep the original signature."""
        head, payload, sig = token.split(".")
        claims = json.loads(_unb64u(payload))
        claims.update(changes)
        return f"{head}.{_b64u(json.dumps(claims).encode())}.{sig}"


__all__ = ["AUD", "ISS", "REQUIRED_CLAIMS", "TestSigner"]
