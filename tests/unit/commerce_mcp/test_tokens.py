# ruff: noqa: PT018
"""commerce_mcp.tokens (M2.3): Ed25519 approval-token verification.

`verify_approval_token(token, keys, *, expected: ApprovalScope, now) -> ApprovalGrant`; every
failure raises `common.errors.Unauthorized` with a message containing one of: "invalid approval
token", "approval token expired", "approval token lifetime too long", "approval token scope
mismatch". The message never contains the token. jti single use is the store's job."""

from __future__ import annotations

import importlib
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from common.errors import Unauthorized
from common.money import Money
from fakes.approval_tokens import REQUIRED_CLAIMS, TestSigner

NOW = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
ROLES = ["supervisor"]


def _tokens() -> Any:
    return importlib.import_module("commerce_mcp.tokens")


def _scope(**over: Any) -> Any:
    base: dict[str, Any] = {
        "action_type": "issue_credit_note",
        "entity_type": "sale.order",
        "entity_id": "SO-2026-01842",
        "amount": Money(amount_minor=12_500, currency="USD"),
        "ticket_id": "T-1001",
        "idempotency_key": "idk-abc-123",
        "version": "7",
        "payload_hash": "ph-abc-123",
    }
    base.update(over)
    return _tokens().ApprovalScope(**base)


@pytest.fixture
def signer() -> TestSigner:
    return TestSigner()


def _verify(token: str, signer: TestSigner, scope: Any = None, now: datetime = NOW) -> Any:
    return _tokens().verify_approval_token(
        token, signer.keyset(), expected=scope or _scope(), now=now
    )


def test_valid_token_yields_grant(signer: TestSigner) -> None:
    token = signer.mint(
        _scope(),
        roles=["supervisor", "finance"],
        approver_ids=("sam", "fin"),
        apr_id="APR-77",
        jti="jti-1",
        iat=NOW,
        ttl=600,
    )
    grant = _verify(token, signer)
    assert grant.jti == "jti-1"
    assert grant.apr_id == "APR-77"
    assert grant.kid == signer.kid
    assert grant.approver_ids == ("sam", "fin")
    assert grant.approver_roles == frozenset({"supervisor", "finance"})
    assert grant.scope == _scope()
    assert grant.issued_at == NOW and grant.issued_at.tzinfo is not None
    assert grant.expires_at == NOW + timedelta(seconds=600)


def test_null_amount_scope(signer: TestSigner) -> None:
    scope = _scope(amount=None, action_type="cancel_order")
    grant = _verify(signer.mint(scope, roles=ROLES, now=NOW), signer, scope)
    assert grant.scope.amount is None


# --- forged / malformed -------------------------------------------------------------------


def test_alg_none_rejected(signer: TestSigner) -> None:
    token = signer.forge_alg_none(_scope(), roles=ROLES, now=NOW)
    with pytest.raises(Unauthorized, match="invalid approval token"):
        _verify(token, signer)


def test_hs256_signed_with_public_key_rejected(signer: TestSigner) -> None:
    token = signer.forge_hs256_with_public_key(_scope(), roles=ROLES, now=NOW)
    with pytest.raises(Unauthorized, match="invalid approval token"):
        _verify(token, signer)


@pytest.mark.parametrize("claim", ["aud", "iss"])
def test_wrong_aud_or_iss(signer: TestSigner, claim: str) -> None:
    overrides: dict[str, Any] = {claim: "someone-else"}
    token = signer.mint(_scope(), roles=ROLES, now=NOW, **overrides)
    with pytest.raises(Unauthorized, match="invalid approval token"):
        _verify(token, signer)


def test_unknown_kid(signer: TestSigner) -> None:
    token = signer.mint_with_kid(_scope(), kid="hl-nope", roles=ROLES)
    with pytest.raises(Unauthorized, match="invalid approval token"):
        _verify(token, signer, now=datetime.now(UTC))


def test_missing_kid(signer: TestSigner) -> None:
    token = signer.mint_with_kid(_scope(), kid=None, roles=ROLES)
    with pytest.raises(Unauthorized, match="invalid approval token"):
        _verify(token, signer, now=datetime.now(UTC))


def test_signature_from_another_key(signer: TestSigner) -> None:
    other = TestSigner(kid=signer.kid)  # same kid, different key material
    token = other.mint(_scope(), roles=ROLES, now=NOW)
    with pytest.raises(Unauthorized, match="invalid approval token"):
        _verify(token, signer)


@pytest.mark.parametrize(
    "changes",
    [{"amount_minor": 1}, {"approver_roles": ["supervisor", "finance"]}, {"entity_id": "SO-X"}],
)
def test_tampered_payload_keeps_signature(signer: TestSigner, changes: dict[str, Any]) -> None:
    token = signer.mint(_scope(), roles=ROLES, now=NOW)
    with pytest.raises(Unauthorized, match="invalid approval token"):
        _verify(signer.tamper(token, **changes), signer)


