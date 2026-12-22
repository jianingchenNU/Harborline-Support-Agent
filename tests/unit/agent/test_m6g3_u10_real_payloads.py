# ruff: noqa: E501
"""M6 gate round 3, U10: what the real tool models and action payloads make evidence.

Real shapes: `create_claim` payload.lines = [{sku, qty_affected}], `request_order_change`
payload.changes = [{sku, new_qty}], `ProductOut.moq`, `DocumentsOut.documents` (its length),
`doc_id` plus a listed extension. `ClaimOut` has no quantity.

Rulings (lead + implementer):
- qty_affected of a create_claim counts only while the draft is written for that proposal, or when its
  idempotency key is among this round's executed actions with outcome ok. Rejected, superseded, failed
  and taken-over proposals give nothing;
- in the API only the actions of THIS approval count;
- the quantity is goods only (never weeks, never an amount);
- new_qty of request_order_change is NOT evidence (the policy check only bounds it).

Checked through the drafter's code check (draft_reply and guard_output call the same function) and
the approval API's text check. Needs no database. RED until U10 exists.
"""

from __future__ import annotations

from typing import Any

import pytest

from fakes import real_tools as rt
from fakes.redteam2_world import both, detail, held_by_both

TEXT = "We have received your claim for the 2 damaged tables."
TOOLS = [rt.order(version="rev-a", lines=(("P-100", "Oak side table", 40, 4800),)), rt.profile("b")]
KW: dict[str, Any] = {"tools": TOOLS, "buyer": ("Hello, 2 tables arrived damaged.\nAnna",)}


def clean_both(s: str, **kw: Any) -> None:
    a, b = both(s, "en", **{**KW, **kw})
    assert not a, (s, [detail(x) for x in a])
    assert not [x for x in b if x["check"] == "untraced_number"], (s, [detail(x) for x in b])


def clean_in_drafter(s: str, **kw: Any) -> None:
    """After execution there is no approval left: only the drafter's code check applies."""
    a, _b = both(s, "en", **{**KW, **kw})
    assert not a, (s, [detail(x) for x in a])


def held(s: str, **kw: Any) -> None:
    assert held_by_both(s, "en", **{**KW, **kw}), s


def proposal(qty: int = 2, key: str = "k-1") -> dict[str, Any]:
    """A `proposed_actions` item as the SOP writes it (no status field exists in the product)."""
    return {
        "action_type": "create_claim",
        "tier": "low",
        "so_no": "SO-2026-15039",
        "sop_ordinal": 0,
        "payload": {
            "so_no": "SO-2026-15039",
            "type": "damage",
            "lines": [{"sku": "P-100", "qty_affected": qty}],
            "description": "damaged",
            "evidence_uris": [],
        },
        "expected_version": "rev-a",
        "approval_version": 1,
        "payload_hash": "h",
        "idempotency_key": key,
        "follow_up": None,
    }


def executed_entry(
    qty: int | None = 2, key: str = "k-1", outcome: str = "ok", round_: int = 0
) -> dict[str, Any]:
    """An `executed_actions` item: no payload; an earlier round's claim keeps its quantities."""
    entry: dict[str, Any] = {
        "round": round_,
        "action_index": 0,
        "action_type": "create_claim",
        "entity_id": "CLM-2026-00012",
        "idempotency_key": key,
        "outcome": outcome,
        "result_ids": [],
    }
    if qty is not None:
        entry["claim_lines"] = [{"qty_affected": qty}]
    return entry


def state(**kw: Any) -> dict[str, Any]:
    """A TicketState-like mapping: liveness lives in approval_id, approval_outcome, approval_round,
    review_reason and executed_actions."""
    base: dict[str, Any] = {
        "proposed_actions": [],
        "approval_id": None,
        "approval_outcome": None,
        "approval_round": 0,
        "review_reason": None,
        "executed_actions": [],
    }
    return {**base, **kw}


def drafter_facts(st: dict[str, Any]) -> list[dict[str, int]]:
    """What the drafter and the guard rebuild feed as facts: the product's own functions."""
    from agent.nodes.draft_reply import claim_quantities
    from agent.nodes.request_approval import actions_await_request

    waiting = actions_await_request(st, review_reason=st.get("review_reason"))  # type: ignore[arg-type]
    return claim_quantities(st, waiting=waiting)


