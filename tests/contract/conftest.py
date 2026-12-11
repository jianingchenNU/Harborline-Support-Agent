"""Fixtures for the ErpGateway contract suite: one `gateway` fixture, two adapters."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from fakes.erp_backends import BACKEND_PARAMS, make_fake, make_odoo


@pytest.fixture(params=BACKEND_PARAMS)
async def gateway(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Any]:
    if request.param == "fake":
        erp, _logistics = make_fake(tmp_path)
        yield erp
        return
    erp, _logistics, client = make_odoo()
    try:
        yield erp
    finally:
        await client.aclose()


@pytest.fixture
def fake_gateway(tmp_path: Path) -> Any:
    erp, _logistics = make_fake(tmp_path)
    return erp
