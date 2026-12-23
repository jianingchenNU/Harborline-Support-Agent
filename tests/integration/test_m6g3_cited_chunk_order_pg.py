"""M6 gate round 3: the order of the cited KB chunks the output guard reads does not depend on
the query plan.

`guard_output` reads the cited chunks with the statement `_CHUNKS` and builds the guard request
from them in the order the rows come back. Without an ORDER BY that order is the planner's, so a
rolled-back ingest (different statistics, dead tuples) changes the request and the kb-e2e replay
misses its cassettes. This test reads the same ids inside the env's rolled-back transaction with
different planner settings and requires the same row order every time. It does not say which
order: the recordings decide that.

Own data only: the KB is ingested inside the env's rolled-back transaction; nothing is left behind.
"""

from __future__ import annotations

import itertools
import random

import pytest
from sqlalchemy import text

from agent.nodes.guard_output import _CHUNKS
from fakes.intake_env import IntakeEnv
from fakes.m61_env import ingest_kb

pytestmark = pytest.mark.integration

SETTINGS = [
    "enable_hashjoin",
    "enable_nestloop",
    "enable_mergejoin",
    "enable_seqscan",
    "enable_indexscan",
    "enable_bitmapscan",
]


async def order_under(env: IntakeEnv, ids: list[str], off: tuple[str, ...]) -> list[str]:
    async with env.factory() as s:
        for name in SETTINGS:
            await s.execute(
                text("SELECT set_config(:n, :v, true)"),
                {"n": name, "v": "off" if name in off else "on"},
            )
        rows = (await s.execute(_CHUNKS, {"ids": ids})).all()
        for name in SETTINGS:
            await s.execute(text("SELECT set_config(:n, 'on', true)"), {"n": name})
        return [str(r[0]) for r in rows]


async def test_the_cited_chunks_come_back_in_one_order_whatever_the_plan(intake: IntakeEnv) -> None:
    await ingest_kb(intake)
    async with intake.factory() as s:
        all_ids = [
            str(r[0]) for r in (await s.execute(text("SELECT chunk_id FROM app.kb_chunks"))).all()
        ]
    assert len(all_ids) >= 20, "the real corpus is ingested"
    rng = random.Random(6103)  # noqa: S311
    plans = [
        (),
        *itertools.chain.from_iterable(itertools.combinations(SETTINGS, k) for k in (1, 2)),
    ]
    for trial in range(4):
        ids = rng.sample(all_ids, k=min(len(all_ids), 3 + trial * 7))
        seen = {tuple(await order_under(intake, ids, off)) for off in plans}
        assert len({frozenset(o) for o in seen}) == 1, "the same chunks every time"
        assert len(seen) == 1, f"{len(seen)} different row orders for {len(ids)} cited chunks"


async def test_the_order_does_not_depend_on_the_order_of_the_cited_ids(intake: IntakeEnv) -> None:
    await ingest_kb(intake)
    async with intake.factory() as s:
        all_ids = [
            str(r[0]) for r in (await s.execute(text("SELECT chunk_id FROM app.kb_chunks"))).all()
        ]
    ids = random.Random(11).sample(all_ids, k=min(len(all_ids), 12))  # noqa: S311
    a = await order_under(intake, ids, ())
    b = await order_under(intake, list(reversed(ids)), ())
    c = await order_under(intake, ids, ("enable_hashjoin", "enable_seqscan"))
    assert a == b == c
