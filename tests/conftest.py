"""Root test configuration: `@live` tests are skipped unless `--live` or RUN_LIVE=1."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from fakes import db_isolation

# At import, before any other conftest or test module can read a setting: this process runs on its
# own database, never on the dev one, or it stops here.
db_isolation.configure()


def pytest_report_header() -> str:
    return db_isolation.describe()


@pytest.fixture(autouse=True)
def _no_refused_database() -> Any:  # pyright: ignore[reportUnusedFunction]
    """A test that tried to reach a foreign database fails, also when it caught the refusal."""
    before = len(db_isolation.refusals)
    yield
    refused = db_isolation.refusals[before:]
    assert not refused, f"tried to connect to {refused} (tests/fakes/db_isolation.py)"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--live",
        action="store_true",
        default=False,
        help="run @live tests against real models (needs API keys; nightly)",
    )


def _live_enabled(config: pytest.Config) -> bool:
    return bool(config.getoption("--live")) or os.environ.get("RUN_LIVE") == "1"


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    # A scenario tagged `@deterministic @odoo` runs on the Fake in CI and on Odoo in
    # `make test-odoo`. pytest-bdd turns the tags into markers on every parametrized leg, so
    # the Odoo leg would pass the `not (odoo and not deterministic)` filter of `make check`.
    # Drop `deterministic` from the Odoo legs only (the Fake leg keeps it).
    for item in items:
        callspec = getattr(item, "callspec", None)
        if callspec is not None and callspec.params.get("backend") == "odoo":
            item.own_markers = [m for m in item.own_markers if m.name != "deterministic"]
    if _live_enabled(config):
        return
    skip_live = pytest.mark.skip(reason="live: real-model test; use --live or RUN_LIVE=1")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)


# --- ERP gateway fixtures (M1.5): FakeErpAdapter over tests/fixtures/erp, no network ---------
ERP_FIXTURE_DIR = Path(__file__).parent / "fixtures" / "erp"


@pytest.fixture
def erp_seed_dir() -> Path:
    return ERP_FIXTURE_DIR


@pytest.fixture
def logistics(erp_seed_dir: Path) -> Any:
    from erp_gateway.tracking import FakeLogisticsGateway

    return FakeLogisticsGateway.from_seed_dir(erp_seed_dir)


@pytest.fixture
def erp(erp_seed_dir: Path, logistics: Any) -> Any:
    from erp_gateway.fake import FakeErpAdapter

    return FakeErpAdapter.from_seed_dir(erp_seed_dir, logistics)


@pytest.fixture(autouse=True)
def _fresh_settings_cache() -> Any:  # pyright: ignore[reportUnusedFunction]
    """`common.config.get_settings` is an lru_cache: a test that makes code call it (a worker
    start-up hook, an app built without injected settings) must not leave its Settings behind
    for a later test that sets other environment variables (M3.1: the commerce-mcp start-up
    tests saw a cached Settings without MCP_SERVICE_TOKEN)."""
    from common.config import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
