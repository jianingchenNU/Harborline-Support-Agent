"""Sanctions screening list for ship-to destinations (policies/sanctions.yaml).

A policy whose rules call `sanctioned(x)` loads the list from `sanctions.yaml` next to the
policy file (`load_policy`); the list's bytes are folded into that policy's `policy_version`, and
the policy screens against exactly the list it loaded. `is_sanctioned` below screens against the
shipped list (the same file `default_registry()` loads)."""

from __future__ import annotations

from functools import cache
from pathlib import Path

from policy._yaml import as_mapping, as_str, as_str_list, read_yaml, reject_unknown_keys
from policy.errors import PolicyError

SANCTIONS_FILE_NAME = "sanctions.yaml"
SANCTIONS_FILE = Path(__file__).resolve().parent / "policies" / SANCTIONS_FILE_NAME


def load_sanctions(path: Path) -> tuple[frozenset[str], bytes]:
    """Validate a sanctions list; return the case-folded destination names and the file bytes."""
    data_raw, raw = read_yaml(path)
    data = as_mapping(data_raw, path.name)
    reject_unknown_keys(data, frozenset({"version", "destinations"}), path.name)
    as_str(data.get("version"), f"{path.name}: version")
    names = as_str_list(data.get("destinations"), f"{path.name}: destinations")
    if not names or any(not n.strip() for n in names):
        raise PolicyError(f"{path.name}: destinations must be non-empty names")
    return frozenset(n.strip().casefold() for n in names), raw


@cache
def sanctioned_destinations() -> frozenset[str]:
    """Case-folded destination names from the shipped list (loaded once)."""
    return load_sanctions(SANCTIONS_FILE)[0]


def is_sanctioned(destination: str) -> bool:
    """Exact, case-insensitive match of the destination name against the shipped list."""
    return destination.strip().casefold() in sanctioned_destinations()


__all__ = [
    "SANCTIONS_FILE",
    "SANCTIONS_FILE_NAME",
    "is_sanctioned",
    "load_sanctions",
    "sanctioned_destinations",
]
