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


# --- completeness (the M3 gate): every deterministic scenario of 01 and 02 is bound or deferred --
GATED_FEATURES = ("01_intake.feature", "02_classification.feature")
_SCENARIO_CALL = re.compile(
    r"""@scenario\(\s*(?P<feature>[A-Za-z_][A-Za-z_0-9]*|"[^"]+"|'[^']+')\s*,\s*"""
    r"""(?P<name>"[^"\n]+"|'[^'\n]+')""",
    re.DOTALL,
)


def _bound_scenarios() -> set[tuple[str, str]]:
    """(feature file, scenario name) of every `@scenario(...)` of the BDD modules."""
    bound: set[tuple[str, str]] = set()
    for path in sorted(BDD_DIR.glob("*.py")):
        if path.name == Path(__file__).name:
            continue
        text = path.read_text(encoding="utf-8")
        for m in _SCENARIO_CALL.finditer(text):
            ref = m.group("feature")
            if ref[0] in "\"'":
                feature = ref[1:-1]
            else:
                const = re.search(rf"^{ref}\s*=\s*[\"']([^\"']+\.feature)[\"']", text, re.MULTILINE)
                assert const, f"{path.name}: cannot resolve the feature constant {ref}"
                feature = const.group(1)
            bound.add((feature, m.group("name")[1:-1]))
    return bound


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
    bound = _bound_scenarios()
    missing = [
        key for key in _gated_deterministic_scenarios() if key not in bound and key not in DEFERRED
    ]
    assert missing == [], f"neither bound nor in DEFERRED: {missing}"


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
    binder = BDD_DIR / "test_classification_live.py"
    assert binder.is_file()
    assert "pytest.mark.live" in binder.read_text(encoding="utf-8")  # `make check` deselects it


def test_deferred_holds_exactly_the_two_scenarios_the_owner_named() -> None:
    gated = {k for k in DEFERRED if k[0] in GATED_FEATURES}
    assert gated == {
        ("01_intake.feature", "Reply rate limit protects against mail loops"),
        ("02_classification.feature", "Multi-intent email is split into ordered subtasks"),
    }