@pytest.mark.parametrize("garbage", ["", "abc", "a.b", "a.b.c", "....", " "])
def test_malformed_token(signer: TestSigner, garbage: str) -> None:
    with pytest.raises(Unauthorized, match="invalid approval token"):
        _verify(garbage, signer)


@pytest.mark.parametrize("claim", REQUIRED_CLAIMS)
def test_missing_required_claim(signer: TestSigner, claim: str) -> None:
    token = signer.mint(_scope(), roles=ROLES, now=NOW, omit=[claim])
    with pytest.raises(Unauthorized, match="invalid approval token"):
        _verify(token, signer)


@pytest.mark.parametrize("claim", ["ver", "ph"])
@pytest.mark.parametrize("bad", [None, "", "  ", 7, ["7"]], ids=repr)
def test_ver_and_ph_must_be_non_empty_strings(signer: TestSigner, claim: str, bad: Any) -> None:
    token = signer.mint(_scope(), roles=ROLES, now=NOW, **{claim: bad})
    with pytest.raises(Unauthorized, match="invalid approval token"):
        _verify(token, signer)


def test_grant_carries_ver_and_ph_in_its_scope(signer: TestSigner) -> None:
    grant = _verify(signer.mint(_scope(), roles=ROLES, now=NOW), signer)
    assert grant.scope.version == "7" and grant.scope.payload_hash == "ph-abc-123"


@pytest.mark.parametrize("bad_roles", [["root"], ["supervisor", "root"], ["Supervisor"], []])
def test_unknown_or_empty_roles(signer: TestSigner, bad_roles: list[str]) -> None:
    token = signer.mint(_scope(), roles=bad_roles, now=NOW)
    with pytest.raises(Unauthorized, match="invalid approval token"):
        _verify(token, signer)


def test_empty_approver_ids(signer: TestSigner) -> None:
    token = signer.mint(_scope(), roles=ROLES, approver_ids=(), now=NOW)
    with pytest.raises(Unauthorized, match="invalid approval token"):
        _verify(token, signer)


# --- time -----------------------------------------------------------------------------------


def test_expired_beyond_leeway(signer: TestSigner) -> None:
    token = signer.mint(_scope(), roles=ROLES, iat=NOW - timedelta(seconds=700), ttl=600)
    # exp = NOW - 100 s
    with pytest.raises(Unauthorized, match="approval token expired"):
        _verify(token, signer)


def test_expired_within_leeway_accepted(signer: TestSigner) -> None:
    token = signer.mint(_scope(), roles=ROLES, iat=NOW - timedelta(seconds=620), ttl=600)
    # exp = NOW - 20 s, inside the 30 s leeway
    assert _verify(token, signer).jti


def test_not_before_in_future(signer: TestSigner) -> None:
    later = NOW + timedelta(seconds=300)
    token = signer.mint(_scope(), roles=ROLES, iat=NOW, ttl=600, nbf=int(later.timestamp()))
    with pytest.raises(Unauthorized, match="invalid approval token"):
        _verify(token, signer)


def test_lifetime_too_long(signer: TestSigner) -> None:
    token = signer.mint(_scope(), roles=ROLES, iat=NOW, ttl=901)
    with pytest.raises(Unauthorized, match="lifetime too long"):
        _verify(token, signer)


def test_lifetime_exactly_900_accepted(signer: TestSigner) -> None:
    token = signer.mint(_scope(), roles=ROLES, iat=NOW, ttl=900)
    assert _verify(token, signer).jti


# --- scope ----------------------------------------------------------------------------------

_MISMATCHES = [
    pytest.param({"action_type": "issue_refund"}, id="action_type"),
    pytest.param({"entity_type": "res.partner"}, id="entity_type"),
    pytest.param({"entity_id": "SO-2026-99999"}, id="entity_id"),
    pytest.param({"amount": Money(amount_minor=12_501, currency="USD")}, id="amount_minor"),
    pytest.param({"amount": Money(amount_minor=12_500, currency="EUR")}, id="currency"),
    pytest.param({"amount": None}, id="amount_none_vs_set"),
    pytest.param({"ticket_id": "T-9999"}, id="ticket_id"),
    pytest.param({"idempotency_key": "idk-other"}, id="idk"),
    pytest.param({"version": "8"}, id="ver"),
    pytest.param({"payload_hash": "ph-other"}, id="ph"),
]


@pytest.mark.parametrize("expected_over", _MISMATCHES)
def test_scope_mismatch(signer: TestSigner, expected_over: dict[str, Any]) -> None:
    token = signer.mint(_scope(), roles=ROLES, now=NOW)
    with pytest.raises(Unauthorized, match="approval token scope mismatch"):
        _verify(token, signer, _scope(**expected_over))


def test_token_with_amount_but_expected_none(signer: TestSigner) -> None:
    token = signer.mint(_scope(), roles=ROLES, now=NOW)
    with pytest.raises(Unauthorized, match="approval token scope mismatch"):
        _verify(token, signer, _scope(amount=None))


