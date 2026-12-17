"""Every features/*.feature file parses and is collected by pytest-bdd (no binding yet)."""

from __future__ import annotations

import functools
from pathlib import Path

import pytest
from pytest_bdd.feature import get_features
from pytest_bdd.parser import Feature

from fakes.bdd_collection import (
    CollectedBinding,
    collect_bindings,
    example_rows,
    unbound_reasons,
)

FEATURES_DIR = Path(__file__).resolve().parents[2] / "features"
FEATURE_FILES = sorted(FEATURES_DIR.glob("*.feature"))


def _parse_all() -> dict[str, Feature]:
    return {Path(f.filename).name: f for f in get_features([str(FEATURES_DIR)])}


def _registered_markers(config: pytest.Config) -> set[str]:
    return {line.split(":", 1)[0].strip() for line in config.getini("markers")}


def test_exactly_the_thirteen_feature_files_are_parsed() -> None:
    assert len(FEATURE_FILES) == 13  # 13_write_tool_approvals added by the owner (M2 gate)
    assert set(_parse_all()) == {p.name for p in FEATURE_FILES}


@pytest.mark.parametrize("path", FEATURE_FILES, ids=lambda p: p.name)
def test_feature_has_scenarios(path: Path) -> None:
    feature = _parse_all()[path.name]
    assert len(feature.scenarios) >= 1, f"{path.name} has no scenarios"


@pytest.mark.parametrize("path", FEATURE_FILES, ids=lambda p: p.name)
def test_feature_and_scenario_tags_are_registered(
    path: Path, request: pytest.FixtureRequest
) -> None:
    registered = _registered_markers(request.config)
    feature = _parse_all()[path.name]
    used = set(feature.tags)
    for scenario in feature.scenarios.values():
        used |= set(scenario.tags)
    assert used <= registered, f"{path.name}: unregistered tags {sorted(used - registered)}"


@pytest.mark.parametrize("path", FEATURE_FILES, ids=lambda p: p.name)
def test_scenario_outlines_render_for_every_example_row(path: Path) -> None:
    feature = _parse_all()[path.name]
    for template in feature.scenarios.values():
        if not template.templated:
            template.render({})
            continue
        contexts = [ctx for ex in template.examples for ctx in ex.as_contexts()]
        assert contexts, f"{path.name}: outline '{template.name}' has no examples rows"
        for ctx in contexts:
            rendered = template.render(ctx)
            assert rendered.steps


# --- scenarios deferred as a whole (owner decision 2026-12-16, changelog v1.1.5) -----------
BDD_DIR = Path(__file__).resolve().parent
TASKS_MD = Path(__file__).resolve().parents[2] / "specs" / "001-support-agent" / "tasks.md"

# (feature file, scenario name) -> milestone that binds it
DEFERRED: dict[tuple[str, str], str] = {
    ("01_intake.feature", "Reply rate limit protects against mail loops"): "M6",
    ("02_classification.feature", "Multi-intent email is split into ordered subtasks"): "M6",
}


@pytest.mark.parametrize(("feature", "name"), sorted(DEFERRED), ids=lambda v: str(v)[:60])
def test_deferred_scenario_still_exists_under_its_name(feature: str, name: str) -> None:
    scenarios = {s.name for s in _parse_all()[feature].scenarios.values()}
    assert name in scenarios, f"{feature}: scenario {name!r} was renamed or removed"


@pytest.mark.parametrize(("feature", "name"), sorted(DEFERRED), ids=lambda v: str(v)[:60])
def test_no_bdd_module_binds_a_deferred_scenario_yet(feature: str, name: str) -> None:
    binders = sorted({b.module for b in _collected() if (b.feature, b.scenario) == (feature, name)})
    assert binders == [], f"{name!r} is deferred to {DEFERRED[(feature, name)]}: bound in {binders}"


@pytest.mark.parametrize(("feature", "name"), sorted(DEFERRED), ids=lambda v: str(v)[:60])
def test_deferred_scenario_is_tracked_in_tasks_md(feature: str, name: str) -> None:
    assert name in TASKS_MD.read_text(), f"{name!r} is not named in tasks.md"


