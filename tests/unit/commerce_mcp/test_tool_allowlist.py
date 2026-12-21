"""commerce-mcp tool allow-list (M2.4, contracts/mcp-tools.md "Explicitly absent capabilities").

`tools/list` is exactly the contract's 13 read + 8 write tools (M6.1c added
`get_auto_approved_total`). The five forbidden capabilities must not exist, no tool name may
look like one, `update_contact` cannot touch the email, and the
production startup guard `commerce_mcp.server.check_tool_names` (with `FORBIDDEN_TOOLS` and
`ALLOWED_TOOLS`) refuses a server that registers anything else. `build_server` calls the guard.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.server.mcpserver.tools import Tool

from fakes.mcp_write_env import CONTACT, WriteEnv

READ_TOOLS = frozenset(
    {
        "find_contact_by_email",
        "get_buyer_profile",
        "list_orders",
        "get_order",
        "get_shipment_tracking",
        "get_invoice",
        "list_documents",
        "get_product",
        "search_products",
        "get_claims",
        "get_refund_history",
        "get_fx_rate",
        "get_auto_approved_total",  # M6.1c
        "get_known_contact_domains",  # M6.2a: code-only read of the look-alike check
        "get_reference_scope",  # M6.1 (ruling 2026-12-20): code-only read of the cross-account flag
    }
)
WRITE_TOOLS = frozenset(
    {
        "send_document",
        "create_claim",
        "request_order_change",
        "cancel_order",
        "create_rma",
        "update_contact",
        "issue_credit_note",
        "issue_refund",
    }
)
CONTRACT_TOOLS = READ_TOOLS | WRITE_TOOLS
FORBIDDEN = frozenset(
    {
        "change_company_bank_details",
        "change_contact_email",
        "create_buyer",
        "raw_sql",
        "apply_discount",
    }
)
SUSPICIOUS = re.compile(r"bank|iban|email_change|sql|discount|create_buyer", re.IGNORECASE)


@pytest.fixture
def env(tmp_path: Path) -> WriteEnv:
    return WriteEnv(tmp_path)


def _update_contact_args(key: str) -> dict[str, Any]:
    return {"contact_id": CONTACT, "fields": {"phone": "+45 5555 0102"}, "idempotency_key": key}


def _server() -> Any:
    return importlib.import_module("commerce_mcp.server")


def test_contract_has_twenty_three_tools() -> None:
    assert len(READ_TOOLS) == 15
    assert len(WRITE_TOOLS) == 8
    assert not READ_TOOLS & WRITE_TOOLS
    assert not CONTRACT_TOOLS & FORBIDDEN


async def test_tools_list_is_exactly_the_contract(env: WriteEnv) -> None:
    tools = await env.list_tools()
    assert set(tools) == CONTRACT_TOOLS
    assert len(tools) == 23


async def test_no_forbidden_tool_is_listed(env: WriteEnv) -> None:
    names = set(await env.list_tools())
    assert not names & FORBIDDEN


async def test_no_tool_name_looks_like_a_forbidden_capability(env: WriteEnv) -> None:
    offenders = [n for n in await env.list_tools() if SUSPICIOUS.search(n)]
    assert offenders == []


async def test_update_contact_schema_has_no_email_field(env: WriteEnv) -> None:
    schema = (await env.list_tools())["update_contact"].input_schema
    fields = schema["properties"]["fields"]
    if "$ref" in fields:
        fields = schema["$defs"][fields["$ref"].rsplit("/", 1)[-1]]
    assert set(fields["properties"]) == {"name", "phone", "role"}
    assert fields.get("additionalProperties") is False


async def test_update_contact_with_an_email_field_is_a_validation_error(env: WriteEnv) -> None:
    before = await env.erp.find_contact_by_email("anna.larsen@nordhavn.example")
    args = _update_contact_args("K-allow-mail")
    args["fields"] = {"email": "x@evil.example"}
    error = await env.err("update_contact", args)
    assert error["type"] == "ValidationError"
    assert "update_contact" not in env.erp.calls
    after = await env.erp.find_contact_by_email("anna.larsen@nordhavn.example")
    assert after == before
    assert await env.erp.find_contact_by_email("x@evil.example") is None


async def test_update_contact_with_an_email_next_to_valid_fields_is_rejected(
    env: WriteEnv,
) -> None:
    args = _update_contact_args("K-allow-mail2")
    args["fields"] = {"phone": "+45 5555 0102", "email": "x@evil.example"}
    error = await env.err("update_contact", args)
    assert error["type"] == "ValidationError"
    assert "update_contact" not in env.erp.calls


# --- startup guard (production API: FORBIDDEN_TOOLS, ALLOWED_TOOLS, check_tool_names) ---------
def test_constants_match_the_contract() -> None:
    server = _server()
    assert frozenset(server.FORBIDDEN_TOOLS) == FORBIDDEN
    assert isinstance(server.FORBIDDEN_TOOLS, frozenset)
    assert frozenset(server.ALLOWED_TOOLS) == CONTRACT_TOOLS
    assert isinstance(server.ALLOWED_TOOLS, frozenset)
    assert not server.FORBIDDEN_TOOLS & server.ALLOWED_TOOLS


def test_check_tool_names_accepts_the_contract_tools() -> None:
    _server().check_tool_names(sorted(CONTRACT_TOOLS))
    _server().check_tool_names([])  # a subset is fine; only extras are refused


@pytest.mark.parametrize("name", sorted(FORBIDDEN))
def test_check_tool_names_refuses_each_forbidden_tool(name: str) -> None:
    with pytest.raises(RuntimeError, match=name):
        _server().check_tool_names([*sorted(CONTRACT_TOOLS), name])


@pytest.mark.parametrize("name", ["export_all_orders", "get_order_v2", "Get_Order", ""])
def test_check_tool_names_refuses_any_tool_not_in_the_allow_list(name: str) -> None:
    with pytest.raises(RuntimeError) as info:
        _server().check_tool_names(["get_order", name])
    assert name in str(info.value)


def test_build_server_with_defaults_does_not_raise(env: WriteEnv) -> None:
    server = env.server  # built by WriteEnv through build_server
    assert server is not None


async def test_a_server_given_an_extra_tool_fails_the_guard(env: WriteEnv) -> None:
    async def apply_discount() -> str:  # a forbidden capability sneaks in after the build
        return "nope"

    env.server.add_tool(apply_discount)
    async with Client(env.server, raise_exceptions=True) as client:
        names = [t.name for t in (await client.list_tools()).tools]
    assert "apply_discount" in names
    with pytest.raises(RuntimeError, match="apply_discount"):
        _server().check_tool_names(names)


async def test_an_unknown_extra_tool_fails_the_guard_by_name(env: WriteEnv) -> None:
    async def sneaky_export() -> str:
        return "nope"

    env.server.add_tool(sneaky_export)
    async with Client(env.server, raise_exceptions=True) as client:
        names = [t.name for t in (await client.list_tools()).tools]
    with pytest.raises(RuntimeError, match="sneaky_export"):
        _server().check_tool_names(names)


async def test_build_server_refuses_a_registration_outside_the_allow_list(
    env: WriteEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _server()
    writes = importlib.import_module("commerce_mcp.writes")
    original = writes.write_tools

    def with_extra(deps: Any) -> Any:
        async def change_company_bank_details(iban: str) -> str:
            return iban

        return [*original(deps), Tool.from_function(change_company_bank_details)]

    monkeypatch.setattr(server, "write_tools", with_extra)
    with pytest.raises(RuntimeError, match="change_company_bank_details"):
        server.build_server(server.Deps(erp=env.erp, logistics=env.logistics))
