# ruff: noqa: PT018
"""M6 gate round 3: a failing assertion never prints a connection string or a token.

Test helpers that hold a credential keep it out of `repr()` and `str()` (and so out of pytest's
assertion messages). Made-up values only.
"""

from __future__ import annotations

import uuid

from fakes.m54b_env import User
from fakes.migration_db import MigrationDb, url_of

FAKE = "pw-NOT-A-REAL-PASSWORD-7f3a91"


def test_the_migration_db_repr_and_str_hold_no_password_or_url() -> None:
    url, dsn = url_of(f"postgresql+psycopg://app:{FAKE}@db.example:5432/harborline")
    assert FAKE in url and FAKE in dsn, "the helper still has what it needs to connect"
    db = MigrationDb(url=url, dsn=dsn)
    for shown in (repr(db), str(db), f"{db}", f"{db!r}", repr([db]), repr({"db": db})):
        assert FAKE not in shown
        assert "postgresql" not in shown and "db.example" not in shown


def test_a_user_repr_holds_no_token() -> None:
    u = User(id=uuid.uuid4(), token=FAKE, pat_id=uuid.uuid4(), roles=["supervisor"])
    assert FAKE not in repr(u) and FAKE not in str(u) and FAKE not in repr([u])
