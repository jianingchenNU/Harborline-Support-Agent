"""Production entry point: `uvicorn commerce_mcp.asgi:app`.

Wires the tools to real dependencies from `common.config.Settings`:
ERP_ADAPTER=odoo → `OdooAdapter` over JSON-2 (API key from ODOO_API_KEY_FILE);
ERP_ADAPTER=fake → `FakeErpAdapter` over the JSONL seed in ERP_FAKE_SEED_DIR;
logistics → `HttpLogisticsGateway(LOGISTICS_URL)`. Refuses to start without
MCP_SERVICE_TOKEN (fail closed: /mcp is never served unauthenticated).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from starlette.applications import Starlette

from commerce_mcp.app import create_app
from commerce_mcp.deps import Deps
from common.config import Settings, get_settings
from common.logging import configure_logging
from erp_gateway.fake import FakeErpAdapter
from erp_gateway.json2 import Json2Client
from erp_gateway.logistics_http import HttpLogisticsGateway
from erp_gateway.odoo import OdooAdapter
from erp_gateway.protocol import ErpGateway


def build_app(settings: Settings) -> Starlette:
    if settings.mcp_service_token is None or not settings.mcp_service_token.get_secret_value():
        raise RuntimeError("MCP_SERVICE_TOKEN is required to serve commerce-mcp")
    if not settings.logistics_url:
        raise RuntimeError("LOGISTICS_URL is required to serve commerce-mcp")
    configure_logging(settings.log_level)

    logistics = HttpLogisticsGateway(settings.logistics_url)
    closers: list[Callable[[], Awaitable[None]]] = [logistics.aclose]
    erp: ErpGateway
    if settings.erp_adapter == "odoo":
        key = settings.odoo_api_key()
        if not settings.odoo_url or key is None:
            raise RuntimeError("ERP_ADAPTER=odoo needs ODOO_URL and the API key file")
        client = Json2Client(settings.odoo_url, settings.odoo_db, key)
        closers.append(client.aclose)
        erp = OdooAdapter(client, logistics)
    else:
        if not settings.erp_fake_seed_dir.is_dir():
            raise RuntimeError(f"ERP_FAKE_SEED_DIR {settings.erp_fake_seed_dir} does not exist")
        erp = FakeErpAdapter.from_seed_dir(settings.erp_fake_seed_dir, logistics)

    return create_app(
        Deps(erp=erp, logistics=logistics),
        service_token=settings.mcp_service_token,
        allowed_hosts=settings.mcp_allowed_hosts,
        on_shutdown=closers,
    )


app = build_app(get_settings())

__all__ = ["app", "build_app"]
