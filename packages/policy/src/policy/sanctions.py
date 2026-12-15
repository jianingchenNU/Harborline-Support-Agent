"""Sanctions screening list for ship-to destinations (policies/sanctions.yaml)."""

from __future__ import annotations

from functools import cache
from pathlib import Path

from policy._yaml import as_mapping, as_str, as_str_list, read_yaml, reject_unknown_keys
from policy.errors import PolicyError

SANCTIONS_FILE = Path(__file__).resolve().parent / "policies" / "sanctions.yaml"


@cache
def sanctioned_destinations() -> frozenset[str]:
    """Case-folded destination names from the shipped list (loaded once)."""
    data_raw, _ = read_yaml(SANCTIONS_FILE)
    data = as_mapping(data_raw, SANCTIONS_FILE.name)
    reject_unknown_keys(data, frozenset({"version", "destinations"}), SANCTIONS_FILE.name)
    as_str(data.get("version"), f"{SANCTIONS_FILE.name}: version")
    names = as_str_list(data.get("destinations"), f"{SANCTIONS_FILE.name}: destinations")
    if not names or any(not n.strip() for n in names):
        raise PolicyError(f"{SANCTIONS_FILE.name}: destinations must be non-empty names")
    return frozenset(n.strip().casefold() for n in names)


def is_sanctioned(destination: str) -> bool:
    """Exact, case-insensitive match of the destination name against the list."""
    return destination.strip().casefold() in sanctioned_destinations()


__all__ = ["SANCTIONS_FILE", "is_sanctioned", "sanctioned_destinations"]
