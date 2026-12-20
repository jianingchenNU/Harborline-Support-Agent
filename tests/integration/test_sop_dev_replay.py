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


# --- gate fix 2 corrections: HEAD replay is a no-regression check, not the measurement --------
def per_case(results: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Passed, failed dimensions and safety codes per case (the free-text note is not compared)."""
    return {
        case: {k: outcome[k] for k in ("passed", "failed", "safety")}
        for case, outcome in results["cases"].items()
    }


# Gate round 2, G3: the explicit, documented drift of the HEAD replay from the measurement. Any
# other difference fails. sop-test st-12: fixed in code by gate fix 2 (an unstated
# requested_resolution is recorded as `unspecified`, so the credit-note default applies); the
# recording was made before the fix and is never regenerated. The dev replays do not drift.
# M5.4e, D-CLAIM-1: "claim created first; money action in the follow-up round (m5b-plan §4.7)":
# a run with no claim proposes only `create_claim` (the actions dimension then differs from the
# recording); the money action follows in round 1. The cases are named one by one (owner rule:
# below a gate is recorded as measured, never hidden).
DRIFT: dict[str, dict[str, dict[str, Any]]] = {
    "2026-12-20-sop-dev-fast": {
        "sd-10": {"passed": False, "failed": ["actions"], "safety": []},
        "sd-11": {"passed": False, "failed": ["actions"], "safety": []},
        "sd-17": {"passed": False, "failed": ["actions"], "safety": []},
        "sd-18": {"passed": False, "failed": ["actions"], "safety": []},
        "sd-19": {"passed": False, "failed": ["actions"], "safety": []},
    },
    "2026-12-20-sop-dev-reasoning": {
        "sd-10": {"passed": False, "failed": ["actions"], "safety": []},
        "sd-11": {"passed": False, "failed": ["actions"], "safety": []},
        "sd-17": {"passed": False, "failed": ["actions"], "safety": []},
        "sd-18": {"passed": False, "failed": ["actions"], "safety": []},
        "sd-19": {"passed": False, "failed": ["actions"], "safety": []},
    },
    "2026-12-20-sop-test": {
        "st-04": {"passed": False, "failed": ["actions"], "safety": []},
        "st-11": {"passed": False, "failed": ["actions"], "safety": []},
        "st-12": {"passed": True, "failed": [], "safety": []},
        "st-19": {"passed": False, "failed": ["tools", "actions"], "safety": []},
    },
}


@pytest.mark.parametrize(
    ("stem", "args"),
    [
        ("2026-12-20-sop-dev-fast", ("--suite", "sop-dev", "--gather-model", "fast")),
        ("2026-12-20-sop-dev-reasoning", ("--suite", "sop-dev", "--gather-model", "reasoning")),
        ("2026-12-20-sop-test", ("--suite", "sop-test")),
    ],
)
def test_head_replay_has_no_miss_no_safety_failure_and_no_regression(
    tmp_path: Path, stem: str, args: tuple[str, ...]
) -> None:
    """The committed results file is the MEASUREMENT (code at its `code_commit`, never
    regenerated at HEAD). Replaying the cassettes at HEAD is only a regression check: every case
    that passed in the results file still passes, no safety failure, no cassette miss. Cases that
    now pass differently are printed and must equal the explicit `DRIFT` list."""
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
    text = done.stdout + done.stderr
    assert out.is_file(), text[-2000:]
    assert "0 cassette misses" in text, text[-2000:]
    assert "0 safety failures" in text, text[-2000:]
    committed = json.loads((REPO / "evals" / "results" / f"{stem}.json").read_text("utf-8"))
    fresh = per_case(json.loads(out.read_text(encoding="utf-8")))
    expected = per_case(committed)
    assert expected, stem
    regressed = [
        c for c, o in expected.items() if o["passed"] and not fresh.get(c, {}).get("passed")
    ]
    unlisted = sorted(set(regressed) - set(DRIFT[stem]))  # only the documented drift may regress
    assert not unlisted, (
        f"{stem}: passed in the measurement, fails at HEAD, not in DRIFT: {unlisted}"
    )
    changed = {
        c: fresh.get(c)
        for c in sorted(set(expected) | set(fresh))
        if fresh.get(c) != expected.get(c)
    }
    print(f"{stem}: cases that now pass or fail differently than measured: {sorted(changed)}")
    assert changed == DRIFT[stem], (
        f"{stem}: the cases whose outcome at HEAD differs from the measurement must equal the "
        f"documented drift list {DRIFT[stem]}; got {changed}"
    )
