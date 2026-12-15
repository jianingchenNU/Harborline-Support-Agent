"""Odoo field snapshot (`fields_get` over JSON-2) → `contracts/odoo-fields.snapshot.json`.

The adapter and seeders check field names against this file, never against memory
(AGENTS.md; erp-integration.md §2 M1 rule).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any, cast

KEPT_ATTRIBUTES = ("type", "relation", "required", "readonly", "store", "selection")


def normalize_fields(fields_get: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for name in sorted(fields_get):
        attrs = fields_get[name]
        kept: dict[str, Any] = {}
        for key in KEPT_ATTRIBUTES:
            if key not in attrs:
                continue
            value: Any = attrs[key]
            if key == "selection" and isinstance(value, list):
                # keep values only (labels are translatable)
                items = cast(list[Any], value)
                value = sorted(
                    str(cast(Any, item)[0]) for item in items if isinstance(item, list | tuple)
                )
            kept[key] = value
        out[name] = kept
    return out


def build_snapshot(
    odoo_version: str, models: dict[str, dict[str, dict[str, Any]]]
) -> dict[str, Any]:
    return {
        "odoo_version": odoo_version,
        "models": {model: normalize_fields(models[model]) for model in sorted(models)},
    }


def dump_snapshot(snapshot: dict[str, Any]) -> str:
    return json.dumps(snapshot, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def missing_fields(snapshot: dict[str, Any], model: str, fields: Iterable[str]) -> list[str]:
    known: dict[str, Any] = snapshot.get("models", {}).get(model, {})
    return sorted({f for f in fields if f not in known})


__all__ = [
    "KEPT_ATTRIBUTES",
    "build_snapshot",
    "dump_snapshot",
    "missing_fields",
    "normalize_fields",
]
