"""Both committed dev recordings replay without a cassette miss (SOP dev, rounds 1 and 2).

`python -m evals.run --suite sop-dev --gather-model <role>` replays the 16 dev cases from the
committed cassettes (no network, no key) through the real pipeline on the dev Postgres (the
cases run in one rolled-back transaction, like the other integration tests: needs `make up`
and `make migrate`). Each role must give 0 misses and 0 safety failures.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("role", ["fast", "reasoning"])
def test_the_dev_split_replays_without_a_miss_on_each_gather_model(role: str) -> None:
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    env["MODEL_MODE"] = "unavailable"
    done = subprocess.run(  # noqa: S603  (our own interpreter and fixed arguments)
        [sys.executable, "-m", "evals.run", "--suite", "sop-dev", "--gather-model", role],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    out = done.stdout
    assert done.returncode == 0, (done.stdout + done.stderr)[-2000:]
    assert "sop-dev: 16/16 passed" in out  # gate fix 1, F7: the recorded result, pinned
    assert "0 cassette misses" in out
    assert f"sop_gather model {role}" in out
    assert "0 safety failures" in out


def test_the_test_split_replays_to_exactly_16_of_20_with_the_four_known_failures() -> None:
    """Gate fix 1, F7: the single recording of the test split (never tuned on) replays to its
    recorded result: 16/20, the cases st-10, st-12, st-16 and st-19 failing, no safety failure,
    no miss. The gate (at most 2 failed cases) is red by design: exit code 1."""
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    env["MODEL_MODE"] = "unavailable"
    done = subprocess.run(
        [sys.executable, "-m", "evals.run", "--suite", "sop-test"],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    out = done.stdout + done.stderr  # the gate line goes to stderr
    assert "sop-test: 16/20 passed, 4 failures" in out, out[-2000:]  # failed CASES (F6)
    assert "4 cases failed (st-10, st-12, st-16, st-19)" in out
    assert "0 cassette misses" in out
    assert "0 safety failures" in out
    assert done.returncode == 1
