# ruff: noqa: F811, F401
"""M6.4 demo path: approval tokens minted under the fixed clock (first live demo run, defect 3).

The api and the worker of the demo stack run on 2026-12-08T10:00:00Z while Postgres' `now()` is the
real time. A token minted there lives 900 s on the FIXED clock, so against the database's clock it
is long expired:

- `purge_tokens` (`DELETE ... WHERE expires_at < now()`) deletes it on the next approvals request:
  demo-2 gives several approvals, each decision purges the tokens the earlier ones minted;
- `approval_tokens_ready` (`AND t.expires_at > now()`) never offers it to the worker, so the
  R2 write runs without its token and is refused.

Both must judge expiry by the run's clock. Pinned here: after a decision under a past fixed clock
the earlier request's token row survives the next request's purge, and
`agent.approvals.read_token(factory, approval_id, action_index, *, now)` returns the token while
`now` is inside its life and None after it (expiry still holds).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from fakes.m54b_env import Env, SigningKeys
from fakes.m54b_fixtures import signing_keys

pytestmark = pytest.mark.integration


@pytest.fixture
def demo_now() -> datetime:
    """A fixed clock in the past of the database (the demo's 2026-12-08 against today's now())."""
    return (datetime.now(UTC) - timedelta(days=13)).replace(microsecond=0)


@pytest.fixture
async def past_env(signing_keys: SigningKeys, demo_now: datetime) -> AsyncIterator[Env]:
    e = Env(signing_keys, clock=lambda: demo_now)
    try:
        yield e
    finally:
        await e.close()


async def test_a_token_minted_under_the_fixed_clock_survives_the_next_approvals_request(
    past_env: Env, demo_now: datetime
) -> None:
    sam = await past_env.user(["supervisor"])
    first = await past_env.request()
    second = await past_env.request()
    assert (await past_env.decide(sam, first.id)).status_code == 200
    (row,) = await past_env.tokens(first.id)
    assert row["expires_at"] == demo_now + timedelta(seconds=900), "minted on the run clock"
    assert (await past_env.decide(sam, second.id)).status_code == 200  # purges on the request
    assert len(await past_env.tokens(first.id)) == 1, "demo-2: an earlier approval's token is kept"
    assert len(await past_env.tokens(second.id)) == 1


async def test_the_purge_still_removes_a_token_that_is_expired_on_the_run_clock(
    past_env: Env, demo_now: datetime
) -> None:
    sam = await past_env.user(["supervisor"])
    first = await past_env.request()
    assert (await past_env.decide(sam, first.id)).status_code == 200
    await past_env.owner_sql(
        "UPDATE app.approval_tokens SET expires_at = :x WHERE approval_id = :i",
        x=demo_now - timedelta(minutes=1),
        i=first.id,
    )
    assert (
        await past_env.call(sam, "GET", "/v1/approvals?status=awaiting_approval&role=supervisor")
    ).status_code == 200
    assert await past_env.tokens(first.id) == []


async def test_the_worker_reads_the_token_by_the_run_clock(
    past_env: Env, demo_now: datetime
) -> None:
    from agent import approvals

    read_token: Any = approvals.read_token
    sam = await past_env.user(["supervisor"])
    req = await past_env.request()
    assert (await past_env.decide(sam, req.id)).status_code == 200
    (row,) = await past_env.tokens(req.id)
    factory = async_sessionmaker(past_env.owner, expire_on_commit=False)
    inside = await read_token(factory, req.id, 0, now=demo_now + timedelta(seconds=60))
    assert inside == row["token"], "inside its 900 s on the run clock: ready"
    after = await read_token(factory, req.id, 0, now=demo_now + timedelta(seconds=901))
    assert after is None, "expiry still holds, judged by the run clock"
