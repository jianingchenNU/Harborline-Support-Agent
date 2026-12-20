"""Gate fix 2, owner ruling R3 (st-12): an unstated `requested_resolution` is recorded as
`unspecified` by code, so the credit-note default applies.

Ruling R3 (quoted): "st-12 (requested_resolution extracted differently): this field decides the
proposed action for claims of USD 500 or more. Find out why it differed. If it is a real
extraction error, fix it as a bug with deterministic tests and new DEV cases for
requested_resolution above and below USD 500; do not touch or re-record the test split."

Diagnosis: the email states no resolution; the model left the fact out. `requested_resolution`
is a required fact of the claims SOPs, so the missing value ended `needs_info` before
`agent.sop.facts.requested_resolution` (which maps "nothing" to the credit-note default) was
reached. A claim of USD 500 or more with photos and a silent buyer must propose the credit note
(owner ruling 2: credit note is the default resolution), not ask for information.

Interface fixed for the implementer:
- when a claims SOP wanted `requested_resolution` and `sop_extract` got no statement for it (the
  fact absent, `null`, or blank) the run stores the fact `unspecified` (code, not model output);
  a stated value (refund, credit note, anything else) is kept as stated; no other SOP and no
  other fact gets a default; a failed extraction (model unavailable) still ends
  `model_unavailable`;
- `packages/agent/prompts/sop_extract.md` STAYS version 5: the cassette key includes the system
  prompt, so any prompt change would make every recorded extraction call a miss. The fix is code
  alone.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent.prompt_files import load_prompt
from fakes.intake_env import IntakeEnv
from fakes.m52b_claims_env import arm_claim, buyer_facts, claim_row, process_claim
from fakes.sop_env import RecordingMcp, assert_parked

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def mcp(tmp_path: Any) -> RecordingMcp:
    return RecordingMcp(tmp_path)


def silent(qty: int, **blank: Any) -> dict[str, Any]:
    """What a model returns for a buyer who states no resolution: the fact left out (or null)."""
    facts = buyer_facts(qty)
    del facts["requested_resolution"]
    facts.update(blank)
    return facts


def types(run: Any) -> list[str]:
    return [a["action_type"] for a in run.proposed_actions]


async def claim_first_then_money(
    intake: IntakeEnv, mcp: RecordingMcp, facts: dict[str, Any]
) -> tuple[Any, Any]:
    """M5.4e, D-CLAIM-1 (m5b-plan §4.7): round 0 of a run with no claim proposes only
    `create_claim` (`follow_up == "money"`); once the claim exists (the follow-up round reads
    it, `tests/integration/test_m54e_claim_first_pg.py`) the SOP proposes the money action on
    it, chosen exactly as before (owner ruling 2 and the st-12 fix). Returns the two runs."""
    arm_claim(mcp)
    first = await process_claim(intake, mcp, facts=facts)
    assert types(first) == ["create_claim"]
    assert first.proposed_actions[0]["follow_up"] == "money"
    arm_claim(mcp, claims=[claim_row()])  # the claim now exists in the ERP
    second = await process_claim(intake, mcp, facts=facts)
    return first, second


@pytest.mark.parametrize(
    "facts_of",
    [
        lambda: silent(12),
        lambda: silent(12, requested_resolution=None),
        lambda: silent(12, requested_resolution="   "),
    ],
    ids=["left_out", "null", "blank"],
)
async def test_from_usd_500_a_silent_buyer_gets_the_credit_note_not_needs_info(
    intake: IntakeEnv, mcp: RecordingMcp, facts_of: Any
) -> None:
    arm_claim(mcp, claims=[claim_row()])
    run = await process_claim(intake, mcp, facts=facts_of())  # 12 x EUR 50 = USD 660
    assert run.sop_results[0]["facts"]["requested_resolution"] == "unspecified"
    assert run.sop_results[0]["review_reason"] is None
    assert types(run) == ["issue_credit_note"]
    assert_parked(run)  # M5.4c: parked at the interrupt (was human_review/action_proposed)
    assert run.mcp.write_calls == []


async def test_from_usd_500_a_silent_buyer_without_a_claim_gets_claim_and_credit_note(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    first, run = await claim_first_then_money(intake, mcp, silent(12))
    assert types(run) == ["issue_credit_note"]
    assert run.proposed_actions[0]["payload"]["claim_id"] == "CLM-2026-0007"
    assert first.sop_results[0]["facts"]["requested_resolution"] == "unspecified"
    assert run.sop_results[0]["facts"]["requested_resolution"] == "unspecified"


async def test_below_usd_500_a_silent_buyer_gets_the_credit_note(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    _, run = await claim_first_then_money(intake, mcp, silent(3))
    assert types(run) == ["issue_credit_note"]
    assert run.proposed_actions[0]["payload"]["claim_id"] == "CLM-2026-0007"
    assert run.sop_results[0]["facts"]["requested_resolution"] == "unspecified"


async def test_a_stated_refund_from_usd_500_is_still_proposed_as_a_refund(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    facts = buyer_facts(12, resolution="a refund please")
    first, run = await claim_first_then_money(intake, mcp, facts)
    assert types(run) == ["issue_refund"]
    assert run.proposed_actions[0]["payload"]["claim_id"] == "CLM-2026-0007"
    assert first.sop_results[0]["facts"]["requested_resolution"] == "a refund please"
    assert run.sop_results[0]["facts"]["requested_resolution"] == "a refund please"  # as stated


async def test_a_stated_refund_below_usd_500_stays_a_credit_note(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    _, run = await claim_first_then_money(intake, mcp, buyer_facts(4, resolution="refund"))
    assert types(run) == ["issue_credit_note"]
    assert run.proposed_actions[0]["payload"]["claim_id"] == "CLM-2026-0007"


async def test_the_model_answering_unspecified_is_the_same_as_leaving_it_out(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    arm_claim(mcp, claims=[claim_row()])
    run = await process_claim(intake, mcp, facts=buyer_facts(12, resolution="unspecified"))
    assert types(run) == ["issue_credit_note"]
    assert run.sop_results[0]["facts"]["requested_resolution"] == "unspecified"


async def test_the_default_is_for_requested_resolution_only(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    """A claim whose lines the buyer did not state still asks for them (no default there)."""
    arm_claim(mcp)
    facts = silent(12)
    del facts["claim_lines"]
    run = await process_claim(intake, mcp, facts=facts)
    assert run.proposed_actions == []
    assert run.sop_results[0]["review_reason"] == "needs_info"
    assert "claim_lines" not in run.sop_results[0]["facts"]


def test_the_extract_prompt_stays_version_5_so_recorded_cassettes_stay_replayable() -> None:
    """The cassette key includes the system prompt: any change to sop_extract.md would turn every
    recorded extraction call (both dev recordings and the single test recording) into a miss.
    The st-12 bug is fixed in code alone; the prompt's contradictory line is a known prompt issue
    left for the M8.6 / M6 prompt work."""
    assert load_prompt("sop_extract").version.split()[0] == "5"
