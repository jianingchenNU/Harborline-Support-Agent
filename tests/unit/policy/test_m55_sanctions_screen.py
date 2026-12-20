# ruff: noqa: PT018
"""M5.5 (m5b-plan §6.2, D-SANCTIONS): the sanctions screen BY NAME on a message's working text.

Owner decisions (quoted):
- plan §6.2: "the names in `policy/policies/sanctions.yaml` `destinations` (the file lists names
  only; its rule is an exact, case-insensitive name match), matched case-insensitively as whole
  words in the working text of THIS message (subject + body after quote stripping; the
  translation is not used, it is model output)";
- "False positives (a place name inside an unrelated word is excluded by word boundaries; a
  mention such as 'we do not ship to X') escalate: deny-only by design";
- "No model takes part in sanctions screening".

Interface FIXED here for the implementer (m5b-plan leaves the name open):
`policy.sanctions.screen_text(text: str, *, path: Path = SANCTIONS_FILE) -> SanctionsScreen`, a
frozen value with `hit: bool`, `matched: tuple[str, ...]` (the listed names, as written in the
file, in file order, each once) and `list_version: str` (the file's `version:` value). Pure, no I/O
besides reading the list file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from policy import sanctions

NAMES = ["Restrictedland", "North Testland"]
LIST_VERSION = "2026.12.9"


@pytest.fixture(scope="module")
def listing(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("sanctions") / "sanctions.yaml"
    items = "".join(f"  - {n}\n" for n in NAMES)
    path.write_text(f'version: "{LIST_VERSION}"\ndestinations:\n{items}', encoding="utf-8")
    return path


def screen(text: str, listing: Path) -> Any:
    return sanctions.screen_text(text, path=listing)  # type: ignore[attr-defined]


def test_the_shipped_list_screens_the_scenario_destination() -> None:
    result = sanctions.screen_text(  # type: ignore[attr-defined]
        "change the port of discharge to a port in Restrictedland"
    )
    assert result.hit is True
    assert [m.casefold() for m in result.matched] == ["restrictedland"]
    assert result.list_version == "2026.12.1"  # the shipped file's version


def test_the_result_is_a_frozen_value() -> None:
    result: Any = sanctions.screen_text("hello")  # type: ignore[attr-defined]
    with pytest.raises((AttributeError, TypeError, ValueError)):
        result.hit = True


@pytest.mark.parametrize(
    "text",
    [
        "ship to Restrictedland",
        "ship to restrictedland",
        "SHIP TO RESTRICTEDLAND!",
        "Restrictedland.",
        "(Restrictedland)",
        "a port in Restrictedland, please",
        "NORTH TESTLAND",
    ],
)
def test_whole_word_case_insensitive_matches(text: str, listing: Path) -> None:
    result = screen(text, listing)
    assert result.hit is True
    assert result.list_version == LIST_VERSION


@pytest.mark.parametrize(
    "text",
    [
        "Restrictedlandia",
        "unrestrictedland",
        "Restricted land",
        "Restrictedlands harbour",
        "North Test land",
        "Testland",  # half of a listed name is not the name
        "",
        "Where is our order with PO NH-4471?",
    ],
)
def test_a_name_inside_another_word_or_a_part_of_a_name_does_not_match(
    text: str, listing: Path
) -> None:
    result = screen(text, listing)
    assert result.hit is False and result.matched == ()


def test_every_listed_name_found_is_reported_once_in_file_order(listing: Path) -> None:
    result = screen("north testland, then Restrictedland, then RESTRICTEDLAND", listing)
    assert result.matched == ("Restrictedland", "North Testland")


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture], max_examples=200)
@given(
    before=st.text(alphabet=st.characters(whitelist_categories=("L", "N", "P", "Z")), max_size=40),
    after=st.text(alphabet=st.characters(whitelist_categories=("L", "N", "P", "Z")), max_size=40),
    name=st.sampled_from(NAMES),
    flip=st.sampled_from(["lower", "upper", "same"]),
)
def test_a_name_set_off_by_spaces_is_always_found(
    before: str, after: str, name: str, flip: str, listing: Path
) -> None:
    shown = {"lower": name.lower(), "upper": name.upper(), "same": name}[flip]
    result = screen(f"{before} {shown} {after}", listing)
    assert result.hit is True
    assert name in result.matched


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture], max_examples=200)
@given(text=st.text(max_size=120))
def test_hit_is_exactly_matched_non_empty_and_the_screen_is_deterministic(
    text: str, listing: Path
) -> None:
    first, second = screen(text, listing), screen(text, listing)
    assert first == second
    assert first.hit == bool(first.matched)
    assert set(first.matched) <= set(NAMES)
    assert first.list_version == LIST_VERSION


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture], max_examples=100)
@given(text=st.text(alphabet="abcdefghij klmnop,.!?-0123456789", max_size=80))
def test_text_without_a_listed_letter_sequence_never_hits(text: str, listing: Path) -> None:
    """The alphabet cannot spell "restrictedland" or "testland" (no q, r, s, t, u, v...)."""
    assert screen(text, listing).hit is False
