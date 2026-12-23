"""Approval-token minting (m5b-plan §3.5, §2.6) — the only module that loads the private key.

At the last key the API mints one EdDSA JWT per R2/R3 action of `approved_actions` (R1 actions
need none) and stores it in `app.approval_tokens` (≤ 15 min at rest). The token never leaves the
decision transaction except as that row: not in the HTTP response, an event, a decision row, a
log line or an exception (ruling C; owner ruling 5).

Failure handling (§2.6 B-R2-2): every row is validated in code before the INSERT; any failure of
signing, validation or the INSERT is replaced by `MintFailed` raised outside the `except` block
(no cause, no context), and the original exception is never logged.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

ISSUER = "harborline-api"
AUDIENCE = "commerce-mcp"
ALGORITHM = "EdDSA"
LIFETIME = timedelta(seconds=900)
KEY_ROLES = frozenset({"supervisor", "finance"})
TOKEN_TIERS = frozenset({"R2", "R3"})
CONTACT_TOOLS = frozenset({"update_contact"})
_JWT = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_INSERT = text(
    "INSERT INTO app.approval_tokens (approval_id, action_index, jti, token, expires_at,"
    " created_at) VALUES (:approval_id, :action_index, :jti, :token, :expires_at, :created_at)"
)


class MintFailed(Exception):
    """Minting or storing the tokens failed; the message never holds a token or a claim value.

    `code` is the HTTP error code: `mint_failed` (signing or storage) or `mint_refused` (the
    request cannot be minted: a role outside {supervisor, finance} or an empty claim)."""

    def __init__(self, message: str, *, code: str = "mint_failed") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class SigningKey:
    key: Ed25519PrivateKey
    kid: str

    def __repr__(self) -> str:  # never print key material
        return f"SigningKey(kid={self.kid!r})"


def kid_for(key: Ed25519PrivateKey) -> str:
    """`"hl-" + sha256(raw public key)[:16]`, the rule of scripts/approval_keys.py."""
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return "hl-" + hashlib.sha256(raw).hexdigest()[:16]


def load_signing_key(path: Path) -> SigningKey:
    """The Ed25519 PKCS8 PEM at `path`; `ValueError` (no key material in the message) when it
    is unreadable or not Ed25519."""
    try:
        loaded = serialization.load_pem_private_key(path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError):
        raise ValueError("the approval signing key file is unreadable or not a PEM key") from None
    if not isinstance(loaded, Ed25519PrivateKey):
        raise ValueError("the approval signing key is not an Ed25519 key")
    return SigningKey(loaded, kid_for(loaded))


def sign_claims(key: Ed25519PrivateKey, claims: Mapping[str, Any], *, kid: str) -> str:
    """The compact JWT of `claims` (header alg EdDSA, kid, typ JWT)."""
    return jwt.encode(dict(claims), key, algorithm=ALGORITHM, headers={"kid": kid, "typ": "JWT"})


class TokenRow(BaseModel):
    """An `approval_tokens` row, validated before the INSERT (§2.6 measure 1)."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    approval_id: uuid.UUID
    action_index: int = Field(ge=0)
    jti: uuid.UUID
    token: str = Field(min_length=1)
    expires_at: AwareDatetime
    created_at: AwareDatetime

    @field_validator("token")
    @classmethod
    def _jwt_shape(cls, value: str) -> str:
        if _JWT.fullmatch(value) is None:
            raise ValueError("not a compact JWT")
        return value


@dataclass(frozen=True, slots=True)
class Approver:
    user_id: uuid.UUID
    role_key: str


@dataclass(frozen=True, slots=True)
class Minted:
    action_index: int
    jti: uuid.UUID


def _entity(action: Mapping[str, Any]) -> tuple[str, Any]:
    payload: Mapping[str, Any] = action.get("payload") or {}
    if action.get("action_type") in CONTACT_TOOLS:
        return "res.partner", payload.get("contact_id")
    return "sale.order", action.get("so_no") or payload.get("so_no")


