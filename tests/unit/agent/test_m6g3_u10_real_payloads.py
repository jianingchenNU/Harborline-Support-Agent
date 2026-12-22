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


def proposal(qty: int = 2, status: str | None = None, key: str = "k-1") -> dict[str, Any]:
    p = rt.claim_action("P-100", qty)
    p["idempotency_key"] = key
    if status:
        p["status"] = status
    return p


def executed_ok(qty: int = 2, key: str = "k-1", outcome: str = "ok") -> dict[str, Any]:
    p = proposal(qty, key=key)
    p["outcome"] = outcome
    return p


def clean_both(s: str, **kw: Any) -> None:
    a, b = both(s, "en", **{**KW, **kw})
    assert not a, (s, [detail(x) for x in a])
    assert not [x for x in b if x["check"] == "untraced_number"], (s, [detail(x) for x in b])


def held(s: str, **kw: Any) -> None:
    assert held_by_both(s, "en", **{**KW, **kw}), s


# (1) clean while the draft is written for the proposal, and after its execution -------------------------------
def test_u10_1_the_proposal_the_draft_is_written_for_makes_the_quantity_clean() -> None:
    clean_both(TEXT, extra=(proposal(2),), actions=[proposal(2)])


def test_u10_1_after_its_execution_the_quantity_stays_clean() -> None:
    clean_both(TEXT, extra=(executed_ok(2),), actions=[])


# (2) the same text is a finding without it ---------------------------------------------------------------------
@pytest.mark.parametrize(
    ("label", "kw"),
    [
        ("without a proposal", {"extra": (), "actions": []}),
        ("with another quantity", {"extra": (proposal(3),), "actions": [proposal(3)]}),
        (
            "after a rejection (the decline draft)",
            {"extra": (proposal(2, "rejected"),), "actions": []},
        ),
        ("a superseded proposal", {"extra": (proposal(2, "superseded"),), "actions": []}),
        ("a failed proposal", {"extra": (proposal(2, "failed"),), "actions": []}),
        ("a taken-over proposal", {"extra": (proposal(2, "taken_over"),), "actions": []}),
        (
            "an executed action that failed",
            {"extra": (executed_ok(2, outcome="failed"),), "actions": []},
        ),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_u10_2_no_live_proposal_for_two_gives_no_evidence(label: str, kw: dict[str, Any]) -> None:
    held(TEXT, **kw)


# (3) in the API only the actions of this approval count ------------------------------------------------------------
def test_u10_3_a_quantity_only_in_another_approval_is_a_422() -> None:
    _a, b = both(TEXT, "en", **KW, extra=(), actions=[proposal(3)], snapshot_extra=())
    assert [x for x in b if x["check"] == "untraced_number"], (
        "the quantity of another approval authorises nothing"
    )


def test_u10_3_a_quantity_only_in_the_snapshots_older_proposal_is_a_422() -> None:
    """The draft was written for qty 2; the approval request now carries qty 3 (revalidated): the older
    proposal in the snapshot no longer counts in the API."""
    _a, b = both(
        TEXT,
        "en",
        **KW,
        extra=(proposal(2),),
        snapshot_extra=(proposal(2),),
        actions=[proposal(3, key="k-2")],
    )
    assert [x for x in b if x["check"] == "untraced_number"], [detail(x) for x in b]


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
    held(s, extra=(proposal(2),), actions=[proposal(2)])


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


def test_u10_new_qty_of_an_order_change_is_not_evidence() -> None:
    """Accepted alarm: the policy check only bounds new_qty (0 to 1,000,000), it is not compared
    with the ordered quantity."""
    s = "We changed your order to 33 cartons."
    held(s, extra=(order_change(33),), actions=[order_change(33)])
    executed = order_change(33)
    executed["outcome"] = "ok"
    held(s, extra=(executed,), actions=[])
    clean_both(
        "We changed your order to 40 tables.", extra=(order_change(40),), actions=[order_change(40)]
    )  # 40 is also an ordered quantity


def test_u10_claim_out_has_no_quantity() -> None:
    assert "qty" not in str(rt.claims()), (
        "ClaimOut carries no quantity: a fixture with one would be invented"
    )
    held(TEXT, tools=[*TOOLS, rt.claims()])
