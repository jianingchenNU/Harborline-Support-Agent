"""The seeded Odoo company is Harborline Trading Co., Ltd., Ningbo (`make test-odoo` only)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from fakes.erp_backends import make_odoo

pytestmark = pytest.mark.odoo


@pytest.fixture
async def odoo_client() -> AsyncIterator[Any]:
    _erp, _logistics, client = make_odoo()
    try:
        yield client
    finally:
        await client.aclose()


async def _name_of(client: Any, model: str, value: Any) -> str:
    """JSON-2 returns many2one as [id, name] or as a bare id depending on the method."""
    if isinstance(value, list | tuple):
        return str(value[1])
    rows = await client.call(model, "read", ids=[value], fields=["display_name"])
    return str(rows[0]["display_name"])


async def test_company_identity_is_harborline_ningbo(odoo_client: Any) -> None:
    rows = await odoo_client.call(
        "res.company",
        "search_read",
        domain=[],
        fields=["name", "street", "street2", "city", "zip", "state_id", "country_id"],
        order="id",
        limit=1,
    )
    assert rows, "integration user cannot read res.company"
    company = rows[0]
    assert company["name"] == "Harborline Trading Co., Ltd."
    assert company["street"] == "188 Jiangnan Road"
    assert company["street2"] == "Yinzhou District"
    assert company["city"] == "Ningbo"
    assert company["zip"] == "315100"
    assert await _name_of(odoo_client, "res.country", company["country_id"]) == "China"
    # Odoo names China's states in Chinese: 浙江省 is Zhejiang.
    # The many2one display name carries the country code: "浙江省 (CN)".
    state = await _name_of(odoo_client, "res.country.state", company["state_id"])
    assert state.startswith("浙江省")
