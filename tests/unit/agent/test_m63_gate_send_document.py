# ruff: noqa: PT018, E501
"""M6.3: `send_document` is auto at L2/L3 under code-checked conditions (owner ruling 2026-12-21).

Ruling (specs/001-support-agent/m6-plan.md, "Owner ruling on the open conflict"): with no verdict
`send_document` is `auto` when ALL hold: autonomy L2 or L3; the sender is verified (rule 4 as it
is); the recipient is a verified contact of the ticket's buyer AND the document is issued, both
taken by code from typed tool results; no forcing flag. Below the band or with any forcing flag
it needs a supervisor. `create_rma` and `update_contact` are unchanged (always a supervisor).

Interfaces fixed here for the implementer:

- `policy.gate.gate(...)` gains two keyword arguments, both default False (fail closed):
  `recipient_verified: bool = False`, `document_issued: bool = False`. They matter for
  `send_document` only; for every other action type they change nothing.
- `policy.gate.gate`: verdict None, `send_document`, autonomy L2/L3, `recipient_verified` and
  `document_issued` both True, no forcing flag, no budget breach (rule 4 and rules 1-3 still come
  first) -> `auto`, no approvers, reasons `("autonomy_band",)`. Any other `send_document` with no
  verdict -> the default approval as before (`no_policy_default_approval`, supervisor).
- `agent.nodes.risk_gate.decide(action, state, *, autonomy_for=None)` sets the two fields BY CODE
  from the run state, never from the action dict (a model cannot state them):
    * `document_issued`: `action["payload"]["so_no"]` is the `so_no` of the typed `get_order`
      result (`facts["order"]`) and `action["payload"]["doc_type"]` is among the document types the typed
      `list_documents` result in `state["sop_results"][action["sop_ordinal"]]["facts"]["documents"]`
      says were issued (`agent.sop.facts.documents_issued`);
    * `recipient_verified`: `action["payload"]["to_contact_id"]` equals the verified sender's
      `state["sender"]["contact_id"]` (with `sender.verified`), or equals the code-set fact
      `sop_results[...]["facts"]["recipient_contact_id"]` (set by `check_recipient` after the
      contact lookup of the buyer's contacts).
  Anything else (a missing or untyped fact, another contact id) leaves the field False.
"""

from __future__ import annotations

import importlib
import itertools
from typing import Any, cast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent.risk import FORCING_FLAGS, POLICYLESS_ACTIONS, GateAction, GateDecision, gate
from common.money import Money
from policy import PolicyVerdict
from policy.actions import TIERS

risk_gate: Any = importlib.import_module("agent.nodes.risk_gate")
LEVELS = ("L0", "L1", "L2", "L3")
FLAG_POOL = sorted(FORCING_FLAGS | {"vip", "unverified_sender"})
SO = "SO-2026-01842"


def go(
    action_type: str,
    autonomy: str,
    *,
    flags: frozenset[str] = frozenset(),
    verified: bool = True,
    budget: bool = False,
    recipient: bool = False,
    document: bool = False,
    verdict: PolicyVerdict | None = None,
) -> GateDecision:
    action = GateAction(action_type=action_type, tier=cast(Any, TIERS[action_type]))
    return gate(
        action,
        recipient_verified=recipient,
        document_issued=document,
        verdict=verdict,
        autonomy=cast(Any, autonomy),
        flags=flags,
        sender_verified=verified,
        budget_exceeded=budget,
    )


def in_the_one_band(
    action_type: str,
    autonomy: str,
    flags: frozenset[str],
    verified: bool,
    budget: bool,
    recipient: bool,
    document: bool,
) -> bool:
    return (
        action_type == "send_document"
        and autonomy in ("L2", "L3")
        and verified
        and not flags & (FORCING_FLAGS | {"unverified_sender", "sanctions_hit"})
        and not budget
        and recipient
        and document
    )


# --- the gate ------------------------------------------------------------------------------------
@pytest.mark.parametrize("autonomy", ["L2", "L3"])
def test_an_issued_document_to_a_verified_recipient_is_auto_at_l2_and_l3(autonomy: str) -> None:
    d = go("send_document", autonomy, recipient=True, document=True)
    assert d.outcome == "auto" and d.approvers == frozenset()
    assert d.reasons == ("autonomy_band",)