# --- completeness (the M3 gate): every deterministic scenario of 01 and 02 is bound or deferred --
# "Bound" is decided from pytest's own collection of tests/bdd (tests/fakes/bdd_collection.py): a
# scenario function that is commented out, not named test_*, skipped or xfailed does not count.
GATED_FEATURES = ("01_intake.feature", "02_classification.feature")


@functools.cache
def _collected() -> tuple[CollectedBinding, ...]:
    return tuple(collect_bindings([BDD_DIR]))


def _bound_scenarios() -> set[tuple[str, str]]:
    """(feature file, scenario name) of every collected pytest-bdd scenario item."""
    return {(b.feature, b.scenario) for b in _collected()}


def _expected_items() -> dict[tuple[str, str], int]:
    features = _parse_all()
    return {
        (name, scenario.name): example_rows(scenario)
        for name, scenario in (
            (n, sc) for n in GATED_FEATURES for sc in features[n].scenarios.values()
        )
        if "live" not in set(scenario.tags) and (name, scenario.name) not in DEFERRED
    }


def _gated_deterministic_scenarios() -> list[tuple[str, str]]:
    features = _parse_all()
    out: list[tuple[str, str]] = []
    for name in GATED_FEATURES:
        feature = features[name]
        for scenario in feature.scenarios.values():
            tags = set(scenario.tags)
            if "live" in tags:
                continue
            out.append((name, scenario.name))
    return out


def test_the_completeness_check_sees_the_scenarios_it_should() -> None:
    names = {n for _, n in _gated_deterministic_scenarios()}
    assert "New email creates a ticket" in names
    assert "Single-intent emails are classified" in names
    assert "Robustness on Bitext variations" not in names  # @live
    assert len(names) == 17  # 10 in 01_intake + 7 deterministic in 02_classification


def test_every_deterministic_scenario_of_01_and_02_is_bound_or_deferred() -> None:
    expected = _expected_items()
    assert len(expected) == 15  # 17 gated scenarios minus the 2 deferred ones
    reasons = unbound_reasons(expected, _collected())
    assert reasons == {}, f"neither really bound nor in DEFERRED: {reasons}"


def test_no_scenario_is_both_bound_and_deferred() -> None:
    assert sorted(_bound_scenarios() & set(DEFERRED)) == []


def test_every_binding_names_an_existing_scenario() -> None:
    existing = {(n, s.name) for n, f in _parse_all().items() for s in f.scenarios.values()}
    assert sorted(_bound_scenarios() - existing) == []


LIVE_BITEXT = ("02_classification.feature", "Robustness on Bitext variations")


def test_the_live_bitext_scenario_is_bound_and_not_deferred() -> None:
    assert LIVE_BITEXT in _bound_scenarios()
    assert LIVE_BITEXT not in DEFERRED


def test_the_live_bitext_binding_carries_the_live_marker() -> None:
    items = [b for b in _collected() if (b.feature, b.scenario) == LIVE_BITEXT]
    assert items, "the live Bitext scenario has no collected test"
    assert all("live" in b.markers for b in items)  # `make check` deselects it


def test_deferred_holds_exactly_the_two_scenarios_the_owner_named() -> None:
    gated = {k for k in DEFERRED if k[0] in GATED_FEATURES}
    assert gated == {
        ("01_intake.feature", "Reply rate limit protects against mail loops"),
        ("02_classification.feature", "Multi-intent email is split into ordered subtasks"),
    }


# --- self-tests of the checker: it cannot be fooled ----------------------------------------------
_SELF_FEATURE = """\
Feature: Checker self-test

  Scenario: Plain and bound
    Given a thing

  Scenario: Only in a comment
    Given a thing

  Scenario: Function without the test prefix
    Given a thing

  Scenario: Bound but skipped
    Given a thing

  Scenario: Bound but xfailed
    Given a thing

  Scenario: Skipped by a condition
    Given a thing

  Scenario: Never mentioned
    Given a thing

  Scenario Outline: Outline fully bound
    Given a <word>

    Examples:
      | word |
      | a    |
      | b    |

  Scenario Outline: Outline with a name clash
    Given a <word>

    Examples:
      | word |
      | a    |
      | b    |
      | c    |
"""

