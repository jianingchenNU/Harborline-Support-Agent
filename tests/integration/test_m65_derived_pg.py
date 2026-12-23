# ruff: noqa: PT018, E501
"""M6.5b (owner rulings 2, 3 and 4), behaviour through the whole graph.

2. Open balance from code: the invoice's `amount - paid_amount` reaches the drafter as
   `[derived:open_balance:<no>]` (its own citation id); a draft that states it and cites it is
   not refused by the commitments check and is sent.
3. Not found: after a `get_order` NotFound for a reference the buyer wrote, the context holds
   `[not_found:<reference>]` with the fixed statement; it is identical whether the reference does
   not exist or belongs to another buyer; the call record carries `reference` (a plain id) for
   `get_order` calls; a reference the buyer did not write gets no fact.
4. No order reference (owner ruling in place of a feature scenario): the buyer's OPEN orders are
   counted from the `list_orders` result of the run (status not `DELIVERED`, `CANCELLED`);
   exactly one open order -> answering about it and naming it stands; more than one and an email
   that names none -> the run ends `needs_info` (ask_for ["order"], a clarifying question) and
   NO order data (no tool result of the run) reaches the drafter, whatever the gather model
   fetched.
"""

from __future__ import annotations

from typing import Any

import pytest

from fakes.intake_env import IntakeEnv
from fakes.m61_env import (
    PO,
    SO,
    draft_payload,
    drafting_mcp,
    drafts_if_table,
    drive,
    env_tmp,
    human_text,
    paragraph,
)
from fakes.m62a_env import CROSS_SO, seeded_mcp
from fakes.sop_env import FINISH, call, ok_result

pytestmark = pytest.mark.integration

NONE_REF = "NH-9999"
OTHER_REF = "KM-2210"
INVOICE_NO = "INV-2026-3213"


def lines_of(run: Any) -> list[str]:
    return human_text(run.requests[-1]).splitlines()


def block(run: Any, tag: str) -> str:
    lines = lines_of(run)
    return lines[lines.index(tag) + 1]


# --- 2. the open balance -------------------------------------------------------------------------------
async def test_the_open_balance_reaches_the_drafter_as_a_cited_fact_and_the_reply_is_sent(
    intake: IntakeEnv,
) -> None:
    mcp = drafting_mcp(env_tmp(intake))
    mcp.override["get_invoice"] = lambda _i, _a: ok_result(
        {
            "invoices": [
                {
                    "type": "CI",
                    "number": INVOICE_NO,
                    "status": "partial",
                    "amount": {"amount_minor": 1_100_000, "currency": "EUR"},
                    "due_date": "2026-12-30",
                    "paid_amount": {"amount_minor": 330_000, "currency": "EUR"},
                }
            ]
        }
    )
    tag = f"derived:open_balance:{INVOICE_NO}"
    out = draft_payload(
        [paragraph("invoice_payment_inquiry", "The open balance is EUR 7,700.00.", tag)]
    )
    run = await drive(
        intake,
        f"Hello,\n\nWhat is the open balance on order {PO}?\n",
        intent="invoice_payment_inquiry",
        mcp=mcp,
        answers=[out],
    )
    import json

    assert json.loads(block(run, f"[{tag}]"))["amount_minor"] == 770_000
    assert len(run.requests) == 1, "the cited derived id is known: no repair"
    (draft,) = await drafts_if_table(intake, run.ids["ticket_id"])
    assert tag in draft["citations"]
    assert run.ticket.status_reason != "guard_failed", "the commitments check accepted the balance"


# --- 3. not found ---------------------------------------------------------------------------------------
async def ask(intake: IntakeEnv, reference: str, mid: str, body: str | None = None) -> Any:
    return await drive(
        intake,
        body or f"Hello,\n\nWhat is the status of {reference}?\n",
        mid=mid,
        script=[call("get_order", ref=reference), FINISH],
        facts={},
        mcp=seeded_mcp(env_tmp(intake)),
    )


async def test_a_reference_that_is_not_found_becomes_a_fixed_statement_naming_it(
    intake: IntakeEnv,
) -> None:
    import json

    run = await ask(intake, NONE_REF, "nf-1")
    fact = json.loads(block(run, f"[not_found:{NONE_REF}]"))
    assert fact == {
        "kind": "order_not_found",
        "reference": NONE_REF,
        "statement": "could not be found for your account",
    }
    assert run.state["sop_results"][0]["calls"][0]["reference"] == NONE_REF