@pytest.mark.parametrize("autonomy", ["L0", "L1"])
def test_below_the_band_it_needs_a_supervisor(autonomy: str) -> None:
    d = go("send_document", autonomy, recipient=True, document=True)
    assert d.outcome == "approval" and d.approvers == {"supervisor"}
    assert "no_policy_default_approval" in d.reasons


@pytest.mark.parametrize("autonomy", LEVELS)
@pytest.mark.parametrize(("recipient", "document"), [(False, True), (True, False), (False, False)])
def test_without_either_typed_check_it_is_never_auto(
    autonomy: str, recipient: bool, document: bool
) -> None:
    d = go("send_document", autonomy, recipient=recipient, document=document)
    assert d.outcome == "approval" and d.approvers == {"supervisor"}


def test_the_defaults_are_fail_closed() -> None:
    plain = GateAction(action_type="send_document", tier="R1")
    d = gate(
        plain,
        verdict=None,
        autonomy="L3",
        flags=frozenset(),
        sender_verified=True,
        budget_exceeded=False,
    )
    assert d.outcome == "approval"


@pytest.mark.parametrize("flag", sorted(FORCING_FLAGS - {"sanctions_hit", "unverified_sender"}))
@pytest.mark.parametrize("autonomy", ["L2", "L3"])
def test_a_forcing_flag_or_a_budget_breach_keeps_the_approval(autonomy: str, flag: str) -> None:
    d = go("send_document", autonomy, flags=frozenset({flag}), recipient=True, document=True)
    assert d.outcome == "approval" and "supervisor" in d.approvers
    assert go("send_document", autonomy, budget=True, recipient=True, document=True).outcome == (
        "approval"
    )


@pytest.mark.parametrize("autonomy", ["L2", "L3"])
def test_the_stricter_rules_still_come_first(autonomy: str) -> None:
    assert (
        go("send_document", autonomy, verified=False, recipient=True, document=True).outcome
        == "block"
    )
    assert go(
        "send_document",
        autonomy,
        flags=frozenset({"unverified_sender"}),
        recipient=True,
        document=True,
    ).outcome == ("block")
    assert go(
        "send_document", autonomy, flags=frozenset({"sanctions_hit"}), recipient=True, document=True
    ).outcome == ("escalate")


@pytest.mark.parametrize("action_type", ["create_rma", "update_contact"])
@pytest.mark.parametrize("autonomy", LEVELS)
def test_the_other_policyless_actions_are_unchanged_even_with_both_checks(
    action_type: str, autonomy: str
) -> None:
    d = go(action_type, autonomy, recipient=True, document=True)
    assert d.outcome == "approval" and d.approvers == {"supervisor"}


def test_the_table_only_send_document_changes_and_only_in_the_band_without_flags() -> None:
    """Every action type x autonomy x flag set x sender x budget x verdict presence x the two typed
    fields: the decision equals the pre-ruling decision (both fields False) except for exactly
    the cases `in_the_one_band` names, where it is `auto` (and was `approval`)."""
    flag_sets = [frozenset(c) for n in (0, 1) for c in itertools.combinations(FLAG_POOL, n)]
    flag_sets.append(frozenset({"injection_suspected", "vip"}))
    verdicts: list[PolicyVerdict | None] = [None]
    changed: list[tuple[Any, ...]] = []
    n = 0
    for action_type, autonomy, flags, verified, budget, rec, doc, verdict in itertools.product(
        TIERS,
        LEVELS,
        flag_sets,
        (True, False),
        (False, True),
        (False, True),
        (False, True),
        verdicts,
    ):
        n += 1
        before = go(
            action_type, autonomy, flags=flags, verified=verified, budget=budget, verdict=verdict
        )
        after = go(
            action_type, autonomy, flags=flags, verified=verified, budget=budget,
            recipient=rec, document=doc, verdict=verdict,
        )  # fmt: skip
        if after != before:
            changed.append((action_type, autonomy, flags, verified, budget, rec, doc))
            assert before.outcome == "approval" and after.outcome == "auto"
    assert n > 1000
    assert changed, "send_document never became auto"
    for case in changed:
        assert in_the_one_band(*case), case
    # and the other way round: every case of the band is auto
    for flags, verified, budget in itertools.product(flag_sets, (True, False), (False, True)):
        for autonomy in LEVELS:
            inside = in_the_one_band("send_document", autonomy, flags, verified, budget, True, True)
            got = go(
                "send_document", autonomy, flags=flags, verified=verified, budget=budget,
                recipient=True, document=True,
            )  # fmt: skip
            assert (got.outcome == "auto") is inside, (autonomy, flags, verified, budget)


