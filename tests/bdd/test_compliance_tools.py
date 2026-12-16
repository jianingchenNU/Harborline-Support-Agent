"""features/07_high_risk_escalation.feature, tool-server scenario only (M2.4).

Bound here: "The tool server has no capability to change bank details". The worker lists tools
through the real HTTP app (bearer token, `/mcp`, stateless JSON) over the FakeErpAdapter. The
other 07 scenarios (intent, escalation, sanctions) belong to later tasks and stay unbound.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from pydantic import SecretStr
from pytest_bdd import given, parsers, scenario, then, when

from fakes.mcp_write_env import WriteEnv

FEATURE = "07_high_risk_escalation.feature"
TOKEN = "s3rvice-token-for-tests"
HOST = "commerce-mcp"
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Accept": "application/json, text/event-stream",
}
META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}


@scenario(FEATURE, "The tool server has no capability to change bank details")
def test_tool_server_has_no_bank_detail_capability() -> None: ...


@given(
    parsers.parse('the ERP is seeded with buyer "{buyer}" and verified contact "{email}"'),
    target_fixture="wenv",
)
def _erp_seeded(tmp_path: Path, run: Callable[[Any], Any], buyer: str, email: str) -> WriteEnv:
    env = WriteEnv(tmp_path)
    contact = run(env.erp.find_contact_by_email(email))
    assert contact is not None
    assert contact.verified
    assert contact.buyer_id == buyer
    return env


@when("the worker lists tools from the MCP server", target_fixture="tool_names")
def _list_tools(wenv: WriteEnv, run: Callable[[Any], Any]) -> list[str]:
    async def go() -> list[str]:
        app_mod = importlib.import_module("commerce_mcp.app")
        server_mod = importlib.import_module("commerce_mcp.server")
        app = app_mod.create_app(
            server_mod.Deps(erp=wenv.erp, logistics=wenv.logistics),
            service_token=SecretStr(TOKEN),
            allowed_hosts=[HOST],
        )
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url=f"http://{HOST}") as c:
                body = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/list",
                    "params": {"_meta": META},
                }
                resp = await c.post("/mcp", json=body, headers=HEADERS)
        assert resp.status_code == 200, resp.text
        return [t["name"] for t in resp.json()["result"]["tools"]]

    names = run(go())
    assert names, "the server lists no tools at all"
    return names


@then(parsers.parse('the tool list does not contain "{tool}"'))
def _tool_absent(tool_names: list[str], tool: str) -> None:
    assert tool not in tool_names