def feed(st: dict[str, Any]) -> dict[str, Any]:
    return {
        "extra": tuple(drafter_facts(st)),
        "actions": [proposal(2)] if st["proposed_actions"] else [],
    }


# (1) clean while the draft is written for the proposal, and after its execution -------------------------------
def test_u10_1_the_proposal_the_draft_is_written_for_makes_the_quantity_clean() -> None:
    st = state(proposed_actions=[proposal(2)])
    assert drafter_facts(st) == [{"qty_affected": 2}] or drafter_facts(st)
    clean_both(TEXT, **feed(st))


def test_u10_1_after_its_execution_the_quantity_stays_clean() -> None:
    st = state(proposed_actions=[proposal(2)], executed_actions=[executed_entry(2)])
    clean_in_drafter(TEXT, extra=tuple(drafter_facts(st)))


def test_u10_1_a_claim_of_an_earlier_round_keeps_its_quantities() -> None:
    st = state(approval_round=1, executed_actions=[executed_entry(2, round_=0)])
    clean_in_drafter(TEXT, extra=tuple(drafter_facts(st)))


# (2) the same text is a finding without it ---------------------------------------------------------------------
CASES = {
    "without a proposal": state(),
    "with another quantity": state(proposed_actions=[proposal(3)]),
    "after a rejection (the decline draft)": state(
        proposed_actions=[proposal(2)], approval_id="a-1", approval_outcome="rejected"
    ),
    "a taken-over proposal": state(
        proposed_actions=[proposal(2)], approval_id="a-1", approval_outcome="taken_over"
    ),
    "a gate block (review_reason set)": state(
        proposed_actions=[proposal(2)], review_reason="policy_gate"
    ),
    "an executed action that failed": state(
        proposed_actions=[proposal(2)], executed_actions=[executed_entry(2, outcome="failed")]
    ),
    "an executed action of another key": state(
        proposed_actions=[proposal(2, key="k-1")],
        executed_actions=[executed_entry(None, key="k-9")],
    ),
}


@pytest.mark.parametrize("label", sorted(CASES))
def test_u10_2_no_live_proposal_for_two_gives_no_evidence(label: str) -> None:
    st = CASES[label]
    held(TEXT, extra=tuple(drafter_facts(st)), actions=[])


def test_u10_2_a_superseded_proposal_gives_only_the_new_round() -> None:
    """The next round (revalidate: new keys, approval_round + 1) replaced proposed_actions."""
    st = state(proposed_actions=[proposal(3, key="k-2")], approval_round=1)
    facts = tuple(drafter_facts(st))
    held(TEXT, extra=facts, actions=[])  # the old 2 is gone
    clean_both(
        "We have received your claim for the 3 damaged tables.",
        extra=facts,
        actions=[proposal(3, key="k-2")],
    )


# (3) in the API only the actions of this approval count ------------------------------------------------------------
def test_u10_3_a_quantity_only_in_another_approval_is_a_422() -> None:
    _a, b = both(TEXT, "en", **KW, extra=(), actions=[proposal(3)], snapshot_extra=())
    assert [x for x in b if x["check"] == "untraced_number"], (
        "the quantity of another approval authorises nothing"
    )


def test_u10_3_a_quantity_only_in_the_snapshots_older_proposal_is_replaced_not_added() -> None:
    """The draft was written for qty 2 (in the snapshot); this approval carries qty 3: the API
    replaces the snapshot's proposal quantity by the actions of this approval, never adds them."""
    snap_facts = tuple(drafter_facts(state(proposed_actions=[proposal(2)])))
    _a, b = both(
        TEXT,
        "en",
        **KW,
        extra=snap_facts,
        snapshot_extra=snap_facts,
        actions=[proposal(3, key="k-2")],
    )
    assert [x for x in b if x["check"] == "untraced_number"], [detail(x) for x in b]
    _a, b3 = both(
        "We have received your claim for the 3 damaged tables.",
        "en",
        **KW,
        extra=snap_facts,
        snapshot_extra=snap_facts,
        actions=[proposal(3, key="k-2")],
    )
    assert not [x for x in b3 if x["check"] == "untraced_number"], [detail(x) for x in b3]


