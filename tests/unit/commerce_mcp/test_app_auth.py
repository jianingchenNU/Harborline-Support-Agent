"""commerce-mcp ASGI app (M2.1): bearer service token on /mcp, open /healthz, Host allow-list.

`create_app(deps, *, service_token: SecretStr, allowed_hosts: list[str]) -> Starlette` serves
the stateless MCP endpoint at `/mcp` (JSON responses). The SDK needs its session manager
running, so requests are made inside `app.router.lifespan_context(app)`. Semantics of the tools
are covered in test_read_tools.py; here only transport + auth.
"""

from __future__ import annotations

import importlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from fakes.erp_backends import make_fake

TOKEN = "s3rvice-token-for-tests"
HOST = "commerce-mcp"
ACCEPT = {"Accept": "application/json, text/event-stream"}
META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}


def _rpc(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    p = dict(params or {})
    p["_meta"] = {**META, **p.get("_meta", {})}
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": p}


@pytest.fixture
async def client(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    server_mod = importlib.import_module("commerce_mcp.server")
    app_mod = importlib.import_module("commerce_mcp.app")
    erp, logistics = make_fake(tmp_path)
    app = app_mod.create_app(
        server_mod.Deps(erp=erp, logistics=logistics),
        service_token=SecretStr(TOKEN),
        allowed_hosts=[HOST],
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=f"http://{HOST}") as c:
            yield c


def _auth(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", **ACCEPT}


async def test_healthz_needs_no_auth(client: httpx.AsyncClient) -> None:
    resp = await client.get("/healthz")
    assert resp.status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        ACCEPT,
        {**ACCEPT, "Authorization": "Bearer wrong-token"},
        {**ACCEPT, "Authorization": f"Basic {TOKEN}"},
        {**ACCEPT, "Authorization": "Bearer "},
        {**ACCEPT, "Authorization": TOKEN},
    ],
    ids=["none", "wrong", "wrong-scheme", "empty", "no-scheme"],
)
async def test_mcp_rejects_missing_or_wrong_bearer(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    resp = await client.post("/mcp", json=_rpc("tools/list"), headers=headers)
    assert resp.status_code == 401
    assert TOKEN not in resp.text


async def test_mcp_tools_list_with_valid_bearer(client: httpx.AsyncClient) -> None:
    resp = await client.post("/mcp", json=_rpc("tools/list"), headers=_auth())
    assert resp.status_code == 200
    names = {t["name"] for t in resp.json()["result"]["tools"]}
    assert {"get_order", "find_contact_by_email", "get_shipment_tracking"} <= names


async def test_mcp_tools_call_over_http_carries_acting_buyer_meta(
    client: httpx.AsyncClient,
) -> None:
    body = _rpc(
        "tools/call",
        {
            "name": "get_order",
            "arguments": {"ref": "SO-2026-01842"},
            "_meta": {"acting_buyer_id": "B-10421"},
        },
    )
    resp = await client.post("/mcp", json=body, headers=_auth())
    assert resp.status_code == 200
    result = resp.json()["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["so_no"] == "SO-2026-01842"

    foreign = _rpc(
        "tools/call",
        {
            "name": "get_order",
            "arguments": {"ref": "SO-2026-02001"},
            "_meta": {"acting_buyer_id": "B-10421"},
        },
    )
    resp = await client.post("/mcp", json=foreign, headers=_auth())
    result = resp.json()["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["error"]["type"] == "NotFound"


async def test_unlisted_host_is_rejected_even_with_valid_bearer(
    client: httpx.AsyncClient,
) -> None:
    resp = await client.post(
        "/mcp", json=_rpc("tools/list"), headers={**_auth(), "Host": "evil.example"}
    )
    assert resp.status_code in {400, 403, 421}
    assert resp.status_code != 200


def test_token_is_compared_in_constant_time() -> None:
    # Structural check: the implementation must not use plain `==` on the secret.
    source = Path(importlib.import_module("commerce_mcp.app").__file__ or "").read_text()
    assert "compare_digest" in source
