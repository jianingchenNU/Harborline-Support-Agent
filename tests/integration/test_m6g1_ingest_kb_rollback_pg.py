"""M6 gate round 1, finding F10: `fakes.m61_env.ingest_kb` runs `DELETE FROM app.kb_documents`
inside the env's rolled-back transaction. Pinned: nothing outside that transaction can commit it.
The committed `kb_documents` and `kb_chunks` rows (their ids) are the same before an `ingest_kb`
test, while it runs (seen from another connection), and after the env is closed. Read-only on
the dev database apart from the env's own transaction; no row is deleted for real."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from fakes.intake_env import IntakeEnv
from fakes.m54a_pg import owner_engine
from fakes.m61_env import ingest_kb

pytestmark = pytest.mark.integration


async def committed_ids() -> tuple[list[str], list[str]]:
    engine = owner_engine()
    try:
        async with engine.connect() as c:
            docs = (
                (await c.execute(text("SELECT id::text FROM app.kb_documents ORDER BY id")))
                .scalars()
                .all()
            )
            chunks = (
                (await c.execute(text("SELECT id::text FROM app.kb_chunks ORDER BY id")))
                .scalars()
                .all()
            )
    finally:
        await engine.dispose()
    return list(docs), list(chunks)


async def test_the_committed_kb_rows_are_the_same_before_during_and_after_an_ingest_kb_test() -> (
    None
):
    before = await committed_ids()
    env = await IntakeEnv.open()
    try:
        await ingest_kb(env)
        async with env.factory() as s:
            inside = (await s.execute(text("SELECT count(*) FROM app.kb_documents"))).scalar_one()
        assert inside > 0, "the corpus was ingested inside the env's transaction"
        assert await committed_ids() == before, "another connection sees the committed rows only"
    finally:
        await env.close()
    assert await committed_ids() == before, "the rollback left the committed rows as they were"


async def test_ingest_kb_twice_in_one_env_still_commits_nothing() -> None:
    before = await committed_ids()
    env = await IntakeEnv.open()
    try:
        await ingest_kb(env)
        await ingest_kb(env)
    finally:
        await env.close()
    assert await committed_ids() == before
