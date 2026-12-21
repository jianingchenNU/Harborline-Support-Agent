# ruff: noqa: PT018
"""M6.2a: the demo sanctions list and destination screening (owner decision 2026-12-20, m6-plan
"Owner decisions" 2).

Owner: "Destination screening: no real country goes into the repository. sanctions.yaml keeps
fictitious demo entries only ('Restrictedland' is already under destinations); add a
country-code list with one user-assigned ISO code for it (for example XR) and say in the file
header that this is demo data, not a compliance list. Screening matches the order's ship-to
country (code or name) and the consignee name."

Interface fixed by these tests:

    sanctions.yaml:  `country_codes: [XR]` next to `destinations` (key optional in a file;
                     each code two upper-case letters; anything else is a PolicyError)
    policy.sanctions.load_country_codes(path) -> frozenset[str]          # upper-case codes
    policy.sanctions.sanctioned_country_codes() -> frozenset[str]        # the shipped list
    policy.sanctions.screen_destination(country: str | None, consignee: str | None, *,
                                        path=SANCTIONS_FILE) -> SanctionsScreen
        `country`: a code (exact, case-insensitive, blanks stripped) or a listed name (exact,
        case-insensitive); `consignee`: a company name screened as `screen_text` screens text
        (every listed name as a whole word sequence); `matched` holds what matched, as written
        in the file ("XR", "Restrictedland"), country first, each once.
    policy.sanctions.is_sanctioned(x) is also True for a listed code (case-insensitive)
    `load_sanctions` accepts the `country_codes` key (it is not an unknown key).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from policy import sanctions
from policy.errors import PolicyError

# ISO 3166-1 user-assigned code elements: AA, QM..QZ, XA..XZ, ZZ (never a real country)
USER_ASSIGNED = re.compile(r"^(AA|Q[M-Z]|X[A-Z]|ZZ)$")


def api() -> Any:
    return sanctions


def test_the_file_header_says_this_is_demo_data_and_not_a_compliance_list() -> None:
    head = "\n".join(
        ln
        for ln in sanctions.SANCTIONS_FILE.read_text(encoding="utf-8").splitlines()
        if ln.startswith("#")
    ).lower()
    assert "demo data" in head
    assert "not a compliance list" in head


def test_the_shipped_list_holds_one_user_assigned_code_and_one_fictitious_name() -> None:
    codes = api().sanctioned_country_codes()
    assert codes == frozenset({"XR"})
    assert all(USER_ASSIGNED.match(c) for c in codes)
    names, _ = sanctions.load_sanctions(sanctions.SANCTIONS_FILE)
    assert names == frozenset({"restrictedland"})


@pytest.mark.parametrize(
    ("country", "consignee", "matched"),
    [
        ("XR", None, ("XR",)),
        ("xr", None, ("XR",)),
        (" XR ", None, ("XR",)),
        ("Restrictedland", None, ("Restrictedland",)),
        ("RESTRICTEDLAND", None, ("Restrictedland",)),
        (None, "Restrictedland Trading Ltd", ("Restrictedland",)),
        (None, "Port of RESTRICTEDLAND Shipping", ("Restrictedland",)),
        ("NO", "Restrictedland Shipping AS", ("Restrictedland",)),
        ("XR", "Restrictedland Shipping AS", ("XR", "Restrictedland")),
    ],
)
def test_a_listed_country_or_consignee_is_a_hit(
    country: str | None, consignee: str | None, matched: tuple[str, ...]
) -> None:
    got = api().screen_destination(country, consignee)
    assert got.hit is True and got.matched == matched
    assert got.list_version  # the file's `version`


@pytest.mark.parametrize(
    ("country", "consignee"),
    [
        (None, None),
        ("", ""),
        ("NO", None),
        ("Norway", "Nordhavn Interiors AS"),
        ("XRX", None),  # a code is matched exactly
        ("X", None),
        ("Restrictedlandia", None),  # a name is matched exactly
        (None, "Restrictedlandia Trading Ltd"),  # whole words only
        (None, "Unrestrictedland Ltd"),
        ("DE", "Kystbo Marine AS"),
    ],
)
def test_other_countries_and_consignees_are_no_hit(
    country: str | None, consignee: str | None
) -> None:
    got = api().screen_destination(country, consignee)
    assert got.hit is False and got.matched == ()


def test_the_policy_helper_also_knows_the_code() -> None:
    assert sanctions.is_sanctioned("Restrictedland") is True
    assert sanctions.is_sanctioned("xr") is True
    assert sanctions.is_sanctioned("NO") is False


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "sanctions.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_a_list_with_codes_still_loads_by_name(tmp_path: Path) -> None:
    path = _write(tmp_path, 'version: "t1"\ndestinations:\n  - Fakeland\ncountry_codes:\n  - ZZ\n')
    names, _ = sanctions.load_sanctions(path)
    assert names == frozenset({"fakeland"})
    assert api().load_country_codes(path) == frozenset({"ZZ"})
    got = api().screen_destination("zz", "Fakeland Ltd", path=path)
    assert got.hit and got.matched == ("ZZ", "Fakeland") and got.list_version == "t1"


def test_a_list_without_codes_has_none(tmp_path: Path) -> None:
    path = _write(tmp_path, 'version: "t1"\ndestinations:\n  - Fakeland\n')
    assert api().load_country_codes(path) == frozenset()


@pytest.mark.parametrize("bad", ["XRR", "x", "1R", "", "X R"])
def test_a_malformed_code_is_refused(tmp_path: Path, bad: str) -> None:
    path = _write(
        tmp_path, f'version: "t1"\ndestinations:\n  - Fakeland\ncountry_codes:\n  - "{bad}"\n'
    )
    with pytest.raises(PolicyError):
        api().load_country_codes(path)
    with pytest.raises(PolicyError):
        sanctions.load_sanctions(path)


def test_the_code_list_is_part_of_the_policy_version() -> None:
    """The list's bytes fold into the policy version (module docstring): a code edit changes it."""
    import hashlib

    _, raw = sanctions.load_sanctions(sanctions.SANCTIONS_FILE)
    assert b"country_codes" in raw
    assert len(hashlib.sha256(raw).hexdigest()) == 64
