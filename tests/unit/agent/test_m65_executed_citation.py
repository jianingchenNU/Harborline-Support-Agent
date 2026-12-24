# ruff: noqa: E501
"""M6.5 defect found by the demo: an executed action is a citable fact (owner ruling 5's principle,
lead ruling 2026-12-22). The drafter cites `executed:issue_credit_note`; `known_ids` had no executed
ids, the citation repair asked again without it and the guard then found "We have issued a credit
note of GBP 469.44" unsupported (the evidence of a paragraph held only the tool results it cited).

1. `known_ids(data)` holds `executed:<action_type>` exactly for the `[executed:...]` blocks the
   context renders; an executed id the context does not carry is an unknown citation.
2. M8.0: the model check gets each executed action as a fact, with the same JSON the drafter saw.
4. The guard's code checks stay as strict: an amount other than the executed one is a finding.
"""

from __future__ import annotations

import importlib
import json
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from agent.drafting.checks import unknown_citations
from agent.drafting.context import DraftContextInput, known_ids, render_context
from agent.drafting.facts import Fact
from agent.drafting.guard_model import guard_request

CREDIT = {"action_type": "issue_credit_note", "amount_minor": 46944, "currency": "GBP"}
CLAIM = {"action_type": "create_claim", "claim_id": "CLM-1"}


def data(*executed: dict[str, Any]) -> DraftContextInput:
    return DraftContextInput(
        language="en", subtasks=["damage_claim"], current="x", executed=list(executed)
    )


def output(*citations: str) -> Any:
    models = importlib.import_module("agent.drafting.models")
    return models.DraftOutput.model_validate(
        {
            "language": "en",
            "paragraphs": [
                {
                    "subtask": "damage_claim",
                    "text": "x",
                    "citations": list(citations),
                    "decline": None,
                }
            ],
            "commitments": [],
            "handoff": None,
        }
    )


# --- 1. known_ids ------------------------------------------------------------------------------------------
def test_known_ids_hold_the_executed_action_types_of_the_context() -> None:
    ids = known_ids(data(CREDIT, CLAIM))
    assert {"executed:issue_credit_note", "executed:create_claim"} <= ids
    assert {i for i in ids if i.startswith("executed:")} == {
        "executed:issue_credit_note",
        "executed:create_claim",
    }


def test_known_ids_have_no_executed_id_when_nothing_was_executed() -> None:
    assert not [i for i in known_ids(data()) if i.startswith("executed:")]


@given(
    types=st.lists(
        st.sampled_from(["issue_credit_note", "issue_refund", "create_claim", "update_contact"]),
        unique=True,
        max_size=4,
    )
)
def test_property_known_executed_ids_are_exactly_the_rendered_blocks(types: list[str]) -> None:
    context = data(*({"action_type": t} for t in types))
    rendered = {
        line[1:-1] for line in render_context(context).splitlines() if line.startswith("[executed:")
    }
    assert (
        {i for i in known_ids(context) if i.startswith("executed:")}
        == rendered
        == {f"executed:{t}" for t in types}
    )


def test_an_executed_id_the_context_does_not_carry_is_an_unknown_citation() -> None:
    cited = output("executed:issue_credit_note")
    assert unknown_citations(cited, known_ids(data())) == ["executed:issue_credit_note"]
    assert unknown_citations(cited, known_ids(data(CLAIM))) == ["executed:issue_credit_note"]
    assert unknown_citations(cited, known_ids(data(CREDIT))) == []


def test_before_execution_the_citation_is_unknown_and_a_code_finding() -> None:
    from guards.output import evidence_from

    guard = importlib.import_module("agent.drafting.guard")
    findings = guard.code_findings(
        output=output("executed:issue_credit_note"),
        body="We have issued a credit note.",
        target_language="en",
        subtasks=["damage_claim"],
        known_ids=known_ids(data()),
        evidence=evidence_from(),
        source_text="",
        recipient=None,
        own_domains=("harborline.example",),
        restricted=False,
    )
    assert "unknown_citation" in {f.check for f in findings}


# --- 2. the guard request -------------------------------------------------------------------------------------
def test_the_guard_request_carries_the_executed_block_the_drafter_saw() -> None:
    fact = Fact("executed:issue_credit_note", CREDIT)
    lines = guard_request(["We have issued a credit note of GBP 469.44."], [fact]).splitlines()
    at = lines.index("[executed:issue_credit_note]")
    drafter = render_context(data(CREDIT)).splitlines()
    assert lines[at + 1] == drafter[drafter.index("[executed:issue_credit_note]") + 1]
    assert json.loads(lines[at + 1]) == CREDIT


# --- 4. the code checks stay strict ----------------------------------------------------------------------------
def checks(body: str) -> set[str]:
    from guards.output import evidence_from

    guard = importlib.import_module("agent.drafting.guard")
    findings = guard.code_findings(
        output=output("executed:issue_credit_note"),
        body=body,
        target_language="en",
        subtasks=["damage_claim"],
        known_ids=known_ids(data(CREDIT)),
        evidence=evidence_from(executed=[CREDIT]),
        source_text="",
        recipient=None,
        own_domains=("harborline.example",),
        restricted=False,
    )
    return {f.check for f in findings}


def test_the_executed_amount_is_accepted_and_another_amount_is_still_a_finding() -> None:
    assert "amount_mismatch" not in checks("We have issued a credit note of GBP 469.44.")
    assert "amount_mismatch" in checks("We have issued a credit note of GBP 500.00.")
    assert "amount_mismatch" in checks("We have issued a credit note of GBP 469.45.")


@given(delta=st.integers(min_value=1, max_value=5000))
def test_property_any_other_amount_than_the_executed_one_is_a_finding(delta: int) -> None:
    minor = 46944 + delta
    body = f"We have issued a credit note of GBP {minor // 100}.{minor % 100:02d}."
    assert "amount_mismatch" in checks(body)