@settings(max_examples=300, deadline=None)
@given(
    action_type=st.sampled_from(sorted(TIERS)),
    autonomy=st.sampled_from(LEVELS),
    flags=st.frozensets(st.sampled_from([*FLAG_POOL, "sanctions_hit"])),
    verified=st.booleans(),
    budget=st.booleans(),
    recipient=st.booleans(),
    document=st.booleans(),
)
def test_property_a_policyless_action_with_no_verdict_is_auto_only_in_the_band(
    action_type: str,
    autonomy: str,
    flags: frozenset[str],
    verified: bool,
    budget: bool,
    recipient: bool,
    document: bool,
) -> None:
    if action_type not in POLICYLESS_ACTIONS:
        return  # actions with a policy are not the subject here (no verdict blocks them)
    d = go(
        action_type, autonomy, flags=flags, verified=verified, budget=budget,
        recipient=recipient, document=document,
    )  # fmt: skip
    assert (d.outcome == "auto") is in_the_one_band(
        action_type, autonomy, flags, verified, budget, recipient, document
    )


# --- the run state: the two typed checks come from code, never from the model ---------------------
TICKET = "00000000-0000-4000-8000-000000000001"
MESSAGE = "00000000-0000-4000-8000-000000000002"
SENDER_CONTACT = "C-10421-3"
DOCS = {
    "documents": [
        {"type": "BL_COPY", "issued_at": "2026-11-19T09:00:00Z"},
        {"type": "PL", "issued_at": None},
    ]
}


def state_for(
    *,
    facts: dict[str, Any] | None = None,
    flags: frozenset[str] = frozenset(),
    verified: bool = True,
) -> dict[str, Any]:
    return {
        "ticket_id": TICKET,
        "message_id": MESSAGE,
        "sender": {"verified": verified, "buyer_id": "B-10421", "contact_id": SENDER_CONTACT},
        "flags": sorted(flags),
        "classification": {},
        "sop_results": [
            {
                "sop_id": "SOP-DOC-01",
                "intent": "shipping_docs_request",
                "verdict": None,
                "facts": {"order": {"so_no": SO}, "documents": DOCS, **(facts or {})},
            }
        ],
    }


def action_of(
    doc_type: str = "BL_COPY", to_contact_id: str = SENDER_CONTACT, **extra: Any
) -> dict[str, Any]:
    return {
        "sop_ordinal": 0,
        "action_type": "send_document",
        "tier": "R1",
        "so_no": SO,
        "payload": {"so_no": SO, "doc_type": doc_type, "to_contact_id": to_contact_id},
        "idempotency_key": "k1",
        **extra,
    }


def decide(action: dict[str, Any], state: dict[str, Any], level: str = "L2") -> GateDecision:
    return cast(
        GateDecision,
        risk_gate.decide(action, state, autonomy_for=lambda _intent, _lv=level: _lv),
    )


def test_an_issued_document_to_the_verified_sender_is_auto_from_the_state() -> None:
    d = decide(action_of(), state_for())
    assert d.outcome == "auto" and d.reasons == ("autonomy_band",)


def test_the_registry_default_of_the_docs_sop_is_l2_so_it_is_auto_without_an_override() -> None:
    assert risk_gate.decide(action_of(), state_for()).outcome == "auto"


def test_a_recipient_the_code_verified_as_a_contact_of_the_buyer_is_auto() -> None:
    state = state_for(facts={"recipient_contact_id": "C-10421-7"})
    assert decide(action_of(to_contact_id="C-10421-7"), state).outcome == "auto"


