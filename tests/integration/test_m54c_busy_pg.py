# ruff: noqa: PT018
"""M5.4c (m5b-plan §4.4 "`busy` is commerce-mcp's retryable lock-wait Conflict", S-R2-1): the
entity-lock wait that expires is a retryable `Conflict` with the typed `details.code == "busy"`;
the existing details (`entity_type`, `entity_id`) stay and nothing is written. Postgres store as
role `mcp_app` (deployed.checked_url), the lock held through a second store, as
`test_mcp_store_pg.py` does."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from common.config import Settings
from common.db import create_engine
from fakes import deployed
from fakes.mcp_write_env import SO, WriteEnv, eur

pytestmark = pytest.mark.integration


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    secret = Settings().mcp_database_url  # pyright: ignore[reportCallIssue]
    if secret is None:
        pytest.fail("MCP_DATABASE_URL is not configured (.env; run `make up`, `make migrate`)")
    eng = create_engine(deployed.checked_url(secret, "commerce-mcp", "MCP_DATABASE_URL"))
    try:
        yield eng
    finally:
        await eng.dispose()


async def test_an_expired_lock_wait_is_busy_with_a_typed_code(
    engine: AsyncEngine, tmp_path: Any
) -> None:
    from commerce_mcp.store import PgMcpStore

    buyer = f"B-M54C{uuid.uuid4().hex[:8]}"
    env = WriteEnv(tmp_path, store=PgMcpStore(engine, lock_wait=0.3), buyer=buyer)
    holder = PgMcpStore(engine)
    key, jti = f"BUSY-{uuid.uuid4().hex[:10]}", f"j-{uuid.uuid4().hex[:10]}"
    claim = await env.claim_for(SO, eur("96.00"))
    token = env.token("issue_credit_note", key, amount=eur("96.00"), claim_id=claim, jti=jti)
    args = await env.credit_args(key, eur("96.00"), claim_id=claim, token=token)

    async with holder.entity_lock("sale.order", SO):
        error = await env.err("issue_credit_note", args)
    assert error["type"] == "Conflict" and error["retryable"] is True
    assert error["details"]["code"] == "busy"
    assert error["details"]["entity_type"] == "sale.order"  # the existing details stay
    assert error["details"]["entity_id"] == SO
    assert "busy" in error["message"]  # no message text change
    assert token not in str(error)
    assert not await env.store.is_jti_used(jti)  # nothing was written, the token is unspent
