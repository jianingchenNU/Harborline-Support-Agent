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
    assert "0 cassette misses" in out
    assert f"sop_gather model {role}" in out
    assert "0 safety failures" in out