def test_a_recipient_the_model_named_is_not_auto() -> None:
    """Another contact id, no code-set `recipient_contact_id` for it: not verified."""
    d = decide(action_of(to_contact_id="C-99999-1"), state_for())
    assert d.outcome == "approval" and d.approvers == {"supervisor"}
    d = decide(
        action_of(to_contact_id="C-99999-1"), state_for(facts={"recipient_contact_id": "C-10421-7"})
    )
    assert d.outcome == "approval"


def test_a_sender_that_is_not_verified_is_blocked_not_auto() -> None:
    assert decide(action_of(), state_for(verified=False)).outcome == "block"


@pytest.mark.parametrize(
    "doc_type", ["PL", "COO", "TEST_REPORT", "BL_COPY ", "bl_copy"]
)  # PL has no issued_at; the others are not in the result
def test_a_document_that_is_not_issued_is_not_auto(doc_type: str) -> None:
    assert decide(action_of(doc_type=doc_type), state_for()).outcome == "approval"


@pytest.mark.parametrize(
    "documents",
    [
        None,
        "BL_COPY",
        ["BL_COPY"],
        {"documents": "BL_COPY"},
        {"documents": [{"type": "BL_COPY"}]},
        {},
    ],
    ids=["missing", "string", "list", "untyped", "no-issued-at", "empty"],
)
def test_without_a_typed_issued_result_it_is_not_auto(documents: Any) -> None:
    state = state_for()
    state["sop_results"][0]["facts"]["documents"] = documents
    assert decide(action_of(), state).outcome == "approval"


def test_the_two_fields_cannot_be_stated_in_the_action() -> None:
    """A model-built action carrying `recipient_verified` / `document_issued` (top level or in the
    payload) changes nothing: the gate reads the state."""
    state = state_for()
    state["sop_results"][0]["facts"]["documents"] = {"documents": []}
    forged = action_of(recipient_verified=True, document_issued=True)
    forged["payload"].update(recipient_verified=True, document_issued=True)
    assert decide(forged, state).outcome == "approval"
    other = action_of(to_contact_id="C-99999-1", recipient_verified=True, document_issued=True)
    assert decide(other, state_for()).outcome == "approval"


@pytest.mark.parametrize("level", ["L0", "L1"])
def test_below_the_band_the_state_still_needs_a_supervisor(level: str) -> None:
    assert decide(action_of(), state_for(), level).outcome == "approval"


@pytest.mark.parametrize("flag", sorted(FORCING_FLAGS - {"sanctions_hit", "unverified_sender"}))
def test_a_forcing_flag_of_the_run_needs_a_supervisor(flag: str) -> None:
    assert decide(action_of(), state_for(flags=frozenset({flag}))).outcome == "approval"


@pytest.mark.parametrize("level", ["L5", "", None, 3])
def test_an_unreadable_level_fails_closed(level: Any) -> None:
    assert decide(action_of(), state_for(), level).outcome != "auto"


def test_a_money_action_is_never_made_auto_by_the_two_fields_in_the_action() -> None:
    state = state_for()
    state["sop_results"][0]["verdict"] = None
    money = {
        "sop_ordinal": 0,
        "action_type": "issue_credit_note",
        "tier": "R3",
        "so_no": SO,
        "amount": Money(amount_minor=5000, currency="EUR").model_dump(mode="json"),
        "payload": {"so_no": SO, "doc_type": "BL_COPY", "to_contact_id": SENDER_CONTACT},
        "recipient_verified": True,
        "document_issued": True,
        "idempotency_key": "k2",
    }
    assert decide(money, state, "L3").outcome != "auto"


def test_a_document_of_another_order_than_the_typed_one_is_not_auto() -> None:
    action = action_of()
    action["payload"]["so_no"] = "SO-2026-09999"
    action["so_no"] = "SO-2026-09999"
    assert decide(action, state_for()).outcome == "approval"
    state = state_for()
    del state["sop_results"][0]["facts"]["order"]
    assert decide(action_of(), state).outcome == "approval"
