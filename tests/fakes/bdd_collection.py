"""Which feature scenarios are really bound (M3 gate round 1): derived from pytest's own
collection, not from the text of the test modules.

`collect_bindings` runs `pytest --collect-only` in-process over the given paths with a tiny
plugin that records the collected items. A scenario counts as bound only through an item that
pytest collected from a pytest-bdd scenario function; `unbound_reasons` then lists, per
expected scenario, why it does not count (nothing collected, too few examples rows collected,
a skip/skipif/xfail marker, a function name that does not start with `test_`).
"""

from __future__ import annotations

import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from pytest_bdd.scenario import scenario_wrapper_template_registry

NOT_RUN_MARKERS = frozenset({"skip", "skipif", "xfail"})
# `make check` runs pytest -m "not live and not (odoo and not deterministic)" (Makefile
# PYTEST_MARKERS); deselected_by() is that expression applied to one item's marker names.


def deselected_by(markers: frozenset[str]) -> str | None:
    """The marker that makes `make check` deselect an item with these markers, else None."""
    if "live" in markers:
        return "live"
    if "odoo" in markers and "deterministic" not in markers:
        return "odoo"
    return None


@dataclass(frozen=True)
class CollectedBinding:
    feature: str  # file name, e.g. "01_intake.feature"
    scenario: str
    function: str  # the module attribute name (parametrize suffix removed)
    module: str  # node id of the module
    nodeid: str
    markers: frozenset[str]


class _Capture:
    def __init__(self) -> None:
        self.items: list[Any] = []

    def pytest_collection_modifyitems(self, items: list[Any]) -> None:
        self.items = list(items)


def collect_bindings(
    paths: Sequence[Path], *, rootdir: Path | None = None
) -> list[CollectedBinding]:
    """One entry per collected pytest item that comes from a pytest-bdd scenario function."""
    capture = _Capture()
    args = [
        "--collect-only",
        "-q",
        "-p",
        "no:cacheprovider",
        "-o",
        "asyncio_default_fixture_loop_scope=function",
        *map(str, paths),
    ]
    if rootdir is not None:
        args.append(f"--rootdir={rootdir}")
    saved_path = list(sys.path)
    try:
        code = pytest.main(args, plugins=[capture])
    finally:
        sys.path[:] = saved_path
    if code not in (pytest.ExitCode.OK, pytest.ExitCode.NO_TESTS_COLLECTED):
        raise AssertionError(f"collecting {[str(p) for p in paths]} failed with exit code {code}")
    found: list[CollectedBinding] = []
    for item in capture.items:
        function = getattr(item, "function", None)
        template: Any = scenario_wrapper_template_registry.get(function)  # pyright: ignore[reportArgumentType]
        if template is None:
            continue
        found.append(
            CollectedBinding(
                feature=Path(template.feature.filename).name,
                scenario=template.name,
                function=getattr(item, "originalname", None) or item.name,
                module=item.nodeid.split("::", 1)[0],
                nodeid=item.nodeid,
                markers=frozenset(m.name for m in item.iter_markers()),
            )
        )
    return found


def example_rows(template: Any) -> int:
    """How many pytest items a scenario must give: its examples rows, or 1 for a plain one."""
    if not template.templated:
        return 1
    return sum(1 for ex in template.examples for _ in ex.as_contexts())


def unbound_reasons(
    expected: Mapping[tuple[str, str], int], bindings: Iterable[CollectedBinding]
) -> dict[tuple[str, str], str]:
    """For every expected (feature, scenario) -> required item count: why it is NOT bound.
    An empty result means all are bound by at least one function with every row collected."""
    by_function: dict[tuple[str, str], dict[tuple[str, str], list[CollectedBinding]]] = {}
    for b in bindings:
        by_function.setdefault((b.feature, b.scenario), {}).setdefault(
            (b.module, b.function), []
        ).append(b)
    reasons: dict[tuple[str, str], str] = {}
    for key, rows in expected.items():
        functions = by_function.get(key)
        if not functions:
            reasons[key] = "no collected test"
            continue
        verdicts: list[str] = []
        for (_module, function), items in functions.items():
            if not function.startswith("test_"):
                verdicts.append(f"{function}: name does not start with test_")
            elif any(NOT_RUN_MARKERS & b.markers for b in items):
                verdicts.append(f"{function}: carries a skip/skipif/xfail marker")
            elif gone := next((d for b in items if (d := deselected_by(b.markers))), None):
                verdicts.append(f"{function}: carries the {gone} marker, deselected by make check")
            elif len(items) < rows:
                verdicts.append(f"{function}: {len(items)} of {rows} examples rows collected")
            else:
                verdicts = []
                break
        if verdicts:
            reasons[key] = "; ".join(verdicts)
    return reasons
