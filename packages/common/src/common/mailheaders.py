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


REASON_VALUE_MAX = 64  # characters of the header value kept in a reason


def auto_reply_reason(headers: Mapping[str, Any]) -> str | None:
    """The FR-INT-04 header that makes the mail automatic, as `"<Header>: <value>"` (value: its
    first `;`-separated token, lower-cased, at most 64 characters), or None for a mail that is
    not automatic. Checked in this order: `X-Autoreply` (any value), `Auto-Submitted` other
    than `no`, `Precedence: bulk|auto_reply|junk`."""
    for value in header_values(headers, "x-autoreply"):
        first = _first(value)
        return f"X-Autoreply: {first}" if first else "X-Autoreply"
    for value in header_values(headers, "auto-submitted"):
        first = _first(value)
        if first != "no":
            return f"Auto-Submitted: {first}"
    for value in header_values(headers, "precedence"):
        word = value.strip().lower()
        if word in NOISE_PRECEDENCE:
            return f"Precedence: {word[:REASON_VALUE_MAX]}"
    return None


def _first(value: str) -> str:
    return value.split(";", 1)[0].strip().lower()[:REASON_VALUE_MAX]


def is_auto_reply(headers: Mapping[str, Any]) -> bool:
    """FR-INT-04: `Auto-Submitted` other than `no`, `Precedence: bulk|auto_reply|junk`, or any
    `X-Autoreply` header (whatever its value)."""
    return auto_reply_reason(headers) is not None


__all__ = ["NOISE_PRECEDENCE", "auto_reply_reason", "header_values", "is_auto_reply"]
