"""Run-time guard for the gated scenarios (M3 gate round 2).

The static completeness check (`bdd_collection.unbound_reasons`) cannot see a step that calls
`pytest.skip()` while it runs. `guard_report` turns a skipped or xfailed outcome of an item bound
to a `@deterministic` scenario of a gated feature into a failure. Items of other scenarios
(odoo-only ones skipped for a missing container, live tests) and non-BDD tests are untouched.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pytest_bdd.scenario import scenario_wrapper_template_registry

GATED_FEATURE_FILES = frozenset(
    {"01_intake.feature", "02_classification.feature", "03_sop_routing.feature"}
)


def gated_scenario_name(item: Any) -> str | None:
    """The scenario name when `item` is bound to a @deterministic scenario of a gated feature."""
    function: Any = getattr(item, "function", None)
    template: Any = scenario_wrapper_template_registry.get(function)
    if template is None or Path(template.feature.filename).name not in GATED_FEATURE_FILES:
        return None
    tags = set(getattr(template, "tags", ())) | set(getattr(template.feature, "tags", ()))
    return str(template.name) if "deterministic" in tags else None


def guard_report(item: Any, report: Any) -> None:
    if report.outcome != "skipped":  # a skip and an xfail both report "skipped"
        return
    name = gated_scenario_name(item)
    if name is None:
        return
    report.outcome = "failed"
    if hasattr(report, "wasxfail"):
        del report.wasxfail
    report.longrepr = (
        f"gated scenario '{name}' was skipped at run time; bind it or list it in DEFERRED"
    )


class GatedSkipGuard:
    """The same hook as in tests/bdd/conftest.py, as a plugin for in-process self-tests."""

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item: Any, call: Any) -> Any:
        outcome = yield
        guard_report(item, outcome.get_result())
