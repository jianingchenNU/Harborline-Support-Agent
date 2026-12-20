"""Sanctions screening list for ship-to destinations (policies/sanctions.yaml).

A policy whose rules call `sanctioned(x)` loads the list from `sanctions.yaml` next to the
policy file (`load_policy`); the list's bytes are folded into that policy's `policy_version`, and
the policy screens against exactly the list it loaded. `is_sanctioned` below screens against the
shipped list (the same file `default_registry()` loads).

`screen_text` (M5.5, m5b-plan §6.2, D-SANCTIONS) screens the working text of a message by name:
every listed name, matched case-insensitively as a whole word sequence (no letter, digit or `_`
directly before or after it; the name's own spacing exactly as written). Deny-only and pure: no
model takes part, nothing is read but the list file."""

from __future__ import annotations

import re
from dataclasses import dataclass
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


@dataclass(frozen=True)
class SanctionsScreen:
    """The result of screening one text: `matched` holds the listed names found, as written in
    the file, in file order, each once; `hit` is true exactly when one was found."""

    hit: bool
    matched: tuple[str, ...]
    list_version: str


def _listing(path: Path) -> tuple[str, tuple[str, ...]]:
    """The list's `version` and its names as written (stripped), in file order, validated."""
    load_sanctions(path)  # the same validation as the policy's load
    data = as_mapping(read_yaml(path)[0], path.name)
    version = as_str(data.get("version"), f"{path.name}: version")
    names = as_str_list(data.get("destinations"), f"{path.name}: destinations")
    return version, tuple(dict.fromkeys(n.strip() for n in names))


def _name_pattern(name: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.IGNORECASE)


def screen_text(text: str, *, path: Path = SANCTIONS_FILE) -> SanctionsScreen:
    """Screen `text` against the list at `path` (m5b-plan §6.2)."""
    version, names = _listing(path)
    matched = tuple(n for n in names if _name_pattern(n).search(text))
    return SanctionsScreen(hit=bool(matched), matched=matched, list_version=version)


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
    "SanctionsScreen",
    "is_sanctioned",
    "load_sanctions",
    "sanctioned_destinations",
    "screen_text",
]
