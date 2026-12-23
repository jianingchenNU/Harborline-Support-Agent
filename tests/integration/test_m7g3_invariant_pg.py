# ruff: noqa: F811, F401
"""M7 gate round 3, the permanent invariant test over random sequences of mails and actions on
one ticket. The invariant and its three exceptions: `fakes.m7g3_sequences`.

A fixed set of seeds runs here. A larger run, for a gate:

    M7G3_SEEDS=0:5000 M7G3_LOG=/tmp/seq.jsonl python -m scripts.test_db pytest --workers 8 \\
        --dist load -- -q tests/integration/test_m7g3_invariant_pg.py

A violation is reported with the shortest sequence found for it; `M7G3_STEPS=a,b,c` (with
`M7G3_SEEDS=0:1`) replays one."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from fakes.m7g3_sequences import Outcome, play, scripted, seeded, shortest
from fakes.m54b_env import SigningKeys
from fakes.m54b_fixtures import signing_keys

pytestmark = pytest.mark.integration

FIRST, _, LAST = os.environ.get("M7G3_SEEDS", "0:60").partition(":")
SEEDS = range(int(FIRST), int(LAST))


def _record(log: Path, seed: int, outcome: Outcome) -> None:
    line = {
        "seed": seed,
        "steps": outcome.steps,
        "seen": list(outcome.seen),
        "violation": None if outcome.violation is None else str(outcome.violation),
    }
    with log.open("a") as out:
        out.write(json.dumps(line) + "\n")


@pytest.mark.parametrize("seed", SEEDS)
async def test_no_message_is_forgotten(
    tmp_path: Path, signing_keys: SigningKeys, seed: int
) -> None:
    given = os.environ.get("M7G3_STEPS")
    choose = scripted(given.split(",")) if given else seeded(seed)
    outcome = await play(tmp_path, signing_keys, choose)
    log = os.environ.get("M7G3_LOG")
    if outcome.violation is not None:
        outcome = await shortest(tmp_path, signing_keys, outcome)
    if log:
        _record(Path(log), seed, outcome)
    assert outcome.violation is None, f"seed {seed}: {outcome.steps}\n{outcome.violation}"


async def test_a_later_answered_message_blocks_the_release_of_an_approved_reply(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    """The known limit of the owner's rule `newer_message` (plan §3.1 item 5, M8.9), kept as a
    fixed sequence so that a change of the behaviour shows: the claim waits for approval, the
    order question after it is answered by itself, the approved claim's reply is held and its
    release is refused. The ticket stays with a person."""
    steps = ["claim_l0", "clean_l1", "approve"]
    outcome = await play(tmp_path, signing_keys, scripted(steps))
    assert outcome.violation is None, str(outcome.violation)
    assert outcome.steps == steps
    assert "later_buyer_message_blocks" in outcome.seen


# M7 gate round 4, S1: a released reply that was not sent yet, and a later one is released
S1 = {
    "job_after_the_next_message": [
        "clean_l0", "release_unrun", "clean_l0", "late_job", "release",
    ],
    "job_after_the_next_release": [
        "clean_l0", "release_unrun", "clean_l0", "release", "late_job",
    ],
    "then_a_clarifying_question": [
        "clean_l0", "release_unrun", "question_l0", "late_job", "release",
    ],
}  # fmt: skip


@pytest.mark.parametrize("name", S1)
async def test_a_released_reply_not_sent_yet_is_not_forgotten(
    tmp_path: Path, signing_keys: SigningKeys, name: str
) -> None:
    outcome = await play(tmp_path, signing_keys, scripted(S1[name]))
    assert outcome.violation is None, f"{outcome.steps}\n{outcome.violation}"
    assert outcome.steps == S1[name]
