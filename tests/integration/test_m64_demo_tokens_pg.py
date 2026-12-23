# ruff: noqa: F811, F401, E501
"""M6.4 demo path: approval tokens under the fixed clock (owner ruling, first live demo run).

The api and the worker of the demo stack run on 2026-12-08T10:00:00Z while Postgres' `now()` is
the real time. The view `approval_tokens_ready`, `purge_tokens` and `read_token` do NOT change
(their `now()` is a database guard). Instead `mint_tokens(..., wall_clock=None)`:

- None (production): the row's `expires_at` equals the JWT `exp`, exactly as test_m54b_mint_pg;
- given: the row's `expires_at` = `wall_clock()` + (exp - iat); the JWT claims stay on the run
  clock (commerce-mcp validates them there). `api.app.create_app` passes the real clock only when
  `settings.fixed_now` is set.
"""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from fakes.intake_env import make_settings
from fakes.m54b_env import Env, SigningKeys
from fakes.m54b_fixtures import signing_keys

pytestmark = pytest.mark.integration


@pytest.fixture
def demo_now() -> datetime:
    """A run clock in the past of the database (the demo's 2026-12-08 against today's now())."""
    return (datetime.now(UTC) - timedelta(days=13)).replace(microsecond=0)


@pytest.fixture
async def demo_env(signing_keys: SigningKeys, demo_now: datetime) -> AsyncIterator[Env]:
    """The api as the demo stack runs it: HARBORLINE_FIXED_NOW set; `make_settings` takes replay
    models and the fake ERP from the deployed table (the fixed clock is accepted only with them)."""
    settings = make_settings(
        approval_signing_key_file=signing_keys.pem,
        HARBORLINE_FIXED_NOW=demo_now.isoformat(),
    )
    assert settings.fixed_now == demo_now, "the alias HARBORLINE_FIXED_NOW is the only name"
    e = Env(signing_keys, settings=settings, clock=lambda: demo_now)
    try:
        yield e
    finally:
        await e.close()


@pytest.fixture
async def past_env(signing_keys: SigningKeys, demo_now: datetime) -> AsyncIterator[Env]:
    """A run clock in the past but NO fixed-clock setting: production wiring."""
    e = Env(signing_keys, clock=lambda: demo_now)
    try:
        yield e
    finally:
        await e.close()


def claims_of(token: str) -> dict[str, Any]:
    return jwt.decode(token, options={"verify_signature": False})


def reader(env: Env) -> Callable[[Any, int], Any]:
    from agent.approvals import read_token

    factory = async_sessionmaker(env.owner, expire_on_commit=False)
    return lambda approval_id, index: read_token(factory, approval_id, index)


def test_mint_tokens_takes_an_optional_wall_clock() -> None:
    from api.approvals import minting

    parameter = inspect.signature(minting.mint_tokens).parameters.get("wall_clock")
    assert parameter is not None, "mint_tokens(..., wall_clock=None)"
    assert parameter.default is None
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY


# --- (1) a wall clock given: the demo's tokens live in real time ------------------------------------
async def test_a_token_minted_under_the_fixed_clock_survives_the_next_decisions_purge(
    demo_env: Env, demo_now: datetime
) -> None:
    sam = await demo_env.user(["supervisor"])
    first = await demo_env.request()
    second = await demo_env.request()
    assert (await demo_env.decide(sam, first.id)).status_code == 200
    (row,) = await demo_env.tokens(first.id)
    claims = claims_of(row["token"])
    assert claims["iat"] == int(demo_now.timestamp()), "the JWT claims stay on the run clock"
    assert claims["exp"] - claims["iat"] == 900
    real = datetime.now(UTC)
    assert real < row["expires_at"] <= real + timedelta(seconds=900 + 30), "the row: wall + 900 s"
    assert (
        await demo_env.decide(sam, second.id)
    ).status_code == 200  # the purge of demo-2's 2nd approval
    assert len(await demo_env.tokens(first.id)) == 1, "an earlier approval's token is kept"
    assert len(await demo_env.tokens(second.id)) == 1


async def test_the_worker_reads_a_token_minted_under_the_fixed_clock_through_the_unchanged_view(
    demo_env: Env,
) -> None:
    sam = await demo_env.user(["supervisor"])
    req = await demo_env.request()
    assert (await demo_env.decide(sam, req.id)).status_code == 200
    (row,) = await demo_env.tokens(req.id)
    assert await reader(demo_env)(req.id, 0) == row["token"]


# --- (3) a row past its wall-clock expiry is still hidden and purged ------------------------------------
async def test_a_row_past_its_wall_clock_expiry_is_hidden_and_purged(demo_env: Env) -> None:
    sam = await demo_env.user(["supervisor"])
    req = await demo_env.request()
    assert (await demo_env.decide(sam, req.id)).status_code == 200
    await demo_env.owner_sql(
        "UPDATE app.approval_tokens SET expires_at = now() - interval '1 minute'"
        " WHERE approval_id = :i",
        i=req.id,
    )
    assert await reader(demo_env)(req.id, 0) is None, "the view still hides an expired row"
    assert (
        await demo_env.call(sam, "GET", "/v1/approvals?status=awaiting_approval&role=supervisor")
    ).status_code == 200
    assert await demo_env.tokens(req.id) == [], "and the purge still deletes it"


# --- (2) no wall clock (production): the row equals the JWT exp ---------------------------------------
async def test_without_a_wall_clock_the_row_expires_when_the_jwt_does(
    past_env: Env, demo_now: datetime
) -> None:
    sam = await past_env.user(["supervisor"])
    req = await past_env.request()
    assert (await past_env.decide(sam, req.id)).status_code == 200
    (row,) = await past_env.tokens(req.id)
    claims = claims_of(row["token"])
    assert row["expires_at"] == datetime.fromtimestamp(claims["exp"], UTC)
    assert row["expires_at"] == demo_now + timedelta(seconds=900)
    assert row["created_at"] == demo_now
