"""The queries of the five retrieval steps of features/04 (deferred to M6; their retrieval step
is an M4 test from the cache). The cache builder embeds and reranks them like test questions."""

from __future__ import annotations

SCENARIO_QUERIES: dict[str, str] = {
    "dap_import_vat": "Under DAP, who pays import VAT in Germany?",
    "claim_window": "What is the damage claim window?",
    "antarctica": "Do you ship to Antarctica research stations by drone?",
    "spanish_claim_window": "¿Cuál es el plazo para reclamar mercancía dañada?",
    "hs_code": "Is HS 6912.00 correct for SKU 85123A?",
}

__all__ = ["SCENARIO_QUERIES"]
