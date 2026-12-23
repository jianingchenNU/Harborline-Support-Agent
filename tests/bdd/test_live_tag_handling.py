"""`@live` tests are skipped by default; `--live` or RUN_LIVE=1 enables them."""

from __future__ import annotations

from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parents[1]
ROOT_CONFTEST = TESTS / "conftest.py"

MODULE = """
import pytest


@pytest.mark.live
def test_needs_real_model():
    assert True


def test_plain():
    assert True
"""


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    pytester.makeini(
        f"""
        [pytest]
        pythonpath = {TESTS}
        markers =
            deterministic: fake models
            live: real models
            odoo: needs odoo
            security: security
            chat: chat
            integration: services
        """
    )
    pytester.makeconftest(ROOT_CONFTEST.read_text(encoding="utf-8"))
    pytester.makepyfile(test_sample=MODULE)
    return pytester


def test_live_skipped_by_default(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RUN_LIVE", raising=False)
    result = project.runpytest_subprocess("-rs")
    result.assert_outcomes(passed=1, skipped=1)
    result.stdout.fnmatch_lines(["*SKIPPED*live*"])


def test_live_enabled_with_flag(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RUN_LIVE", raising=False)
    result = project.runpytest_subprocess("--live")
    result.assert_outcomes(passed=2)


def test_live_enabled_with_env(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RUN_LIVE", "1")
    result = project.runpytest_subprocess()
    result.assert_outcomes(passed=2)
