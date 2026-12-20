# ruff: noqa: E501, PT018, F811, F401
"""M5.4b T-MINT-1 and T-SEC-7(e): the token the API mints at the last key, verified with
commerce-mcp's own verifier (`commerce_mcp.tokens`) against the JWKS that
`scripts/approval_keys.py` writes next to the test PEM (a key pair generated in the test).

Owner decisions binding these tests (quoted):
- mandate (2026-12-19): "Signing key readable by the API only; worker/agent can neither mint nor
  approve".
- ruling C: "the approval token is never in a checkpoint (resume value carries only the approval
  id)": the token is stored in `app.approval_tokens` for at most 15 minutes and is not in the
  HTTP response, an event or a decision row.
- plan §3.5: claims = exactly the set commerce-mcp verifies; `ver` = the action's
  `approval_version` (the state the approver saw), `ph` = the `payload_hash` of the APPROVED
  (edited) arguments; one token per R2/R3 action; R1 needs none.
- plan §2.6: validated before the INSERT; "`MintFailed` from None (ValidationError never
  logged)"; HTTP 500 `mint_failed`, nothing committed.
"""

from __future__ import annotations

import importlib
import json
import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from structlog.testing import capture_logs

from common.money import Money
from fakes.m54b_env import (
    Env,
    SigningKeys,
    Spec,
    User,
    claim_facts,
    create_claim,
    credit_note,
    eur,
    money_json,
)
from fakes.m54b_fixtures import env, signing_keys
from policy.actions import payload_hash

pytestmark = pytest.mark.integration
JWT_SHAPE = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+")


def scope_of(action: dict[str, Any], ticket_id: uuid.UUID) -> Any:
    """What commerce-mcp derives from the call: tool, entity, amount, ticket, key, ver, ph."""
    from commerce_mcp.tokens import ApprovalScope

    payload = action["payload"]
    amount = payload.get("amount")
    contact = action["action_type"] == "update_contact"
    return ApprovalScope(
        action_type=action["action_type"],
        entity_type="res.partner" if contact else "sale.order",
        entity_id=payload["contact_id"] if contact else action["so_no"],
        amount=None if amount is None else Money(**amount),
        ticket_id=str(ticket_id),
        idempotency_key=action["idempotency_key"],
        version=action["approval_version"],
        payload_hash=action["payload_hash"],
    )


def claims_of(token: str) -> dict[str, Any]:
    return jwt.decode(token, options={"verify_signature": False})


async def verified_grants(env: Env, req: Any) -> dict[int, Any]:
    """Every minted token verified with commerce-mcp's verifier against the approved action."""
    from commerce_mcp.tokens import verify_approval_token

    approved = (await env.row(req.id))["approved_actions"]
    keyset = env.keys.keyset()
    grants: dict[int, Any] = {}
    for row in await env.tokens(req.id):
        grants[row["action_index"]] = verify_approval_token(
            row["token"],
            keyset,
            expected=scope_of(approved[row["action_index"]], req.ticket_id),
            now=datetime.now(UTC),
        )
    return grants


