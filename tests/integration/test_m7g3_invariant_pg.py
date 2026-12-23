# ruff: noqa: F811, F401
"""M7 gate round 3, the permanent invariant test over random sequences of mails and actions on
one ticket. The invariant and its three exceptions: `fakes.m7g3_sequences`.

THIS TEST IS A NET: it finds combinations nobody thought of. The single fixes are protected by
their dedicated tests (`test_m7g1*` to `test_m7g4*`); a fixed sequence here does not replace one.
Not generated yet (M8.9): handoffs at L1, a refused or crashed send inside the graph, low
confidence, a schema error, injection, a contact of another buyer, an outsider's HUMAN or legal
mail.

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


# the fixes of rounds 1 to 3, one sequence each
EARLIER = {
    "review_exit_and_held_again_in_review": ["model_outage", "clean_l0", "release"],
    "same_model_reason_twice": ["model_outage", "model_outage", "clean_l1"],
    "action_blocked_brought_the_ticket": ["claim_l0", "blocked", "clean_l0", "release"],
    "rejected_brought_the_ticket": ["claim_l0", "reject", "clean_l0", "release"],
    "graph_send_over_a_held_reply": ["claim_l1", "clean_l0", "approve"],
    "handoff_of_an_earlier_message": [
        "clean_l0", "handoff_missing_data", "clean_l0", "release",
    ],
    "graph_send_over_a_handoff": ["claim_l1", "handoff_missing_data", "approve"],
    "refused_release": ["clean_l0", "release_refused", "clean_l0", "release"],
    "uncertain_release": ["clean_l0", "release_crash", "clean_l0", "release"],
    "cut_off_release": ["clean_l0", "release_cut", "clean_l0", "release"],
    "lookup_outage_on_a_resolved_ticket": ["clean_l1", "lookup_outage"],
    "lookup_outage_while_awaiting_the_customer": ["question_l1", "lookup_outage"],
}  # fmt: skip


@pytest.mark.parametrize("name", EARLIER)
async def test_an_earlier_fix_holds(tmp_path: Path, signing_keys: SigningKeys, name: str) -> None:
    outcome = await play(tmp_path, signing_keys, scripted(EARLIER[name]))
    assert outcome.violation is None, f"{outcome.steps}\n{outcome.violation}"
    assert outcome.steps == EARLIER[name]