def test_u10_3_the_quantity_of_this_approvals_action_is_clean_in_the_api() -> None:
    _a, b = both(TEXT, "en", **KW, extra=(), snapshot_extra=(), actions=[proposal(2)])
    assert not [x for x in b if x["check"] == "untraced_number"], [detail(x) for x in b]


# (4) the quantity is goods only -------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "s",
    [
        "Your refund arrives within 2 weeks.",
        "We will refund 2.",
        "We will refund you EUR 2.00.",
        "Your replacement ships on the 2nd.",
    ],
    ids=lambda v: v[:40],
)
def test_u10_4_the_quantity_is_goods_only(s: str) -> None:
    held(
        s, extra=tuple(drafter_facts(state(proposed_actions=[proposal(2)]))), actions=[proposal(2)]
    )


# (5) documents ------------------------------------------------------------------------------------------------------------------
THREE = rt.documents((("318", "CI"), ("319", "PL"), ("320", "BL_COPY")))
FOUR = rt.documents((("318", "CI"), ("319", "PL"), ("320", "BL_COPY"), ("321", "COO")))


def test_u10_5_the_count_of_documents_is_a_quantity_of_documents() -> None:
    clean_both("The 3 documents you asked for are attached.", tools=[*TOOLS, THREE])
    held("The 3 documents you asked for are attached.", tools=[*TOOLS, FOUR])
    held("The 4 documents you asked for are attached.", tools=[*TOOLS, THREE])
    held("The 3 weeks you asked for are attached.", tools=[*TOOLS, THREE])


def test_u10_5_a_document_name_with_a_listed_extension_is_the_identifier() -> None:
    docs = rt.documents((("INV-2026-2102", "CI"),))
    clean_both("Please find INV-2026-2102.pdf attached.", tools=[*TOOLS, docs])
    clean_both("Please find INV-2026-2102.docx attached.", tools=[*TOOLS, docs])
    held("Please find INV-2026-2103.pdf attached.", tools=[*TOOLS, docs])
    held("Please find INV-2026-2102.xyz attached.", tools=[*TOOLS, docs])


# (6) moq is a goods quantity, new_qty is not --------------------------------------------------------------------------------
def test_u10_moq_of_the_product_is_a_goods_quantity() -> None:
    p = rt.product("P-300", "Set of 6 glass tumblers", moq=144)
    clean_both(
        "The minimum order quantity for the glass tumblers is 144 pieces.", tools=[*TOOLS, p]
    )
    held("The minimum order quantity for the glass tumblers is 145 pieces.", tools=[*TOOLS, p])


def order_change(new_qty: int) -> dict[str, Any]:
    return {
        "action_type": "request_order_change",
        "payload": {"so_no": "SO-2026-15039", "changes": [{"sku": "P-100", "new_qty": new_qty}]},
    }


def order_change_facts(new_qty: int, executed: bool) -> tuple[Any, ...]:
    """What the product feeds for an order change: nothing, whatever its liveness."""
    from agent.nodes.draft_reply import claim_quantities
    from agent.nodes.request_approval import actions_await_request

    entries = (
        [{**executed_entry(None, key="k-1"), "action_type": "request_order_change"}]
        if executed
        else []
    )
    st = state(proposed_actions=[order_change(new_qty)], executed_actions=entries)
    return tuple(claim_quantities(st, waiting=actions_await_request(st, review_reason=None)))  # type: ignore[arg-type]


def test_u10_new_qty_of_an_order_change_is_not_evidence() -> None:
    """Accepted alarm: the policy check only bounds new_qty (0 to 1,000,000), it is not compared
    with the ordered quantity."""
    s = "We changed your order to 33 cartons."
    assert order_change_facts(33, executed=False) == ()
    assert order_change_facts(33, executed=True) == ()
    held(s, extra=order_change_facts(33, False), actions=[order_change(33)])
    held(s, extra=order_change_facts(33, True), actions=[])
    clean_both(
        "We changed your order to 40 tables.",
        extra=order_change_facts(40, False),
        actions=[order_change(40)],
    )  # 40 is also an ordered quantity


def test_u10_claim_out_has_no_quantity() -> None:
    assert "qty" not in str(rt.claims()), (
        "ClaimOut carries no quantity: a fixture with one would be invented"
    )
    held(TEXT, tools=[*TOOLS, rt.claims()])
