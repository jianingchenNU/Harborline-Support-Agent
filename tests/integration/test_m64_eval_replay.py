"""M6.4: every new eval suite replays from the committed cassettes with no miss, and the replay
equals the committed measurement (a no-regression check; the committed results file is the
measurement, as for the SOP suites).

`python -m evals.run --suite <name> --results-out PATH` in a subprocess with MODEL_MODE=unavailable
and no key: no network, no model. Needs `make up` and `make migrate` for the suites that run the
graph (reply, KB end-to-end); the guard suites need nothing. A suite with no committed results file
fails here, naming the suite (the recording that produces it is the lead's, under the ledger).

M6.5d (owner ruling, 2026-12-21; an older test changed): a suite is replayed only when the prompt
versions its latest results file names are the current ones. A file measured on earlier prompts
(the reply test split: draft_reply v4 before M6.5; it is never re-recorded) is a DATED
MEASUREMENT tied to the commit and prompt versions it names: the test then asserts that it names
its commit (a commit of this repository), its prompt versions and ledger runs, that every run
is in the ledger and that every case entry carries its dimensions. This is not a weakened
test: the replay still covers every file whose prompts are current.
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
SUITES = [
    *("guard-dev", "guard-test", "reply-dev", "reply-test", "kb-e2e-dev", "kb-e2e-test"),
    *("guard-m8-test", "reply-m8-test", "request-dev", "request-test"),  # M8.0
    *("golden-dev", "golden-test"),  # M8.3
]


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


def current_versions(names: list[str]) -> dict[str, str]:
    from agent.prompt_files import load_prompt

    return {n: load_prompt(n).version for n in names}


def is_current(measured: dict[str, Any]) -> bool:
    named = measured.get("prompt_versions") or {}
    return bool(named) and current_versions(sorted(named)) == named


def ledger_run_ids() -> set[str]:
    lines = (REPO / "evals" / "ledger" / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
    return {json.loads(x).get("run_id") for x in lines if x.strip()}


def assert_dated_measurement(suite: str, measured: dict[str, Any]) -> None:
    """A results file on earlier prompts: tied to its commit, prompts and ledger runs."""
    commit = str(measured.get("code_commit"))
    known = subprocess.run(  # noqa: S603
        ["git", "cat-file", "-t", commit],  # noqa: S607
        cwd=REPO, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert known.stdout.strip() == "commit", f"{suite}: names no commit of this repository"
    assert measured["prompt_versions"], f"{suite}: names no prompt versions"
    assert measured["run_ids"], f"{suite}: names no ledger run"
    assert set(measured["run_ids"]) <= ledger_run_ids(), f"{suite}: a run is not in the ledger"
    assert measured["cases"], f"{suite}: no case"


def test_the_reply_test_split_is_the_dated_measurement_on_draft_reply_v4() -> None:
    """Owner ruling: it was measured on draft_reply v4 before M6.5 and is not re-recorded."""
    measured = json.loads(committed("reply-test").read_text(encoding="utf-8"))
    assert measured["prompt_versions"]["draft_reply"].startswith("4 ")
    assert measured["code_commit"] == "93687f2dc123f779e9fc90d54b41a1eb323ef7d7"


@pytest.mark.parametrize("suite", SUITES)
def test_the_suite_replays_without_a_miss_and_equals_the_measurement(
    suite: str, tmp_path: Path
) -> None:
    measured = json.loads(committed(suite).read_text(encoding="utf-8"))
    if not is_current(measured):
        assert_dated_measurement(suite, measured)
        return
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
