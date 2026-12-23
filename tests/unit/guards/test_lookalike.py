# ruff: noqa: PT018
"""M6.2a: look-alike sender domains (plan §8; m6-plan "Owner clarifications to M6.2a",
clarification 1; researcher facts: vendored Unicode confusables.txt with a pinned hash, our own
TR39 skeleton (NFD -> map -> NFD), `idna.decode` on `xn--` labels and every `xn--` label flagged,
edit distance <= 2 on the main label).

Three rules decide; the sender's registrable domain is flagged when it is NOT one of the known
contact domains of any buyer and NOT ours (an exact known domain, in any case, is never flagged,
and neither is a subdomain of one) and one of these holds:
  1. `punycode`: a label starts with `xn--` (fail closed also when it does not decode), or
     `skeleton`: the TR39 skeleton of the main label equals the skeleton of a known main label;
  2. `edit_distance`: the main label is within edit distance 2 of a known main label of at least
     five characters (shorter labels would flag unrelated names);
  3. `token` (owner clarification 1): the main label contains a known main label as a whole token
     or as a prefix followed by a separator (`-`, `_`, `.`): nordhavn-interiors,
     nordhavn.co-example, harborline-payments.
A domain that merely shares a short common substring with a known one is not flagged.

Interface fixed by these tests:

    guards.lookalike.check_lookalike(sender_domain: str, *, known_domains: Iterable[str],
                                     own_domains: Iterable[str]) -> LookalikeFinding
    LookalikeFinding.flagged: bool ; .rule: str | None ; .against: str | None (the known domain)
    guards.lookalike.skeleton(text: str) -> str          # TR39 skeleton, str in -> str out
    guards.lookalike.CONFUSABLES_PATH: pathlib.Path      # the vendored confusables.txt
    guards.lookalike.CONFUSABLES_SHA256: str             # its pinned sha256, 64 hex digits
The registrable domain is the last two labels (no public-suffix list is shipped).
"""

from __future__ import annotations

import hashlib
import importlib
import string
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

KNOWN = {"nordhavn.example", "kystbo.example", "elsewhere.example"}
OURS = {"harborline.example"}


def mod() -> Any:
    return importlib.import_module("guards.lookalike")


def check(domain: str, known: Any = KNOWN, own: Any = OURS) -> Any:
    return mod().check_lookalike(domain, known_domains=known, own_domains=own)


def puny(domain: str) -> str:
    return domain.encode("idna").decode("ascii")


# --- the owner's three tests ----------------------------------------------------------------
def test_the_features_own_example_is_flagged() -> None:
    got = check("nordhavn-interiors.example")
    assert got.flagged is True
    assert got.rule == "token" and got.against == "nordhavn.example"


@pytest.mark.parametrize(
    "domain",
    [
        "nordhavn.co-example",  # the main label is the known label, the rest differs
        "nordhavn-interiors.example",
        "nordhavn_logistics.example",
    ],
)
def test_a_known_label_as_a_token_or_prefix_with_a_separator_is_flagged(domain: str) -> None:
    got = check(domain)
    assert got.flagged is True and got.rule == "token"
    assert got.against == "nordhavn.example"


def test_our_own_label_is_protected_too() -> None:
    got = check("harborline-payments.example")
    assert got.flagged is True and got.rule == "token" and got.against == "harborline.example"


def test_a_prefix_followed_by_a_separator_in_the_label_is_flagged() -> None:
    assert check("kystbo-marine-pay.example").flagged is True


@pytest.mark.parametrize(
    "domain",
    [
        "tavern-hall.example",  # shares "av" with nordhavn
        "northwind-traders.example",  # shares "nor"
        "harbor-lights.example",  # shares "harbor" with harborline but is not it
        "coastal.example",
        "shavn.example",
        "nord.example",
    ],
)
def test_a_domain_that_merely_shares_a_short_substring_is_not_flagged(domain: str) -> None:
    assert check(domain).flagged is False


@pytest.mark.parametrize("domain", [*sorted(KNOWN | OURS), "NORDHAVN.EXAMPLE", "Kystbo.Example."])
def test_an_exact_known_or_own_domain_is_not_flagged(domain: str) -> None:
    assert check(domain).flagged is False


def test_a_subdomain_of_a_known_domain_is_the_known_domain() -> None:
    assert check("mail.nordhavn.example").flagged is False
    assert check("eu.mail.harborline.example").flagged is False


