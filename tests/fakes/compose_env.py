"""Compose-file helpers for the container tests (M5.2a follow-ups): the resolved environment of
a service for a given host environment, and its volumes in a normalised form (short and long
syntax). Nothing here reads `.env`; interpolation uses the `host` mapping only."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]
COMPOSE_PATH = REPO / "infra" / "compose.dev.yml"
COMPOSE_TEXT = COMPOSE_PATH.read_text(encoding="utf-8")
SERVICES: dict[str, Any] = yaml.safe_load(COMPOSE_TEXT)["services"]

_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?:(:?[-?+])([^}]*))?\}")


def _dummy(name: str) -> str:
    if name.endswith("PORT"):
        return "18000"
    if name == "HOST_UID":
        return "1000"
    if name == "HOST_GID":
        return "1000"
    return "ab" * 32


def substitute(value: str, host: dict[str, str] | None = None) -> str:
    host = host or {}

    def repl(m: re.Match[str]) -> str:
        name, op, arg = m.group(1), m.group(2), m.group(3)
        if name in host and host[name] != "":
            return host[name]
        if op in (":-", "-"):
            return arg
        return _dummy(name)

    return _REF.sub(repl, value)


def env_of(service: str, host: dict[str, str] | None = None) -> dict[str, str]:
    raw = SERVICES[service].get("environment") or {}
    if isinstance(raw, list):
        raw = dict(item.split("=", 1) for item in raw)
    return {str(k): substitute(str(v), host) for k, v in raw.items()}


def mounts_of(service: str) -> list[dict[str, Any]]:
    """Each bind/volume as {source, target, read_only, create_host_path}; the short form
    `src:dst[:ro]` and the long form are both understood."""
    out: list[dict[str, Any]] = []
    for item in SERVICES[service].get("volumes") or []:
        if isinstance(item, dict):
            bind: dict[str, Any] = item.get("bind") or {}
            out.append(
                {
                    "source": str(item.get("source", "")),
                    "target": str(item.get("target", "")),
                    "read_only": bool(item.get("read_only", False)),
                    "create_host_path": bind.get("create_host_path", True),
                    "long": True,
                }
            )
            continue
        parts = str(item).split(":")
        out.append(
            {
                "source": parts[0],
                "target": parts[1] if len(parts) > 1 else "",
                "read_only": len(parts) > 2 and "ro" in parts[2].split(","),
                "create_host_path": True,
                "long": False,
            }
        )
    return out
