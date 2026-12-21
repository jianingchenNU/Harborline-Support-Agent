"""Sanctions screening list for ship-to destinations (policies/sanctions.yaml).

A policy whose rules call `sanctioned(x)` loads the list from `sanctions.yaml` next to the
policy file (`load_policy`); the list's bytes are folded into that policy's `policy_version`, and
the policy screens against exactly the list it loaded. `is_sanctioned` below screens against the
shipped list (the same file `default_registry()` loads).

`screen_text` (M5.5, m5b-plan §6.2, D-SANCTIONS) screens the working text of a message by name:
every listed name, matched case-insensitively as a whole word sequence (no letter, digit or `_`
directly before or after it; the name's own spacing exactly as written). Deny-only and pure: no
model takes part, nothing is read but the list file.

`screen_destination` (M6.2a, owner decision 2 of 2026-12-20) screens an order's ship-to country
(a listed two-letter code, exact and case-insensitive, or a listed name, exact and
case-insensitive) and its consignee (a company name, screened as `screen_text` screens text).
The shipped list is demo data, not a compliance list: one fictitious name and its
user-assigned ISO code `XR`."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from policy._yaml import as_mapping, as_str, as_str_list, read_yaml, reject_unknown_keys
from policy.errors import PolicyError

SANCTIONS_FILE_NAME = "sanctions.yaml"
SANCTIONS_FILE = Path(__file__).resolve().parent / "policies" / SANCTIONS_FILE_NAME
COUNTRY_CODE = re.compile(r"[A-Z]{2}")


def _codes(data: Mapping[str, object], name: str) -> frozenset[str]:
    """The optional `country_codes`: each exactly two upper-case letters."""
    if "country_codes" not in data:
        return frozenset()
    codes = as_str_list(data.get("country_codes"), f"{name}: country_codes")
    if any(COUNTRY_CODE.fullmatch(c) is None for c in codes):
        raise PolicyError(f"{name}: country_codes must be two upper-case letters each")
    return frozenset(codes)


def load_sanctions(path: Path) -> tuple[frozenset[str], bytes]:
    """Validate a sanctions list; return the case-folded destination names and the file bytes
    (the codes are part of those bytes, so they fold into the policy version too)."""
    data_raw, raw = read_yaml(path)
    data = as_mapping(data_raw, path.name)
    reject_unknown_keys(data, frozenset({"version", "destinations", "country_codes"}), path.name)
    as_str(data.get("version"), f"{path.name}: version")
    names = as_str_list(data.get("destinations"), f"{path.name}: destinations")
    if not names or any(not n.strip() for n in names):
        raise PolicyError(f"{path.name}: destinations must be non-empty names")
    _codes(data, path.name)
    return frozenset(n.strip().casefold() for n in names), raw


def load_country_codes(path: Path) -> frozenset[str]:
    """The validated `country_codes` of the list at `path` (empty when the key is absent)."""
    load_sanctions(path)
    return _codes(as_mapping(read_yaml(path)[0], path.name), path.name)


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


@cache
def sanctioned_country_codes() -> frozenset[str]:
    """The country codes of the shipped list (loaded once)."""
    return load_country_codes(SANCTIONS_FILE)


def is_sanctioned(destination: str) -> bool:
    """Exact, case-insensitive match of the destination name, or of a listed country code,
    against the shipped list."""
    value = destination.strip()
    return value.casefold() in sanctioned_destinations() or value.upper() in (
        sanctioned_country_codes()
    )


def screen_destination(
    country: str | None, consignee: str | None, *, path: Path = SANCTIONS_FILE
) -> SanctionsScreen:
    """Screen an order's ship-to `country` (a listed code or name, exact, case-insensitive) and
    its `consignee` (every listed name as a whole word sequence). `matched` holds what matched
    as written in the file, the country's match first, each once."""
    version, names = _listing(path)
    codes = sorted(load_country_codes(path))
    found: list[str] = []
    if country is not None and country.strip():
        value = country.strip()
        found += [c for c in codes if c == value.upper()]
        found += [n for n in names if n.casefold() == value.casefold()]
    if consignee is not None and consignee.strip():
        found += [n for n in names if _name_pattern(n).search(consignee)]
    matched = tuple(dict.fromkeys(found))
    return SanctionsScreen(hit=bool(matched), matched=matched, list_version=version)


__all__ = [
    "SANCTIONS_FILE",
    "SANCTIONS_FILE_NAME",
    "SanctionsScreen",
    "is_sanctioned",
    "load_country_codes",
    "load_sanctions",
    "sanctioned_country_codes",
    "sanctioned_destinations",
    "screen_destination",
    "screen_text",
]