def _non_empty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def build_claims(
    action: Mapping[str, Any],
    *,
    approval_id: uuid.UUID,
    ticket_id: uuid.UUID,
    approvers: Sequence[Approver],
    issued_at: int,
    jti: uuid.UUID,
) -> dict[str, Any]:
    """The claim set commerce-mcp verifies (MCP1), or `MintFailed(code="mint_refused")`."""
    roles = [a.role_key for a in approvers]
    if not approvers or not set(roles) <= KEY_ROLES:
        raise MintFailed("approver roles cannot be minted", code="mint_refused")
    entity_type, entity_id = _entity(action)
    payload: Mapping[str, Any] = action.get("payload") or {}
    amount = payload.get("amount")
    amount_minor: int | None = None
    currency: str | None = None
    if isinstance(amount, Mapping):
        amount_minor, currency = amount.get("amount_minor"), amount.get("currency")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": issued_at,
        "nbf": issued_at,
        "exp": issued_at + int(LIFETIME.total_seconds()),
        "jti": str(jti),
        "apr_id": str(approval_id),
        "ticket_id": str(ticket_id),
        "action_type": action.get("action_type"),
        "entity_type": entity_type,
        "entity_id": entity_id,
        "amount_minor": amount_minor,
        "currency": currency,
        "idk": action.get("idempotency_key"),
        "ver": action.get("approval_version"),
        "ph": action.get("payload_hash"),
        "approver_ids": [str(a.user_id) for a in approvers],
        "approver_roles": roles,
    }
    required = ("action_type", "entity_id", "idk", "ver", "ph")
    if not all(_non_empty(claims[name]) for name in required):
        raise MintFailed("a required claim would be empty", code="mint_refused")
    if (amount_minor is None) != (currency is None):
        raise MintFailed("amount claims are incomplete", code="mint_refused")
    return claims


async def mint_tokens(
    session: AsyncSession,
    signing_key: SigningKey | None,
    *,
    approval_id: uuid.UUID,
    ticket_id: uuid.UUID,
    actions: Sequence[Mapping[str, Any]],
    approvers: Sequence[Approver],
    now: datetime,
    wall_clock: Callable[[], datetime] | None = None,
) -> list[Minted]:
    """Sign and store one token per R2/R3 action; returns the jtis (no token). Raises only
    `MintFailed`, with neither a cause nor a context. `wall_clock` (M6.4, only under
    `settings.fixed_now`): the row's `expires_at` is `wall_clock()` + the token's life, so the
    database's guards (`approval_tokens_ready`, the purge; both on `now()`) judge it in real
    time; the JWT claims stay on the run clock. None: the row expires with the JWT `exp`."""
    if signing_key is None:
        raise MintFailed("no approval signing key is configured")
    issued_at = int(now.timestamp())
    rows: list[TokenRow] = []
    for index, action in enumerate(actions):
        if action.get("tier") not in TOKEN_TIERS:
            continue
        jti = uuid.uuid4()
        claims = build_claims(
            action,
            approval_id=approval_id,
            ticket_id=ticket_id,
            approvers=approvers,
            issued_at=issued_at,
            jti=jti,
        )
        expires_at = None
        if wall_clock is not None:
            expires_at = wall_clock() + timedelta(seconds=int(claims["exp"]) - int(claims["iat"]))
        rows.append(_row(signing_key, claims, approval_id, index, jti, now, expires_at))
    failed = False
    try:
        for row in rows:
            await session.execute(_INSERT, row.model_dump())
    except Exception:
        failed = True
    if failed:
        raise MintFailed("approval token rows could not be stored")
    return [Minted(r.action_index, r.jti) for r in rows]


def _row(
    signing_key: SigningKey,
    claims: Mapping[str, Any],
    approval_id: uuid.UUID,
    index: int,
    jti: uuid.UUID,
    now: datetime,
    expires_at: datetime | None = None,
) -> TokenRow:
    token: str | None = None
    try:
        token = sign_claims(signing_key.key, claims, kid=signing_key.kid)
    except Exception:
        token = None
    if token is None:
        raise MintFailed("the approval token could not be signed")
    fields: list[str] | None = None
    row: TokenRow | None = None
    try:
        row = TokenRow(
            approval_id=approval_id,
            action_index=index,
            jti=jti,
            token=token,
            expires_at=expires_at
            if expires_at is not None
            else datetime.fromtimestamp(int(claims["exp"]), now.tzinfo),
            created_at=now,
        )
    except ValidationError as exc:
        fields = sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]})
    del token
    if row is None:
        raise MintFailed(f"invalid approval token row: {', '.join(fields or ['row'])}")
    return row


__all__ = [
    "ALGORITHM",
    "AUDIENCE",
    "ISSUER",
    "LIFETIME",
    "Approver",
    "MintFailed",
    "Minted",
    "SigningKey",
    "TokenRow",
    "build_claims",
    "kid_for",
    "load_signing_key",
    "mint_tokens",
    "sign_claims",
]
