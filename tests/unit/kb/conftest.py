"""Fixtures for the KB tests. A missing kb/ fails every test that needs it (never skips)."""

from __future__ import annotations

from typing import Any

import pytest

from fakes.kb_docs import (
    KbDoc,
    load_documents,
    load_glossary,
    load_policies,
    load_statements,
)


@pytest.fixture(scope="session")
def kb_docs() -> list[KbDoc]:
    return load_documents()


@pytest.fixture(scope="session")
def statements() -> list[dict[str, Any]]:
    return load_statements()


@pytest.fixture(scope="session")
def glossary() -> list[str]:
    return load_glossary()


@pytest.fixture(scope="session")
def policies() -> dict[str, dict[str, Any]]:
    pol = load_policies()
    assert pol, "no policy files found"
    return pol


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Any:
    """A missing kb/ (AssertionError while loading a fixture) is a test FAILURE, not an error."""
    outcome = yield
    rep = outcome.get_result()
    if (
        rep.when == "setup"
        and rep.failed
        and call.excinfo is not None
        and call.excinfo.errisinstance(AssertionError)
    ):
        rep.when = "call"
