"""Header checks shared by the webhook and the graph (no parsing of bodies here)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

NOISE_PRECEDENCE = frozenset({"bulk", "auto_reply", "junk"})


def header_values(headers: Mapping[str, Any], name: str) -> list[str]:
    """All values of header `name` (lower-case), compared case-insensitively (names are stored
    as received)."""
    found: list[str] = []
    for key, value in headers.items():
        if key.strip().lower() != name:
            continue
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, Sequence):
            found.extend(str(v) for v in value)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    return found


def is_auto_reply(headers: Mapping[str, Any]) -> bool:
    """FR-INT-04: `Auto-Submitted` other than `no`, `Precedence: bulk|auto_reply|junk`, or any
    `X-Autoreply` header (whatever its value)."""
    if header_values(headers, "x-autoreply"):
        return True
    for value in header_values(headers, "auto-submitted"):
        if value.split(";", 1)[0].strip().lower() != "no":
            return True
    return any(
        value.strip().lower() in NOISE_PRECEDENCE for value in header_values(headers, "precedence")
    )


__all__ = ["NOISE_PRECEDENCE", "header_values", "is_auto_reply"]