async def test_t_mint_1_the_token_verifies_with_commerce_mcps_verifier(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    with capture_logs() as events:
        resp = await env.decide(sam, req.id)
    assert resp.status_code == 200, resp.text
    (row,) = await env.tokens(req.id)
    grants = await verified_grants(env, req)  # raises Unauthorized on any mismatch
    grant = grants[0]
    assert grant.apr_id == str(req.id) and grant.kid == env.keys.kid
    assert grant.approver_ids == (str(sam.id),) and grant.approver_roles == {"supervisor"}
    assert grant.expires_at - grant.issued_at == timedelta(seconds=900)
    assert grant.jti == str(row["jti"])
    claims = claims_of(row["token"])
    assert claims["iss"] == "harborline-api" and claims["aud"] == "commerce-mcp"
    assert claims["exp"] - claims["iat"] == 900 and claims["nbf"] == claims["iat"]
    assert abs(claims["iat"] - datetime.now(UTC).timestamp()) < 60
    assert set(claims) == {
        "iss", "aud", "iat", "nbf", "exp", "jti", "apr_id", "ticket_id", "action_type",
        "entity_type", "entity_id", "amount_minor", "currency", "idk", "ver", "ph",
        "approver_ids", "approver_roles",
    }  # fmt: skip
    assert (claims["amount_minor"], claims["currency"]) == (115000, "EUR")
    assert claims["entity_type"] == "sale.order" and claims["entity_id"] == "SO-2026-01842"
    header = jwt.get_unverified_header(row["token"])
    assert (header["alg"], header["kid"]) == ("EdDSA", env.keys.kid)
    assert row["expires_at"] == datetime.fromtimestamp(claims["exp"], UTC)
    assert (
        datetime.now(UTC)
        < row["expires_at"]
        <= datetime.now(UTC) + timedelta(minutes=15, seconds=5)
    )
    # the token is nowhere but the token row
    token = row["token"]
    assert token not in resp.text and not JWT_SHAPE.search(resp.text)
    detail = await env.call(sam, "GET", f"/v1/approvals/{req.id}")
    assert token not in detail.text and not JWT_SHAPE.search(detail.text)
    blob = json.dumps(
        [await env.events(req.ticket_id), await env.decisions(req.id), await env.row(req.id)],
        default=str,
    )
    assert token not in blob and not JWT_SHAPE.search(blob)
    assert token not in repr(events) and not JWT_SHAPE.search(repr(events))
    (ev,) = await env.events(req.ticket_id, "approval.approved")
    assert ev["payload"]["jtis"] == [str(row["jti"])]  # the jti joins with mcp.write_audit


async def test_the_token_is_minted_at_the_last_key_only(env: Env) -> None:
    fei = await env.user(["finance"])
    sam = await env.user(["supervisor"])
    req = await env.request(Spec.refund_2400())
    await env.decide(fei, req.id)
    assert await env.tokens(req.id) == []
    await env.decide(sam, req.id)
    grant = (await verified_grants(env, req))[0]
    assert set(grant.approver_ids) == {str(fei.id), str(sam.id)} and len(grant.approver_ids) == 2
    assert grant.approver_roles == {"finance", "supervisor"}
    assert grant.scope.action_type == "issue_refund"


async def test_r1_actions_get_no_token_and_the_index_is_into_approved_actions(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request(Spec.money(claim_facts(eur("1150.00")), extra_first=[create_claim()]))
    assert (await env.decide(sam, req.id)).status_code == 200
    rows = await env.tokens(req.id)
    assert [r["action_index"] for r in rows] == [1]  # create_claim (R1, index 0) has none
    assert set(await verified_grants(env, req)) == {1}


async def test_ver_is_the_approval_version_the_approver_saw_not_the_expected_version(
    env: Env,
) -> None:
    sam = await env.user(["supervisor"])
    spec = Spec.credit_note_1150()
    spec.actions[0] = credit_note(eur("1150.00"), version="8", approval_version="7")
    req = await env.request(spec)
    assert (await env.decide(sam, req.id)).status_code == 200
    (row,) = await env.tokens(req.id)
    assert claims_of(row["token"])["ver"] == "7"


async def test_an_edited_amount_and_hash_are_what_the_token_binds(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    assert (await env.edit(sam, req, eur("900.00"))).status_code == 200
    (row,) = await env.tokens(req.id)
    claims = claims_of(row["token"])
    edited = (await env.row(req.id))["approved_actions"][0]
    assert (claims["amount_minor"], claims["currency"]) == (90000, "EUR")
    assert (
        claims["ph"]
        == edited["payload_hash"]
        == payload_hash("issue_credit_note", "B-10421", edited["payload"])
    )
    assert claims["ph"] != req.spec.actions[0]["payload_hash"]
    assert claims["idk"] == req.spec.actions[0]["idempotency_key"]
    (await verified_grants(env, req))[0]  # verifies against the EDITED scope


async def test_a_contact_update_binds_the_partner_without_an_amount(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request(Spec.policyless_contact())
    assert (await env.decide(sam, req.id)).status_code == 200
    (row,) = await env.tokens(req.id)
    claims = claims_of(row["token"])
    assert (claims["entity_type"], claims["entity_id"]) == ("res.partner", "C-77")
    assert claims["amount_minor"] is None and claims["currency"] is None
    assert claims["ver"] == "c:0123456789abcdef" and claims["approver_roles"] == ["supervisor"]
    await verified_grants(env, req)


async def test_a_recomputed_wider_approver_set_is_what_the_token_carries(env: Env) -> None:
    """T-API-5 (positive half): the understated row is widened before minting, so the token's
    roles cover the verdict's two keys (commerce-mcp's `approvers_not_covered` check)."""
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    req = await env.request(Spec.money(
        claim_facts(eur("2400.00"), claim_type="overpayment"),
        tool="issue_refund",
        approvers=["supervisor"],
    ))  # fmt: skip
    await env.decide(sam, req.id)
    await env.decide(fei, req.id)
    grant = (await verified_grants(env, req))[0]
    assert grant.approver_roles == {"finance", "supervisor"}


async def test_the_purge_removes_expired_and_closed_token_rows_on_a_request(env: Env) -> None:
    """Plan §2.6: expired rows and rows of a closed request are deleted on every approvals
    request (and by a 60 s lifespan task)."""
    sam = await env.user(["supervisor"])
    expired = await env.request()
    closed = await env.request()
    for r in (expired, closed):
        assert (await env.decide(sam, r.id)).status_code == 200
        assert len(await env.tokens(r.id)) == 1
    await env.owner_sql(
        "UPDATE app.approval_tokens SET expires_at = now() - interval '1 minute' WHERE approval_id = :i",
        i=expired.id,
    )
    await env.owner_sql(
        "INSERT INTO app.approval_request_closures (approval_id, status, reason)"
        " VALUES (:i, 'consumed', 'all_actions_executed')",
        i=closed.id,
    )
    assert (
        await env.call(sam, "GET", "/v1/approvals?status=awaiting_approval&role=supervisor")
    ).status_code == 200
    assert await env.tokens(expired.id) == [] and await env.tokens(closed.id) == []


# --- T-SEC-7(e): a malformed token row never reaches the database or a log ----------------------
SECRET = "SECRETMARKER-" + "x1y2z3" * 5


@pytest.mark.parametrize("failure", ["malformed_token", "raises"])
async def test_t_sec_7e_a_failed_mint_is_500_mint_failed_and_leaks_nothing(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: str,
) -> None:
    """`api.approvals.minting.sign_claims(key, claims, *, kid) -> str` is the one function that
    makes the compact JWT (the hook): a result that is not JWT-shaped is caught by the code check
    before the INSERT, an exception whose text holds the token is replaced by `MintFailed` `from
    None`. Either way: 500, nothing committed, no log, response or chained cause holds it."""
    minting: Any = importlib.import_module("api.approvals.minting")

    def fake(*_a: Any, **_k: Any) -> str:
        if failure == "raises":
            raise RuntimeError(f"signer failed on {SECRET}")
        return SECRET  # not JWT-shaped

    monkeypatch.setattr(minting, "sign_claims", fake)
    sam = await env.user(["supervisor"])
    req = await env.request()
    caplog.set_level(logging.DEBUG)
    with capture_logs() as events:
        resp = await env.decide(sam, req.id)
    assert resp.status_code == 500, resp.text
    assert resp.json()["error"] == "mint_failed"
    assert SECRET not in resp.text + caplog.text + repr(events)
    row = await env.row(req.id)
    assert (row["status"], row["approved_actions"]) == (
        "awaiting_approval",
        None,
    )  # nothing committed
    assert await env.tokens(req.id) == [] and await env.decisions(req.id) == []
    assert env.enqueuer.resumes == []
    assert await env.events(req.ticket_id, "approval.approved") == []
    assert await env.events(req.ticket_id, "approval.decided") == []


def test_mint_failed_exists_and_keeps_no_cause_when_raised_from_none() -> None:
    """Pins the name `MintFailed` (what raises it is covered by the 500 test above): raised
    `from None` it has no cause and its context is suppressed."""
    minting: Any = importlib.import_module("api.approvals.minting")

    def raiser() -> None:
        try:
            raise ValueError(f"input_value={SECRET}")
        except ValueError:
            raise minting.MintFailed("approval token rows could not be stored") from None

    with pytest.raises(minting.MintFailed) as info:
        raiser()
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True
    assert SECRET not in str(info.value)
    assert SECRET not in repr(info.value)
