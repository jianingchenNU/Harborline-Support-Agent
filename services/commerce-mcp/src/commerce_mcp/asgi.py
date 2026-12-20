"""Production entry point: `uvicorn commerce_mcp.asgi:app`.

Wires the tools to real dependencies from `commerce_mcp.settings.McpSettings` (its own settings,
never `common.config`: no app, Valkey, checkpoint or model credentials):
ERP_ADAPTER=odoo → `OdooAdapter` over JSON-2 at MCP_ODOO_URL (in the container; ODOO_URL on the
host when MCP_ODOO_URL is unset), API key from ODOO_API_KEY_FILE;
ERP_ADAPTER=fake → `FakeErpAdapter` over the JSONL seed in ERP_FAKE_SEED_DIR;
logistics → `HttpLogisticsGateway(LOGISTICS_URL)`; the mcp store → `PgMcpStore` over
MCP_DATABASE_URL (required: the settings refuse to load without it); approval tokens are verified
with the JWKS in APPROVAL_VERIFY_KEYS_FILE; photo evidence → `PgPhotoEvidenceReader` on the same
engine. Refuses to start without MCP_SERVICE_TOKEN (fail closed: /mcp is never served
unauthenticated) or LOGISTICS_URL, and with ERP_ADAPTER=odoo without an Odoo URL, a non-empty
readable API key file or the verify keys (real writes need keys).
At startup (lifespan) it refuses to serve when MCP_DATABASE_URL's role owns schema `mcp` (or has
its privileges): the runtime role is `mcp_app`, the owner URL is for migrations only (R10).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from starlette.applications import Starlette

from commerce_mcp.app import create_app
from commerce_mcp.deps import Deps
from commerce_mcp.evidence import PgPhotoEvidenceReader, PhotoEvidenceReader
from commerce_mcp.settings import McpSettings, get_mcp_settings
from commerce_mcp.store import McpStore, PgMcpStore
from commerce_mcp.tokens import KeySet
from common.db import create_engine
from common.logging import configure_logging
from erp_gateway.fake import FakeErpAdapter
from erp_gateway.json2 import Json2Client
from erp_gateway.logistics_http import HttpLogisticsGateway
from erp_gateway.odoo import OdooAdapter
from erp_gateway.protocol import ErpGateway
from policy import default_registry


def build_app(settings: McpSettings) -> Starlette:
    if settings.mcp_service_token is None or not settings.mcp_service_token.get_secret_value():
        raise RuntimeError("MCP_SERVICE_TOKEN is required to serve commerce-mcp")
    if not settings.logistics_url:
        raise RuntimeError("LOGISTICS_URL is required to serve commerce-mcp")
    configure_logging(settings.log_level)

    logistics = HttpLogisticsGateway(settings.logistics_url)
    closers: list[Callable[[], Awaitable[None]]] = [logistics.aclose]
    erp: ErpGateway
    if settings.erp_adapter == "odoo":
        url = settings.odoo_json2_url()
        if not url:
            raise RuntimeError("ERP_ADAPTER=odoo needs MCP_ODOO_URL (or ODOO_URL on the host)")
        key = settings.odoo_api_key()  # RuntimeError naming ODOO_API_KEY_FILE, never the key
        client = Json2Client(url, settings.odoo_db, key)
        closers.append(client.aclose)
        erp = OdooAdapter(client, logistics)
    else:
        if not settings.erp_fake_seed_dir.is_dir():
            raise RuntimeError(f"ERP_FAKE_SEED_DIR {settings.erp_fake_seed_dir} does not exist")
        erp = FakeErpAdapter.from_seed_dir(settings.erp_fake_seed_dir, logistics)

    # M3.8: photo evidence is read from the agent database with the same runtime role
    # (`mcp_app`: SELECT on one view of schema app).
    startup: list[Callable[[], Awaitable[None]]] = []
    engine = create_engine(settings.mcp_database_url.get_secret_value())
    pg_store = PgMcpStore(engine)
    closers.extend([pg_store.aclose, engine.dispose])
    # R10: never serve as the owner of schema mcp (it could rewrite the audit)
    startup.append(pg_store.check_runtime_role)
    store: McpStore = pg_store
    evidence: PhotoEvidenceReader = PgPhotoEvidenceReader(engine)

    keys_file = settings.approval_verify_keys_file
    if keys_file is not None and keys_file.is_file():
        keys = KeySet.from_jwks_file(keys_file)
    elif settings.erp_adapter == "odoo":
        raise RuntimeError("ERP_ADAPTER=odoo needs APPROVAL_VERIFY_KEYS_FILE (approval tokens)")
    else:
        keys = KeySet.empty()  # every approval token is refused

    return create_app(
        Deps(
            erp=erp,
            logistics=logistics,
            store=store,
            keys=keys,
            policies=default_registry(),  # validated and self-tested at startup
            # G9: token-free auto execution only for these tools (default none); checked by
            # build_server, never taken from a request
            auto_execute=settings.mcp_auto_execute_actions,
            evidence=evidence,
        ),
        service_token=settings.mcp_service_token,
        allowed_hosts=settings.mcp_allowed_hosts,
        on_shutdown=closers,
        on_startup=startup,
    )


app = build_app(get_mcp_settings())

__all__ = ["app", "build_app"]
