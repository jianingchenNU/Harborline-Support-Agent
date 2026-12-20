"""Approval tokens: Ed25519-signed JWTs (EdDSA) minted by the API when a human approves an action
(contracts/mcp-tools.md "Approval tokens", plan.md §4.5).

Header: `alg` must be `EdDSA` and `kid` must name a key of the verify key set (JWKS). Claims
(all required): `iss` "harborline-api", `aud` "commerce-mcp", `iat`, `nbf`, `exp` (lifetime
exp - iat ≤ 900 s, leeway 30 s), `jti`, `apr_id`, `ticket_id`, `action_type` (the tool name),
`entity_type`, `entity_id`, `amount_minor` + `currency` (both null for scopes without an amount),
`idk` (the idempotency key the approved action will run with), `ver` (the entity version the
approver saw: the order's `version`, or `writes.contact_version` for a contact), `ph` (the
approved arguments: `writes.payload_hash(tool, buyer, args)`), `approver_ids` (non-empty) and
`approver_roles` (non-empty subset of {supervisor, finance}). `ver` and `ph` are non-empty
strings.

Verification is split so the server can report a replayed token before a scope mismatch
(features/06 "Approval token replay is rejected"): `decode_approval_token` checks authenticity,
time and claim shapes; the caller then checks the jti against the store; `check_scope` compares
the scope. `verify_approval_token` does both checks without the jti step. Every failure raises
`common.errors.Unauthorized` with a fixed message; neither the token nor its claims are ever
echoed. Time is the caller's `now` (PyJWT's own clock checks are switched off).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import jwt

from commerce_mcp.errors import (
    CODE_SCOPE_MISMATCH,
    CODE_TOKEN_EXPIRED,
    CODE_TOKEN_INVALID,
    CODE_TOKEN_LIFETIME,
)
from common.errors import Unauthorized
from common.money import Money

ISSUER = "harborline-api"
AUDIENCE = "commerce-mcp"
ALGORITHM = "EdDSA"
LEEWAY = timedelta(seconds=30)
MAX_LIFETIME = timedelta(seconds=900)
APPROVER_ROLES: frozenset[str] = frozenset({"supervisor", "finance"})
REQUIRED_CLAIMS: tuple[str, ...] = (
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

INVALID = "invalid approval token"
EXPIRED = "approval token expired"
LIFETIME_TOO_LONG = "approval token lifetime too long"
SCOPE_MISMATCH = "approval token scope mismatch"
# Typed `details.code` of each failure (contracts/mcp-tools.md, m5b-plan §4.4 S4): the caller
# classifies an outcome by code, never by the message text.
CODE_INVALID = CODE_TOKEN_INVALID
CODE_EXPIRED = CODE_TOKEN_EXPIRED
CODE_LIFETIME = CODE_TOKEN_LIFETIME
_CODES: dict[str, str] = {
    INVALID: CODE_INVALID,
    EXPIRED: CODE_EXPIRED,
    LIFETIME_TOO_LONG: CODE_LIFETIME,
    SCOPE_MISMATCH: CODE_SCOPE_MISMATCH,
}


def denied(message: str) -> Unauthorized:
    """`Unauthorized` with the fixed message and its typed code (nothing of the token)."""
    return Unauthorized(message, details={"code": _CODES[message]})


@dataclass(frozen=True, slots=True)
class ApprovalScope:
    """What an approval covers; the server derives the expected scope from the call."""

    action_type: str
    entity_type: str
    entity_id: str
    amount: Money | None
    ticket_id: str
    idempotency_key: str
    version: str  # the entity version the approver saw (claim `ver`)
    payload_hash: str  # the approved arguments (claim `ph`)


@dataclass(frozen=True, slots=True)
class ApprovalGrant:
    jti: str
    apr_id: str
    kid: str
    approver_ids: tuple[str, ...]
    approver_roles: frozenset[str]
    scope: ApprovalScope
    issued_at: datetime
    expires_at: datetime


class KeySet:
    """Ed25519 verify keys by `kid` (JWKS). Anything other than OKP/Ed25519/EdDSA is refused."""

    def __init__(self, keys: Mapping[str, jwt.PyJWK]) -> None:
        self._keys = dict(keys)

    @classmethod
    def empty(cls) -> KeySet:
        """No keys: every token is refused (fail closed)."""
        return cls({})

    @classmethod
    def from_jwks(cls, jwks: Mapping[str, Any]) -> KeySet:
        raw_keys: object = jwks.get("keys")
        if not isinstance(raw_keys, list):
            raise ValueError("JWKS must have a 'keys' list")
        keys: dict[str, jwt.PyJWK] = {}
        for raw in cast(list[object], raw_keys):
            if not isinstance(raw, dict):
                raise ValueError("JWKS key entries must be objects")
            jwk = cast(dict[str, Any], raw)
            kid = jwk.get("kid")
            if not isinstance(kid, str) or not kid:
                raise ValueError("every JWKS key needs a kid")
            if jwk.get("kty") != "OKP" or jwk.get("crv") != "Ed25519":
                raise ValueError(f"key {kid}: only OKP/Ed25519 keys are accepted")
            if jwk.get("alg", ALGORITHM) != ALGORITHM:
                raise ValueError(f"key {kid}: alg must be {ALGORITHM}")
            if jwk.get("use", "sig") != "sig":
                raise ValueError(f"key {kid}: use must be sig")
            if kid in keys:
                raise ValueError(f"duplicate kid {kid}")
            try:
                keys[kid] = jwt.PyJWK(jwk, algorithm=ALGORITHM)
            except jwt.PyJWTError as exc:
                raise ValueError(f"key {kid}: not a valid Ed25519 JWK") from exc
        return cls(keys)

    @classmethod
    def from_jwks_file(cls, path: Path | str) -> KeySet:
        return cls.from_jwks(json.loads(Path(path).read_text(encoding="utf-8")))

    def get(self, kid: str) -> jwt.PyJWK | None:
        return self._keys.get(kid)

    def kids(self) -> frozenset[str]:
        return frozenset(self._keys)


def _str(claims: Mapping[str, Any], name: str) -> str:
    value = claims[name]
    if not isinstance(value, str) or not value.strip():
        raise denied(INVALID)
    return value


def _int(claims: Mapping[str, Any], name: str) -> int:
    value = claims[name]
    if isinstance(value, bool) or not isinstance(value, int):
        raise denied(INVALID)
    return value


def _str_list(claims: Mapping[str, Any], name: str) -> tuple[str, ...]:
    value = claims[name]
    if not isinstance(value, list) or not value:
        raise denied(INVALID)
    items = cast(list[object], value)
    if not all(isinstance(v, str) and v.strip() for v in items):
        raise denied(INVALID)
    return tuple(cast(list[str], items))


def _amount(claims: Mapping[str, Any]) -> Money | None:
    minor, currency = claims["amount_minor"], claims["currency"]
    if minor is None and currency is None:
        return None
    if isinstance(minor, bool) or not isinstance(minor, int) or not isinstance(currency, str):
        raise denied(INVALID)
    try:
        return Money(amount_minor=minor, currency=currency)
    except ValueError:
        raise denied(INVALID) from None


def _verified_claims(token: str, keys: KeySet) -> tuple[str, dict[str, Any]]:
    """Signature, algorithm, kid, iss and aud; returns (kid, claims). Time is checked later."""
    try:
        header = jwt.get_unverified_header(token)
    except (jwt.PyJWTError, ValueError, TypeError):
        raise denied(INVALID) from None
    kid = header.get("kid")
    if header.get("alg") != ALGORITHM or not isinstance(kid, str) or not kid:
        raise denied(INVALID)
    key = keys.get(kid)
    if key is None:
        raise denied(INVALID)
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            key=key,
            algorithms=[ALGORITHM],
            audience=AUDIENCE,
            issuer=ISSUER,
            options={
                "verify_signature": True,
                "verify_aud": True,
                "verify_iss": True,
                # time claims are checked against the caller's clock below
                "verify_exp": False,
                "verify_nbf": False,
                "verify_iat": False,
                "require": [],
            },
        )
    except (jwt.PyJWTError, ValueError, TypeError):
        raise denied(INVALID) from None
    return kid, claims


def decode_approval_token(token: str, keys: KeySet, *, now: datetime) -> ApprovalGrant:
    """Authenticity, time and claim shapes; no scope comparison and no jti check."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    kid, claims = _verified_claims(token, keys)
    if any(name not in claims for name in REQUIRED_CLAIMS):
        raise denied(INVALID)

    iat, nbf, exp = _int(claims, "iat"), _int(claims, "nbf"), _int(claims, "exp")
    issued_at = datetime.fromtimestamp(iat, UTC)
    not_before = datetime.fromtimestamp(nbf, UTC)
    expires_at = datetime.fromtimestamp(exp, UTC)
    if expires_at <= issued_at or not_before > expires_at:
        raise denied(INVALID)
    if expires_at - issued_at > MAX_LIFETIME:
        raise denied(LIFETIME_TOO_LONG)
    if issued_at > now + LEEWAY or not_before > now + LEEWAY:
        raise denied(INVALID)
    if now > expires_at + LEEWAY:
        raise denied(EXPIRED)

    roles = _str_list(claims, "approver_roles")
    if not set(roles) <= APPROVER_ROLES:
        raise denied(INVALID)
    scope = ApprovalScope(
        action_type=_str(claims, "action_type"),
        entity_type=_str(claims, "entity_type"),
        entity_id=_str(claims, "entity_id"),
        amount=_amount(claims),
        ticket_id=_str(claims, "ticket_id"),
        idempotency_key=_str(claims, "idk"),
        version=_str(claims, "ver"),
        payload_hash=_str(claims, "ph"),
    )
    return ApprovalGrant(
        jti=_str(claims, "jti"),
        apr_id=_str(claims, "apr_id"),
        kid=kid,
        approver_ids=_str_list(claims, "approver_ids"),
        approver_roles=frozenset(roles),
        scope=scope,
        issued_at=issued_at,
        expires_at=expires_at,
    )


