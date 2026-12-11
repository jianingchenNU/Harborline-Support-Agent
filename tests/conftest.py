"""Root test configuration: `@live` tests are skipped unless `--live` or RUN_LIVE=1."""

from __future__ import annotations

import os

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--live",
        action="store_true",
        default=False,
        help="run @live tests against real models (needs API keys; nightly)",
    )


def _live_enabled(config: pytest.Config) -> bool:
    return bool(config.getoption("--live")) or os.environ.get("RUN_LIVE") == "1"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if _live_enabled(config):
        return
    skip_live = pytest.mark.skip(reason="live: real-model test; use --live or RUN_LIVE=1")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)