# --- messages never leak ------------------------------------------------------------------


def test_error_messages_never_contain_token(signer: TestSigner) -> None:
    good = signer.mint(_scope(), roles=ROLES, now=NOW)
    bad = [
        signer.tamper(good, amount_minor=1),
        signer.forge_alg_none(_scope(), roles=ROLES, now=NOW),
        signer.mint(_scope(), roles=ROLES, iat=NOW - timedelta(hours=3), ttl=60),
        good,  # scope mismatch below
    ]
    for tok in bad:
        with pytest.raises(Unauthorized) as exc:
            _verify(tok, signer, _scope(ticket_id="T-other") if tok is good else None)
        text = exc.value.message + str(exc.value) + repr(exc.value.details)
        assert tok not in text
        assert tok.split(".")[1] not in text
        assert "SO-2026-01842" not in text


# --- KeySet ---------------------------------------------------------------------------------


def test_two_kids_both_verify(signer: TestSigner) -> None:
    new = TestSigner(kid="hl-test-key-2")
    keys = _tokens().KeySet.from_jwks({"keys": [signer.jwk(), new.jwk()]})
    for s in (signer, new):
        token = s.mint(_scope(), roles=ROLES, now=NOW)
        grant = _tokens().verify_approval_token(token, keys, expected=_scope(), now=NOW)
        assert grant.kid == s.kid


def test_kid_not_in_set_rejected_after_rotation(signer: TestSigner) -> None:
    new = TestSigner(kid="hl-test-key-2")
    keys = _tokens().KeySet.from_jwks({"keys": [new.jwk()]})
    token = signer.mint(_scope(), roles=ROLES, now=NOW)
    with pytest.raises(Unauthorized, match="invalid approval token"):
        _tokens().verify_approval_token(token, keys, expected=_scope(), now=NOW)


def test_from_jwks_file(signer: TestSigner, tmp_path: Any) -> None:
    import json

    path = tmp_path / "keys.json"
    path.write_text(json.dumps(signer.jwks()))
    keys = _tokens().KeySet.from_jwks_file(path)
    token = signer.mint(_scope(), roles=ROLES, now=NOW)
    assert (
        _tokens().verify_approval_token(token, keys, expected=_scope(), now=NOW).kid == signer.kid
    )


@pytest.mark.parametrize(
    "jwk",
    [
        {"kty": "OKP", "crv": "Ed448", "x": "AAAA", "kid": "k", "alg": "EdDSA"},
        {"kty": "RSA", "n": "AQAB", "e": "AQAB", "kid": "k", "alg": "RS256"},
        {"kty": "EC", "crv": "P-256", "x": "AAAA", "y": "AAAA", "kid": "k", "alg": "ES256"},
        {"kty": "oct", "k": "c2VjcmV0", "kid": "k", "alg": "HS256"},
    ],
)
def test_from_jwks_rejects_non_ed25519(jwk: dict[str, Any]) -> None:
    key_set = _tokens().KeySet  # import outside the raises block
    with pytest.raises(Exception) as exc:  # noqa: PT011 - type is the implementer's choice
        key_set.from_jwks({"keys": [jwk]})
    assert not isinstance(exc.value, ImportError | AttributeError)


# --- decode / check_scope split (features/06 replay: jti is checked between them) ----------


def test_decode_then_check_scope_equals_verify(signer: TestSigner) -> None:
    token = signer.mint(_scope(), roles=ROLES, jti="jti-split", iat=NOW)
    grant = _tokens().decode_approval_token(token, signer.keyset(), now=NOW)
    assert grant.jti == "jti-split"
    _tokens().check_scope(grant, _scope())
    assert grant == _verify(token, signer)


def test_decode_does_not_compare_scope(signer: TestSigner) -> None:
    """A token for another idempotency key still decodes, so the server can report a burned
    jti ("token already used") before the scope mismatch."""
    token = signer.mint(_scope(idempotency_key="idk-old"), roles=ROLES, iat=NOW)
    grant = _tokens().decode_approval_token(token, signer.keyset(), now=NOW)
    with pytest.raises(Unauthorized) as exc:
        _tokens().check_scope(grant, _scope(idempotency_key="idk-new"))
    assert "approval token scope mismatch" in str(exc.value)


def test_decode_still_rejects_forgeries_and_expiry(signer: TestSigner) -> None:
    keys = signer.keyset()
    with pytest.raises(Unauthorized, match="invalid approval token"):
        _tokens().decode_approval_token(signer.forge_alg_none(_scope(), roles=ROLES), keys, now=NOW)
    old = signer.mint(_scope(), roles=ROLES, iat=NOW - timedelta(seconds=800), ttl=600)
    with pytest.raises(Unauthorized, match="approval token expired"):
        _tokens().decode_approval_token(old, keys, now=NOW)
