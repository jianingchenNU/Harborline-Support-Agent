"""Typed access to YAML documents (safe loader only) and to their plain-data nodes."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import yaml

from policy.errors import PolicyError


def read_yaml(path: Path) -> tuple[object, bytes]:
    """Return the parsed document and the exact bytes it was parsed from."""
    raw = path.read_bytes()
    try:
        data: object = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise PolicyError(f"{path.name}: invalid YAML: {exc}") from None
    return data, raw


def as_mapping(node: object, where: str) -> dict[str, object]:
    if not isinstance(node, dict):
        raise PolicyError(f"{where}: expected a mapping, got {type(node).__name__}")
    out: dict[str, object] = {}
    for key, value in cast(dict[object, object], node).items():
        if not isinstance(key, str):
            raise PolicyError(f"{where}: keys must be strings, got {key!r}")
        out[key] = value
    return out


def as_list(node: object, where: str) -> list[object]:
    if not isinstance(node, list):
        raise PolicyError(f"{where}: expected a list, got {type(node).__name__}")
    return list(cast(list[object], node))


def as_str(node: object, where: str) -> str:
    if not isinstance(node, str):
        raise PolicyError(f"{where}: expected a string, got {type(node).__name__}")
    return node


def as_str_list(node: object, where: str) -> list[str]:
    return [as_str(item, where) for item in as_list(node, where)]


def as_bool(node: object, where: str) -> bool:
    if not isinstance(node, bool):
        raise PolicyError(f"{where}: expected true/false, got {node!r}")
    return node


def reject_unknown_keys(mapping: dict[str, object], allowed: frozenset[str], where: str) -> None:
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise PolicyError(f"{where}: unknown key(s) {', '.join(unknown)}")


__all__ = [
    "as_bool",
    "as_list",
    "as_mapping",
    "as_str",
    "as_str_list",
    "read_yaml",
    "reject_unknown_keys",
]