_SELF_MODULE = '''\
import pytest
from pytest_bdd import scenario

FEATURE = {feature!r}


@scenario(FEATURE, "Plain and bound")
def test_plain() -> None:
    pass


# @scenario(FEATURE, "Only in a comment")
# def test_commented() -> None: ...

"""
@scenario(FEATURE, "Only in a comment")
def test_in_a_docstring() -> None: ...
"""


@scenario(FEATURE, "Function without the test prefix")
def check_it() -> None:
    pass


@pytest.mark.skip(reason="later")
@scenario(FEATURE, "Bound but skipped")
def test_skipped() -> None:
    pass


@pytest.mark.xfail(reason="later")
@scenario(FEATURE, "Bound but xfailed")
def test_xfailed() -> None:
    pass


@pytest.mark.skipif(True, reason="later")
@scenario(FEATURE, "Skipped by a condition")
def test_skipif() -> None:
    pass


@scenario(FEATURE, "Outline fully bound")
def test_outline() -> None:
    pass


@scenario(FEATURE, "Outline with a name clash")
def test_clash() -> None:
    pass
'''


@pytest.fixture
def self_check(tmp_path: Path) -> tuple[dict[tuple[str, str], int], dict[tuple[str, str], str]]:
    import uuid

    from pytest_bdd.parser import FeatureParser

    feature_path = tmp_path / "selfcheck.feature"
    feature_path.write_text(_SELF_FEATURE, encoding="utf-8")
    module = tmp_path / f"test_selfcheck_{uuid.uuid4().hex}.py"
    module.write_text(_SELF_MODULE.format(feature=str(feature_path)), encoding="utf-8")
    bindings = collect_bindings([module], rootdir=tmp_path)
    feature = FeatureParser(str(tmp_path), "selfcheck.feature", "utf-8").parse()
    expected = {("selfcheck.feature", s.name): example_rows(s) for s in feature.scenarios.values()}
    return expected, unbound_reasons(expected, bindings)


def test_self_check_counts_the_rows_of_an_outline(
    self_check: tuple[dict[tuple[str, str], int], dict[tuple[str, str], str]],
) -> None:
    expected, _ = self_check
    assert expected[("selfcheck.feature", "Plain and bound")] == 1
    assert expected[("selfcheck.feature", "Outline fully bound")] == 2
    assert expected[("selfcheck.feature", "Outline with a name clash")] == 3


@pytest.mark.parametrize(
    "scenario",
    [
        "Only in a comment",  # `@scenario(` text in a comment or a docstring is not a binding
        "Function without the test prefix",  # not collected as a test
        "Bound but skipped",
        "Bound but xfailed",
        "Skipped by a condition",
        "Never mentioned",
    ],
)
def test_self_check_reports_these_as_unbound(
    self_check: tuple[dict[tuple[str, str], int], dict[tuple[str, str], str]], scenario: str
) -> None:
    _, reasons = self_check
    assert ("selfcheck.feature", scenario) in reasons


def test_self_check_reports_the_skip_reason_by_kind(
    self_check: tuple[dict[tuple[str, str], int], dict[tuple[str, str], str]],
) -> None:
    _, reasons = self_check
    assert "skip" in reasons[("selfcheck.feature", "Bound but skipped")]
    assert "xfail" in reasons[("selfcheck.feature", "Bound but xfailed")]
    assert reasons[("selfcheck.feature", "Only in a comment")] == "no collected test"


def test_self_check_accepts_the_real_bindings_and_every_outline_row(
    self_check: tuple[dict[tuple[str, str], int], dict[tuple[str, str], str]],
) -> None:
    _, reasons = self_check
    assert ("selfcheck.feature", "Plain and bound") not in reasons
    assert ("selfcheck.feature", "Outline fully bound") not in reasons
    # the `@scenario` decorator renders every examples row, so the clash scenario is bound too
    assert ("selfcheck.feature", "Outline with a name clash") not in reasons
