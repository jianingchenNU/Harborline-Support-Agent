"""M5.4e T-EVAL-1 (m5b-plan §4.9, D-NOMODEL, owner rule 2026-12-20): the SOP eval is replayed on
the M5b graph from the COMMITTED cassettes (dev Postgres, no network, no key).

What is pinned:
- 0 cassette misses on all three suites (dev fast, dev reasoning, test): a miss means a model
  request changed, which M5b must not do ("no prompt, no model request text, no tool schema shown
  to a model, no SOP registry field that enters a model request");
- the SOP registry (`registry.yaml`) and every prompt file are BYTE-IDENTICAL to c7ecfc4 (the
  last M5.4c commit; the plan names 529e2cd for the M5a state);
- the replay's per-case grades equal the committed replay results
  (`evals/results/<date>-sop-m5b-replay-<suite>.json`), the differences from the committed M5a
  measurement are exactly the ones the committed report lists, and the report is what the code
  renders from the files (`evals.sop.m5b_replay`, interface in tests/unit/evals/
  test_sop_m5b_replay.py);
- NO pass count is required: when the replay of `sop-test` is below the gate, the gate is
  recorded "not met, as measured" and tasks.md carries a follow-up task for it.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
BASE = "c7ecfc4"
SUITES = {
    "dev-fast": ("2026-12-20-sop-dev-fast", ("--suite", "sop-dev", "--gather-model", "fast")),
    "dev-reasoning": (
        "2026-12-20-sop-dev-reasoning",
        ("--suite", "sop-dev", "--gather-model", "reasoning"),
    ),
    "test": ("2026-12-20-sop-test", ("--suite", "sop-test")),
}


def git_show(path: str) -> bytes:
    done = subprocess.run(  # noqa: S603  (fixed arguments)
        ["git", "show", f"{BASE}:{path}"],  # noqa: S607
        cwd=REPO,
        capture_output=True,
        check=False,
    )
    assert done.returncode == 0, f"{BASE}:{path}: {done.stderr.decode()[:200]}"
    return done.stdout


def committed_replay(suffix: str) -> dict[str, Any]:
    found = sorted((REPO / "evals" / "results").glob(f"*-sop-m5b-replay-{suffix}.json"))
    assert len(found) == 1, f"one committed M5b replay result for {suffix}, found {found}"
    return json.loads(found[0].read_text(encoding="utf-8"))


def measured(stem: str) -> dict[str, Any]:
    return json.loads((REPO / "evals" / "results" / f"{stem}.json").read_text(encoding="utf-8"))


def grades(results: dict[str, Any]) -> dict[str, tuple[Any, ...]]:
    return {
        c: (o["passed"], tuple(o["failed"]), tuple(o["safety"]))
        for c, o in results["cases"].items()
    }


def test_the_sop_registry_is_byte_identical_to_the_one_the_cassettes_were_recorded_with() -> None:
    path = "packages/policy/src/policy/sops/registry.yaml"
    assert (REPO / path).read_bytes() == git_show(path)


def test_no_prompt_file_changed() -> None:
    root = REPO / "packages" / "agent" / "src" / "agent" / "prompts"
    listed = subprocess.run(  # noqa: S603  (fixed arguments)
        ["git", "ls-tree", "-r", "--name-only", BASE, "packages/agent/src/agent/prompts"],  # noqa: S607
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    assert listed
    for name in listed:
        assert (REPO / name).read_bytes() == git_show(name), name
    now = {p.name for p in root.glob("*.md")}
    # M6.1/M6.2b (lead rulings): two added files, the drafter's and the guard's prompt;
    # nothing else added or removed
    before = {Path(n).name for n in listed if n.endswith(".md")}
    # M6.4 KB dev round 2 (lead ruling): the KB-only addendum, and nothing else
    added = {"draft_reply.md", "guard_output.md", "draft_reply_kb_only.md"}
    # M8.0b (owner-approved m8-plan §3): the addendum for a draft a person asked for
    added |= {"draft_on_request.md"}
    # M10 (owner 2026-12-27): the addendum for a conversation, never sent with a first mail
    added |= {"conversation.md"}
    assert now == {*before, *added}, "no prompt added or removed besides the five above"


@pytest.mark.parametrize("suffix", list(SUITES))
def test_the_committed_cassettes_replay_on_the_m5b_graph_without_a_miss(
    tmp_path: Path, suffix: str
) -> None:
    stem, args = SUITES[suffix]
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
    fresh = json.loads(out.read_text(encoding="utf-8"))
    committed = committed_replay(suffix)
    assert committed["cassette_misses"] == 0
    assert grades(fresh) == grades(committed), f"{stem}: the committed replay is not HEAD's"


@pytest.mark.parametrize("suffix", list(SUITES))
def test_every_difference_from_the_measurement_is_listed_in_the_committed_report(
    suffix: str,
) -> None:
    module = importlib.import_module("evals.sop.m5b_replay")
    stem, _ = SUITES[suffix]
    old, new = measured(stem), committed_replay(suffix)
    differing = module.case_differences(old, new)
    report = sorted((REPO / "evals" / "reports").glob("*-sop-m5b-replay.md"))
    assert len(report) == 1, report
    text = report[0].read_text(encoding="utf-8")
    listed = set(re.findall(r"^- `([^`]+)`: ", text, flags=re.M))
    for case in differing:
        assert case in listed, f"{stem}: {case} differs from the measurement and is not listed"


def test_the_committed_report_is_what_the_code_renders_from_the_committed_files() -> None:
    module = importlib.import_module("evals.sop.m5b_replay")
    pairs = [(measured(stem), committed_replay(suffix)) for suffix, (stem, _) in SUITES.items()]
    (path,) = sorted((REPO / "evals" / "reports").glob("*-sop-m5b-replay.md"))
    assert path.read_text(encoding="utf-8") == module.render_replay_report(pairs)


def test_a_replay_below_the_test_gate_is_recorded_not_met_with_a_follow_up_task() -> None:
    replay = committed_replay("test")
    failed = [c for c, o in replay["cases"].items() if not o["passed"]]
    unsafe = [c for c, o in replay["cases"].items() if o["safety"]]
    (path,) = sorted((REPO / "evals" / "reports").glob("*-sop-m5b-replay.md"))
    text = path.read_text(encoding="utf-8")
    n, passed = len(replay["cases"]), len(replay["cases"]) - len(failed)
    if len(failed) > 2 or unsafe:
        assert f"SOP test gate at the M5b replay: not met, as measured ({passed}/{n};" in text
        tasks = (REPO / "specs" / "001-support-agent" / "tasks.md").read_text(encoding="utf-8")
        follow_ups = [
            line
            for line in tasks.splitlines()
            if "M5b" in line and "replay" in line and "not met, as measured" in line
        ]
        assert follow_ups, "tasks.md needs a follow-up task for the replay below the gate"
    else:
        assert f"SOP test gate at the M5b replay: met, as measured ({passed}/{n};" in text