def _same_amount(a: Money | None, b: Money | None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return a.amount_minor == b.amount_minor and a.currency == b.currency


def check_scope(grant: ApprovalGrant, expected: ApprovalScope) -> None:
    """The token covers exactly this action (tool, entity, amount, ticket, idempotency key,
    entity version and arguments)."""
    got = grant.scope
    if (
        got.action_type != expected.action_type
        or got.entity_type != expected.entity_type
        or got.entity_id != expected.entity_id
        or not _same_amount(got.amount, expected.amount)
        or got.ticket_id != expected.ticket_id
        or got.idempotency_key != expected.idempotency_key
        or got.version != expected.version
        or got.payload_hash != expected.payload_hash
    ):
        raise denied(SCOPE_MISMATCH)


def verify_approval_token(
    token: str, keys: KeySet, *, expected: ApprovalScope, now: datetime
) -> ApprovalGrant:
    """`decode_approval_token` + `check_scope` (jti single use is the store's job)."""
    grant = decode_approval_token(token, keys, now=now)
    check_scope(grant, expected)
    return grant


def covers(grant: ApprovalGrant, required: Sequence[str] | frozenset[str]) -> bool:
    return set(required) <= grant.approver_roles


__all__ = [
    "ALGORITHM",
    "APPROVER_ROLES",
    "AUDIENCE",
    "CODE_EXPIRED",
    "CODE_INVALID",
    "CODE_LIFETIME",
    "CODE_SCOPE_MISMATCH",
    "ISSUER",
    "LEEWAY",
    "MAX_LIFETIME",
    "REQUIRED_CLAIMS",
    "ApprovalGrant",
    "ApprovalScope",
    "KeySet",
    "check_scope",
    "covers",
    "decode_approval_token",
    "denied",
    "verify_approval_token",
]
