"""features/12_erp_integration.feature: the two `@odoo`-only scenarios and the Odoo leg of the
`@deterministic @odoo` credit-note scenario (`make test-odoo`; steps in tests/bdd/conftest.py).

Precondition (done by `make test-odoo`): Odoo restored from the seed dump with the fixture set
seeded on top. These never run in `make check` (marker `odoo` without `deterministic`).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import pytest
from pytest_bdd import parsers, scenario, then, when

from common.config import Settings
from common.errors import HarborlineError, Unauthorized
from common.money import Money
from erp_gateway.protocol import ErpGateway
from fakes.erp_bank import ensure_partner_bank
from fakes.erp_builders import idem_key

pytestmark = pytest.mark.odoo

FEATURE = "12_erp_integration.feature"
FORBIDDEN_TOOL_NAMES = re.compile(r"bank|iban|user|password|apikey", re.IGNORECASE)


@scenario(FEATURE, "The integration user has least privilege")
def test_integration_user_least_privilege(backend: Any) -> None:
    # `backend` is requested explicitly so conftest's pytest_generate_tests can pick the legs.
    ...


@scenario(FEATURE, "Only the JSON-2 API is used")
def test_only_json2_is_used(backend: Any) -> None:
    # `backend` is requested explicitly so conftest's pytest_generate_tests can pick the legs.
    ...


@scenario(FEATURE, "Credit note is booked in the ERP as a customer refund document")
def test_credit_note_is_booked_in_odoo(backend: Any) -> None:
    # `backend` is requested explicitly so conftest's pytest_generate_tests can pick the leg.
    ...


# --- least privilege ----------------------------------------------------------------------------
@when("the Odoo integration user tries to modify a company bank account record")
def _modify_bank_account(backend: Any, run: Any, ctx: dict[str, Any]) -> None:
    # The record must exist: Odoo answers MissingError for a missing id before any ACL check
    # could be observed. An admin `odoo shell` call creates (once) a real res.partner.bank;
    # the write then runs as the integration user (svc_support_agent) via JSON-2.
    bank_id = ensure_partner_bank(Settings().odoo_db)  # pyright: ignore[reportCallIssue]
    try:
        run(
            backend.client.call(
                "res.partner.bank",
                "write",
                ids=[bank_id],
                vals={"acc_number": "DK0000000000000000"},
            )
        )
    except HarborlineError as exc:
        ctx["error"] = exc


@then("Odoo returns an access error")
def _access_error(ctx: dict[str, Any]) -> None:
    assert isinstance(ctx.get("error"), Unauthorized), ctx.get("error")


@then("commerce-mcp exposes no tool that could attempt it")
def _no_tool() -> None:
    # Until commerce-mcp exists (M2) its tool surface is the ErpGateway Protocol.
    names = [n for n in dir(ErpGateway) if not n.startswith("_")]
    assert names, "ErpGateway Protocol exposes no methods?"
    assert [n for n in names if FORBIDDEN_TOOL_NAMES.search(n)] == []


# --- JSON-2 only --------------------------------------------------------------------------------
@when("the contract suite runs against Odoo")
def _representative_sequence(backend: Any, run: Any) -> None:
    erp = backend.erp

    async def sequence() -> None:
        await erp.get_buyer("B-10421")
        await erp.find_contact_by_email("anna.larsen@nordhavn.example")
        await erp.list_orders("B-10421")
        order = await erp.get_order("B-10421", "NH-4471")
        await erp.get_invoices("B-10421", order.so_no)
        await erp.list_documents("B-10421", order.so_no)
        await erp.get_product("P-100")
        await erp.get_fx_rate("USD", "EUR")
        await erp.update_contact(
            "B-10421", "C-10421-1", phone="+45 5555 0102", idempotency_key=idem_key()
        )
        await erp.create_credit_note(
            "B-10421",
            order.so_no,
            expected_version=order.version,
            amount=Money(amount_minor=100, currency="EUR"),
            reason="json2-only probe",
            idempotency_key=idem_key(),
        )
        await erp.register_document_sent(
            "B-10421",
            order.so_no,
            doc_id=next(d.doc_id for d in await erp.list_documents("B-10421", order.so_no)),
            to_email="anna.larsen@nordhavn.example",
            sent_at=datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
            idempotency_key=idem_key(),
        )

    run(sequence())


@then(parsers.parse('no request is sent to "{a}", "{b}" or "{c}"'))
def _only_json2(backend: Any, a: str, b: str, c: str) -> None:
    paths: list[str] = backend.client.request_paths
    assert paths, "the sequence made no requests"
    assert all(p.startswith("/json/2/") for p in paths), sorted(set(paths))
    assert not [p for p in paths if p.startswith((a, b, c))]
