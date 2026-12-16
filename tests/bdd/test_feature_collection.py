"""Every features/*.feature file parses and is collected by pytest-bdd (no binding yet)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from pytest_bdd.feature import get_features
from pytest_bdd.parser import Feature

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
    pattern = re.compile(r"@scenario\(\s*[^)]*?[\"']" + re.escape(name) + r"[\"']", re.DOTALL)
    binders = [
        p.name
        for p in sorted(BDD_DIR.glob("*.py"))
        if p.name != Path(__file__).name and pattern.search(p.read_text())
    ]
    assert binders == [], f"{name!r} is deferred to {DEFERRED[(feature, name)]}: bound in {binders}"


@pytest.mark.parametrize(("feature", "name"), sorted(DEFERRED), ids=lambda v: str(v)[:60])
def test_deferred_scenario_is_tracked_in_tasks_md(feature: str, name: str) -> None:
    assert name in TASKS_MD.read_text(), f"{name!r} is not named in tasks.md"
