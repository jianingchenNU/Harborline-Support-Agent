from pathlib import Path

import pytest
from sqlalchemy import text

from common.config import Settings
from common.db import create_engine, make_session_factory
from fakes import deployed

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]


async def test_db_roundtrip() -> None:
    settings = Settings(_env_file=REPO_ROOT / ".env")  # pyright: ignore[reportCallIssue]
    engine = create_engine(deployed.checked_url(settings.database_url, "owner", "DATABASE_URL"))
    try:
        factory = make_session_factory(engine)
        async with factory() as session:
            assert (await session.execute(text("SELECT 1"))).scalar_one() == 1
            tz = (await session.execute(text("SHOW TimeZone"))).scalar_one()
            assert tz == "UTC"
            ext = (
                await session.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
            ).scalar_one_or_none()
            assert ext == 1
    finally:
        await engine.dispose()
