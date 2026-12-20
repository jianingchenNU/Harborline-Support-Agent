# ruff: noqa: PT018
"""The claims SOPs declare their write actions and what their policy needs (M5.2b).

Quoted rulings:
- plan M5.2b: "The CLM SOPs then propose issue_credit_note, plus create_claim when there is no
  claim yet" and (owner ruling 2) at USD 500 or more "what the buyer asked for (a credit note
  when they did not say)": a refund is therefore a possible action of each claims SOP.
- changelog v1.1.15 ruling 1 / M5.2 part 2b note: "The claims SOPs (SOP-CLM-01/02/03,
  SOP-REF-01) keep policy_id: none and declare their actions (create_claim, issue_credit_note,
  issue_refund, policy claims_refunds) in M5.2b with the claims facts."
- changelog v1.1.15: "ERP facts come only from typed tool results; buyer-stated parameters come
  from sop_extract": the order, the buyer profile, the FX rate, the claims and the shipment
  (delivery date) are tool facts; the claim lines (SKU and affected quantity), the claim type
  of SOP-CLM-02 / SOP-REF-01 and the resolution the buyer asked for are buyer facts.

Pinned here (see the report): new buyer facts `claim_lines` ([{"sku", "qty_affected"}]),
`claim_type` (shortage | wrong_item | damage | quality, stated where the SOP does not fix it)
and `requested_resolution` (refund | credit note | unspecified); the claims SOPs read
`get_shipment_tracking` for the delivery date the claim windows need (CLM-03 and REF-01 gain it)
and `get_buyer_profile` and `get_fx_rate` as the other policies' SOPs do.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest

from agent.tools.mcp_caller import READ_ONLY_TOOLS
from policy import default_registry

CLAIM_SOPS = ["SOP-CLM-01", "SOP-CLM-02", "SOP-CLM-03", "SOP-REF-01"]
CLAIM_ACTIONS = {"create_claim", "issue_credit_note", "issue_refund"}
TYPE_STATED_BY_BUYER = {"SOP-CLM-02", "SOP-REF-01"}


def reg() -> Any:
    return importlib.import_module("policy.sops.registry")


def spec(sop_id: str) -> Any:
    return reg().default_sop_registry().get(sop_id)


@pytest.mark.parametrize("sop_id", CLAIM_SOPS)
def test_a_claims_sop_declares_its_three_actions_and_the_claims_policy(sop_id: str) -> None:
    s = spec(sop_id)
    assert set(s.actions) == CLAIM_ACTIONS
    assert s.policy_id == "claims_refunds" and s.policy_id in default_registry().ids()
    assert not set(s.actions) & set(s.read_tools)  # an action is never offered to a model


@pytest.mark.parametrize("sop_id", CLAIM_SOPS)
def test_a_claims_sop_can_gather_what_claims_refunds_needs(sop_id: str) -> None:
    s = spec(sop_id)
    needed = {"get_order", "get_buyer_profile", "get_fx_rate", "get_claims"}
    needed |= {"get_shipment_tracking"}  # the delivery date of the claim windows
    assert needed <= set(s.read_tools), sop_id
    assert set(s.read_tools) <= set(READ_ONLY_TOOLS) | {"kb_search"}


@pytest.mark.parametrize("sop_id", CLAIM_SOPS)
def test_a_claims_sop_requires_the_erp_facts_and_what_only_the_buyer_states(sop_id: str) -> None:
    s = spec(sop_id)
    erp = {"order", "buyer_profile", "claims", "shipment"}
    buyer = {"claim_description", "claim_lines", "requested_resolution"}
    if sop_id in TYPE_STATED_BY_BUYER:
        buyer |= {"claim_type"}
    assert erp | buyer <= set(s.required_facts), sop_id


def test_the_new_buyer_facts_are_buyer_facts_never_erp_facts() -> None:
    new = {"claim_lines", "claim_type", "requested_resolution"}
    assert new <= set(reg().BUYER_FACTS)
    assert not new & set(reg().TOOL_FACTS.values())
    assert new <= set(reg().KNOWN_FACTS)
    assert {"claims", "shipment"} <= set(reg().TOOL_FACTS.values())


def test_the_claims_actions_are_the_tiers_of_the_contract() -> None:
    from policy.actions import TIERS

    assert (TIERS["create_claim"], TIERS["issue_credit_note"], TIERS["issue_refund"]) == (
        "R1",
        "R3",
        "R3",
    )


def test_the_claims_actions_all_need_a_policy_not_none() -> None:
    # none of the three is policy-less: `issue_*` and `create_claim` need the claims verdict
    assert not CLAIM_ACTIONS & set(reg().POLICYLESS_ACTIONS)
