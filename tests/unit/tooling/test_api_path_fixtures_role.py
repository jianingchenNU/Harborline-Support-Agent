"""T-ROLE-2 guard (owner ruling R6, m5b-plan §2.8): the API-path fixtures run the api's queries
as `app_api`, the role compose `api` is deployed with.

`IntakeEnv.open(role="api")` connects through `deployed.checked_url(..., "api", ...)`, so a
connection as any other role fails there. The webhook-only tests (no worker step on the same
transaction) use the `intake_api` fixture; this test pins that they do, and that the api
connection really is `app_api` and has no access to the worker's tables.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from fakes.intake_env import IntakeEnv

TESTS = Path(__file__).resolve().parents[2]
WEBHOOK_FILES = ("integration/test_inbound_webhook.py",)


def test_most_webhook_only_tests_use_the_api_role_fixture() -> None:
    used = 0
    for name in WEBHOOK_FILES:
        tree = ast.parse((TESTS / name).read_text("utf-8"))
        used += sum(
            1
            for fn in ast.walk(tree)
            if isinstance(fn, ast.AsyncFunctionDef)
            and "intake_api" in [a.arg for a in fn.args.args]
        )
    assert used >= 20, f"only {used} webhook tests run on the app_api connection"


async def test_the_api_path_connection_is_app_api_and_cannot_touch_worker_tables() -> None:
    env = await IntakeEnv.open(role="api")
    try:
        assert (await env.conn.execute(text("SELECT current_user"))).scalar() == "app_api"
        for sql in (
            "SELECT 1 FROM app.ticket_run_leases",
            "SELECT 1 FROM app.graph_node_effects",
            "SELECT token FROM app.approval_tokens",
        ):
            with pytest.raises(DBAPIError, match=r"(?i)permission denied"):
                async with env.conn.begin_nested():
                    await env.conn.execute(text(sql))
    finally:
        await env.close()
