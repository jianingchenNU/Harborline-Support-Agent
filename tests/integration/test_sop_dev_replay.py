"""Both committed dev recordings replay without a cassette miss (SOP dev, rounds 1 and 2).

`python -m evals.run --suite sop-dev --gather-model <role>` replays the dev cases from the
committed cassettes (16 recorded in round 1; all 19 once sd-17..sd-19 are recorded with both
models) through the real pipeline on the dev Postgres (the cases run in one rolled-back
transaction, like the other integration tests: needs `make up` and `make migrate`; no network,
no key). Each role must give 0 misses and 0 safety failures.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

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


# --- gate fix 2, R7: the committed result file equals a fresh replay's per-case outcome ---------
def replay_results(tmp_path: Path, *args: str) -> dict[str, Any]:
    """Replay a suite from the committed cassettes and read the per-case results it wrote
    (`--results-out`); a non-zero exit is the gate or a miss, the file is written regardless."""
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    env["MODEL_MODE"] = "unavailable"
    out = tmp_path / "results.json"
    done = subprocess.run(  # noqa: S603  (our own interpreter and fixed arguments)
        [sys.executable, "-m", "evals.run", *args, "--results-out", str(out)],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert out.is_file(), (done.stdout + done.stderr)[-2000:]
    data: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
    return data


def per_case(results: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Passed, failed dimensions and safety codes per case (the free-text note is not compared)."""
    return {
        case: {k: outcome[k] for k in ("passed", "failed", "safety")}
        for case, outcome in results["cases"].items()
    }


@pytest.mark.parametrize(
    ("stem", "args"),
    [
        ("2026-12-20-sop-dev-fast", ("--suite", "sop-dev", "--gather-model", "fast")),
        ("2026-12-20-sop-dev-reasoning", ("--suite", "sop-dev", "--gather-model", "reasoning")),
        ("2026-12-20-sop-test", ("--suite", "sop-test")),
    ],
)
def test_the_committed_result_file_equals_a_fresh_replay_of_its_cassettes(
    tmp_path: Path, stem: str, args: tuple[str, ...]
) -> None:
    committed = json.loads((REPO / "evals" / "results" / f"{stem}.json").read_text("utf-8"))
    fresh = per_case(replay_results(tmp_path, *args))
    expected = per_case(committed)
    assert expected, stem
    assert {case: fresh.get(case) for case in expected} == expected
