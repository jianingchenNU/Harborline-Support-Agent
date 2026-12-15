"""`make odoo-snapshot`: `fields_get` over JSON-2 → contracts/odoo-fields.snapshot.json.

Runs as the integration user (`svc_support_agent`), so the snapshot is what the adapter sees.
Models: erp-integration.md §3-§4 plus the wizards the runtime uses. Field names used by
OdooAdapter and the seeders are checked against this file (AGENTS.md).
"""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path

from common.config import get_settings
from erp_gateway.json2 import Json2Client
from erp_gateway.snapshot import build_snapshot, dump_snapshot

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "specs/001-support-agent/contracts/odoo-fields.snapshot.json"

MODELS = [
    "res.partner",
    "res.users",
    "res.currency",
    "res.currency.rate",
    "product.template",
    "product.product",
    "sale.order",
    "sale.order.line",
    "stock.picking",
    "stock.move",
    "account.move",
    "account.move.line",
    "account.payment",
    "account.payment.term",
    "account.incoterms",
    "account.move.reversal",
    "account.payment.register",
    "ir.attachment",
]
ADDON_MODELS = [
    "harborline.claim",
    "harborline.claim.line",
    "harborline.trade.document",
    "harborline.idempotency.log",
]
ATTRIBUTES = ["type", "relation", "required", "readonly", "store", "selection"]


def odoo_image_tag() -> str:
    compose = (ROOT / "infra/compose.dev.yml").read_text(encoding="utf-8")
    m = re.search(r"image:\s*odoo:([^@\s]+)", compose)
    return m.group(1) if m else "unknown"


async def main() -> int:
    settings = get_settings()
    key = settings.odoo_api_key()
    if key is None or not settings.odoo_url:
        print("missing ODOO_URL or .secrets/odoo_api_key; run make odoo-bootstrap", file=sys.stderr)
        return 1
    addon = (ROOT / "services/odoo-addons/harborline_trade/__manifest__.py").exists()
    models = MODELS + (ADDON_MODELS if addon else [])
    fields: dict[str, dict[str, dict[str, object]]] = {}
    async with Json2Client(settings.odoo_url, settings.odoo_db, key) as client:
        for model in models:
            fields[model] = await client.call(model, "fields_get", attributes=ATTRIBUTES)
        assert all(p.startswith("/json/2/") for p in client.request_paths)  # noqa: S101
    OUT.write_text(dump_snapshot(build_snapshot(odoo_image_tag(), fields)), encoding="utf-8")
    print(f"ok: {len(models)} models → {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
