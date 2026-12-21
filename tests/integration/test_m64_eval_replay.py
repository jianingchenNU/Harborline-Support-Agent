"""M6.4: every new eval suite replays from the committed cassettes with no miss, and the replay
equals the committed measurement (a no-regression check; the committed results file is the
measurement, as for the SOP suites).

`python -m evals.run --suite <name> --results-out PATH` in a subprocess with MODEL_MODE=unavailable
and no key: no network, no model. Needs `make up` and `make migrate` for the suites that run the
graph (reply, KB end-to-end); the guard suites need nothing. A suite with no committed results file
fails here, naming the suite (the recording that produces it is the lead's, under the ledger).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from fakes.m64_env import latest_results

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
RESULTS = REPO / "evals" / "results"
SUITES = ["guard-dev", "guard-test", "reply-dev", "reply-test", "kb-e2e-dev", "kb-e2e-test"]


def committed(suite: str) -> Path:
    """The latest round of the latest date (`-r<n>` by number; `.json` is round 1)."""
    try:
        return latest_results(RESULTS, suite)
    except FileNotFoundError:
        pytest.fail(
            f"no committed results file for {suite}: record it (make test-live SUITE={suite})"
        )


def per_case(doc: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in sorted(doc["cases"].items())}


@pytest.mark.parametrize("suite", SUITES)
def test_the_suite_replays_without_a_miss_and_equals_the_measurement(
    suite: str, tmp_path: Path
) -> None:
    measured = json.loads(committed(suite).read_text(encoding="utf-8"))
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    env["MODEL_MODE"] = "unavailable"
    out = tmp_path / "replay.json"
    done = subprocess.run(  # noqa: S603  (our own interpreter and fixed arguments)
        [sys.executable, "-m", "evals.run", "--suite", suite, "--results-out", str(out)],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    text = done.stdout + done.stderr
    assert re.search(r"\b0 cassette misses\b", done.stdout), text[-2000:]
    assert done.returncode in (0, 1), text[-2000:]  # 1 only for failures as measured, never a miss
    replayed = json.loads(out.read_text(encoding="utf-8"))
    assert set(replayed["cases"]) == set(measured["cases"]), "same cases as the measurement"
    for case_id, entry in per_case(replayed).items():
        want = measured["cases"][case_id]
        got = {k: entry[k] for k in want if k in entry and k not in ("note",)}
        assert got == {k: want[k] for k in got}, f"{suite} {case_id} differs from the measurement"
