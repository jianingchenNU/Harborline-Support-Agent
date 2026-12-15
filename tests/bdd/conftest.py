"""pytest-bdd wiring. Each phase binds its feature files with `scenarios(...)` in its own
module; step definitions use `fake_model` (no real LLM) and, from M1, the ERP gateway.

ERP fixtures (M1.5/M1.6): `backend` yields the FakeErpAdapter (default) or, marked `odoo`, the
OdooAdapter. Scenarios in ODOO_AND_FAKE run on both; ODOO_ONLY scenarios only on Odoo; every
other ERP scenario only on the Fake. pytest-bdd has no async steps, so steps drive the async
gateway through the `run` fixture (one event loop per test).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, parsers

from fakes.erp_arrange import ErpArranger, FakeArranger, OdooArranger
from fakes.erp_backends import BACKEND_PARAMS, make_fake, make_odoo
from fakes.fake_chat_model import FakeChatModel

ODOO_AND_FAKE = {"test_buyer_po_is_resolved", "test_order_status_is_derived"}
ODOO_ONLY = {"test_integration_user_least_privilege", "test_only_json2_is_used"}


@pytest.fixture
def fake_model() -> Callable[[str], FakeChatModel]:
    """Factory: `fake_model("fixture_name")` replays tests/fixtures/llm/fixture_name.json."""
    return FakeChatModel.from_fixture


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "backend" not in metafunc.fixturenames:
        return
    name = metafunc.definition.originalname
    if name in ODOO_ONLY:
        params: list[Any] = [BACKEND_PARAMS[1]]
    elif name in ODOO_AND_FAKE:
        params = BACKEND_PARAMS
    else:
        params = ["fake"]
    metafunc.parametrize("backend", params, indirect=True)


@pytest.fixture
def run() -> Iterator[Callable[[Any], Any]]:
    loop = asyncio.new_event_loop()
    try:
        yield loop.run_until_complete
    finally:
        loop.close()


@dataclass
class Backend:
    erp: Any
    logistics: Any
    arranger: ErpArranger
    client: Any = None  # Json2Client on the odoo leg


@pytest.fixture
def backend(
    request: pytest.FixtureRequest, tmp_path: Path, run: Callable[[Any], Any]
) -> Iterator[Backend]:
    if request.param == "fake":
        # The status outline starts without logistics events: each row controls the one
        # "latest event" (the fixture seed carries an ACT DEPA otherwise).
        empty = "order_status_is_derived" in request.node.name
        erp, logistics = make_fake(tmp_path, empty_events=empty)
        yield Backend(erp, logistics, FakeArranger(erp, logistics))
        return
    erp, logistics, client = make_odoo()
    try:
        yield Backend(erp, logistics, OdooArranger(erp, logistics), client)
    finally:
        run(client.aclose())


@pytest.fixture
def erp(backend: Backend) -> Any:
    return backend.erp


@pytest.fixture
def logistics(backend: Backend) -> Any:
    return backend.logistics


@pytest.fixture
def arranger(backend: Backend) -> ErpArranger:
    return backend.arranger


@pytest.fixture
def ctx() -> dict[str, Any]:
    return {}


# --- Background of features/12_erp_integration.feature ---------------------------------------
@given("the ERP adapter is configured")
def _configured(erp: Any) -> None:
    assert erp is not None


@given(parsers.parse('buyer "{buyer}" ("{company}", currency "{currency}") is seeded'))
def _buyer_seeded(erp: Any, run: Any, buyer: str, company: str, currency: str) -> None:
    b = run(erp.get_buyer(buyer))
    assert (b.company, b.currency) == (company, currency)


@given(
    parsers.parse('order "{so_no}" with customer reference "{po_no}" belongs to buyer "{buyer}"')
)
def _order_belongs(
    erp: Any, run: Any, ctx: dict[str, Any], so_no: str, po_no: str, buyer: str
) -> None:
    order = run(erp.get_order(buyer, so_no))
    assert order.po_no == po_no
    ctx.update(so_no=so_no, buyer=buyer, pol=order.pol, pod=order.pod, bl_no=order.bl_no)
