"""Backends for the ErpGateway contract suite and the shared BDD scenarios (M1.6). Test-only.

`fake`: FakeErpAdapter over a private copy of tests/fixtures/erp (CI, `make check`).
`odoo`: OdooAdapter over a real Json2Client built from `common.config.Settings()`; the
precondition (Odoo restored from the seed dump, tests/fixtures/erp seeded on top) is set up by
`make test-odoo`, never by the tests.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

ERP_FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "erp"

# Both legs of a parametrized fixture: the odoo leg needs the container (marker `odoo`).
BACKEND_PARAMS: list[Any] = ["fake", pytest.param("odoo", marks=pytest.mark.odoo)]


def copy_fixture_dir(dest: Path, *, empty_events: bool = False) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for f in ERP_FIXTURE_DIR.glob("*.jsonl"):
        if empty_events and f.name == "events.jsonl":
            (dest / f.name).write_text("")
        else:
            shutil.copy(f, dest / f.name)
    return dest


def make_fake(tmp_path: Path, *, empty_events: bool = False) -> tuple[Any, Any]:
    from erp_gateway.fake import FakeErpAdapter
    from erp_gateway.tracking import FakeLogisticsGateway

    seed_dir = copy_fixture_dir(tmp_path / "erp", empty_events=empty_events)
    logistics = FakeLogisticsGateway.from_seed_dir(seed_dir)
    return FakeErpAdapter.from_seed_dir(seed_dir, logistics), logistics


def make_odoo(
    *, empty_events: bool = False, logistics_dir: Path | None = None
) -> tuple[Any, Any, Any]:
    """(adapter, logistics, client). Logistics is the in-memory fake (Odoo has no shipments);
    `logistics_dir` loads its shipments/equipment/events from that seed dir (e.g. data/build)
    instead of the small test fixture."""
    from common.config import Settings
    from erp_gateway.json2 import Json2Client
    from erp_gateway.odoo import OdooAdapter
    from erp_gateway.tracking import FakeLogisticsGateway

    settings = Settings()  # pyright: ignore[reportCallIssue]  # required fields come from env
    key = settings.odoo_api_key()
    assert settings.odoo_url, "odoo leg needs ODOO_URL"
    assert key is not None, "odoo leg needs the API key file (make odoo-bootstrap)"
    if logistics_dir is not None:
        logistics = FakeLogisticsGateway.from_seed_dir(logistics_dir)
    elif empty_events:
        logistics = FakeLogisticsGateway()
    else:
        logistics = FakeLogisticsGateway.from_seed_dir(ERP_FIXTURE_DIR)
    client = Json2Client(settings.odoo_url, settings.odoo_db, key)
    return OdooAdapter(client, logistics), logistics, client