async def test_another_buyers_order_gives_the_identical_fact(intake: IntakeEnv) -> None:
    none = await ask(intake, NONE_REF, "nf-none")
    other = await ask(intake, OTHER_REF, "nf-other")
    assert OTHER_REF != CROSS_SO
    swapped = block(other, f"[not_found:{OTHER_REF}]").replace(OTHER_REF, "<REF>")
    assert swapped == block(none, f"[not_found:{NONE_REF}]").replace(NONE_REF, "<REF>")
    for run in (none, other):  # nothing about the owner or the scope reaches the drafter
        text = human_text(run.requests[-1]).lower()
        assert "b-20977" not in text and "other buyer" not in text and "scope" not in text
        assert not [x for x in lines_of(run) if x.startswith("[tool:")], (
            "no tool result of an order"
        )


async def test_a_reference_the_buyer_did_not_write_is_not_named(intake: IntakeEnv) -> None:
    run = await ask(intake, CROSS_SO, "nf-hidden", body="Hello,\n\nWhere is my order?\n")
    assert not [x for x in lines_of(run) if x.startswith("[not_found:")]
    assert CROSS_SO not in human_text(run.requests[-1]).split("<untrusted_email>")[0]


# --- 4. no order reference ---------------------------------------------------------------------------------
NO_REF_BODY = "Hello,\n\nWhere is my order?\n"
SECOND = ("SO-2026-01843", "NH-4472")


async def test_one_open_order_is_answered_and_named(intake: IntakeEnv) -> None:
    run = await drive(
        intake,
        NO_REF_BODY,
        script=[call("list_orders"), call("get_order", ref=PO), FINISH],
        facts={},
        mcp=drafting_mcp(env_tmp(intake), delivered=False),
        answers=[draft_payload([paragraph("order_status", f"Your order {PO} is in production.")])],
    )
    assert "list_orders" in run.mcp.names
    assert (run.ticket.status, run.ticket.status_reason) != ("awaiting_customer", "needs_info")
    assert [x for x in lines_of(run) if x.startswith("[tool:")], (
        "the order data reaches the drafter"
    )
    (draft,) = await drafts_if_table(intake, run.ids["ticket_id"])
    assert draft["kind"] == "reply" and PO in draft["body_text"]


async def test_two_open_orders_and_no_reference_end_as_a_clarifying_question_without_order_data(
    intake: IntakeEnv,
) -> None:
    run = await drive(
        intake,
        NO_REF_BODY,
        script=[
            call("list_orders"),
            call("get_order", ref=PO),
            FINISH,
        ],  # the model picks one anyway
        facts={},
        mcp=drafting_mcp(env_tmp(intake), second_order=SECOND, delivered=False),
        answers=[draft_payload([paragraph("order_status", "Which order do you mean?")])],
    )
    assert run.result.review_reason == "needs_info"
    assert (run.ticket.status, run.ticket.status_reason) == ("awaiting_customer", "needs_info")
    assert run.state["sop_results"][0]["ask_for"] == ["order"]
    assert not [x for x in lines_of(run) if x.startswith("[tool:")], "no order data in the context"
    (draft,) = await drafts_if_table(intake, run.ids["ticket_id"])
    assert draft["kind"] == "clarifying_question"
    for needle in (PO, SO, SECOND[0], SECOND[1]):
        assert needle not in draft["body_text"]
        assert needle not in human_text(run.requests[-1]).split("<untrusted_email>")[0]


async def test_two_open_orders_and_a_named_reference_are_answered_as_before(
    intake: IntakeEnv,
) -> None:
    run = await drive(
        intake,
        f"Hello,\n\nWhere is order {PO}?\n",
        script=[call("list_orders"), call("get_order", ref=PO), FINISH],
        facts={},
        mcp=drafting_mcp(env_tmp(intake), second_order=SECOND, delivered=False),
        answers=[draft_payload([paragraph("order_status", f"Order {PO} is in production.")])],
    )
    assert run.result.review_reason != "needs_info"
    assert [x for x in lines_of(run) if x.startswith("[tool:")]