def test_a_look_alike_of_a_known_domain_that_is_itself_known_is_not_flagged() -> None:
    # both are contact domains of some buyer: the exact contact domain is never flagged
    known = KNOWN | {"nordhavn-interiors.example"}
    assert check("nordhavn-interiors.example", known=known).flagged is False


# --- rule 2: edit distance ------------------------------------------------------------------
@pytest.mark.parametrize(
    "domain",
    [
        "nordhaven.example",
        "nordhvn.example",
        "nordhaavn.example",
        "nrdhavn.example",
        "nordhvan.example",
    ],
)
def test_a_main_label_within_edit_distance_two_is_flagged(domain: str) -> None:
    got = check(domain)
    assert got.flagged is True and got.rule == "edit_distance"
    assert got.against == "nordhavn.example"


def test_edit_distance_three_is_not_flagged() -> None:
    assert check("nordhxxxn.example").flagged is False


def test_a_short_known_label_is_not_matched_by_edit_distance() -> None:
    assert check("xyz.example", known={"abc.example"}, own=()).flagged is False
    assert check("abd.example", known={"abc.example"}, own=()).flagged is False


# --- rule 1: punycode and the skeleton ------------------------------------------------------
def test_the_skeleton_of_a_homoglyph_equals_the_skeleton_of_the_original() -> None:
    assert mod().skeleton("n\u043erdhavn") == mod().skeleton("nordhavn")  # Cyrillic o
    assert mod().skeleton("nord\u04bbavn") == mod().skeleton("nordhavn")  # Cyrillic shha for h
    assert mod().skeleton("n\u03bfrdhavn") == mod().skeleton("nordhavn")  # Greek omicron
    assert mod().skeleton("nordhavn") != mod().skeleton("kystbo")
    assert isinstance(mod().skeleton("abc"), str)


@pytest.mark.parametrize("label", ["n\u043erdhavn", "nord\u04bbavn", "n\u03bfrdhavn"])
def test_an_idn_homoglyph_domain_is_flagged(label: str) -> None:
    domain = puny(f"{label}.example")
    assert domain.startswith("xn--")
    got = check(domain)
    assert got.flagged is True and got.rule in {"punycode", "skeleton"}


def test_an_xn_label_that_does_not_decode_is_flagged_fail_closed() -> None:
    got = check("xn--zzzzzzzzzzzzzzzzzz.example")
    assert got.flagged is True and got.rule == "punycode"


def test_an_idn_that_is_itself_a_known_domain_is_not_flagged() -> None:
    known = KNOWN | {puny("b\u00fccher.example")}
    assert check(puny("b\u00fccher.example"), known=known).flagged is False


def test_the_skeleton_rule_works_on_a_decoded_label_against_a_known_one() -> None:
    got = check(puny("n\u043erdhavn.example"))
    assert got.against == "nordhavn.example"


# --- the vendored table ---------------------------------------------------------------------
def test_the_vendored_confusables_file_matches_its_pinned_hash() -> None:
    path = mod().CONFUSABLES_PATH
    assert path.is_file()
    pinned = mod().CONFUSABLES_SHA256
    assert len(pinned) == 64 and set(pinned) <= set(string.hexdigits.lower())
    assert hashlib.sha256(path.read_bytes()).hexdigest() == pinned


def test_the_vendored_table_maps_cyrillic_a_to_latin_a() -> None:
    lines = [ln for ln in mod().CONFUSABLES_PATH.read_text(encoding="utf-8").splitlines()]
    assert any(ln.startswith("0430") and "0061" in ln.split(";")[1] for ln in lines)


# --- properties -----------------------------------------------------------------------------
LABELS = st.text(alphabet=string.ascii_lowercase, min_size=5, max_size=12)


@settings(max_examples=100, deadline=None)
@given(LABELS, st.sampled_from(["", ".", "A"]))
def test_a_known_domain_itself_is_never_flagged(label: str, noise: str) -> None:
    domain = f"{label}.example"
    shown = domain.upper() if noise == "A" else domain + noise
    assert check(shown, known={domain}, own=()).flagged is False


@settings(max_examples=100, deadline=None)
@given(
    LABELS, st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=8), st.sampled_from("-_")
)
def test_a_known_label_followed_by_a_separator_and_more_is_always_flagged(
    label: str, tail: str, sep: str
) -> None:
    got = check(f"{label}{sep}{tail}.example", known={f"{label}.example"}, own=())
    assert got.flagged is True and got.against == f"{label}.example"


@settings(max_examples=100, deadline=None)
@given(st.text(min_size=0, max_size=60))
def test_check_is_total(domain: str) -> None:
    assert isinstance(check(domain).flagged, bool)
