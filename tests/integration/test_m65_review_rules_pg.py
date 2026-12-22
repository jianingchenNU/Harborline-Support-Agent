# ruff: noqa: PT018, E501
"""M6.5 rulings 1 and 4, second batch (lead gaps 4 to 7), as behaviour.

4. A handoff ALWAYS ends in `human_review` (owner ruling 1): with `needs_info` (a clarifying
   question) and a handoff the ticket ends `human_review` with the handoff reason and one pool
   notification; a stronger existing review reason (`unverified_sender`, ...) stays, the ticket is
   still `human_review` and the handoff notification and event are still written.
5. "Exactly one open order" is PROVEN, never taken from the model's arguments: only an
   unfiltered, untruncated `list_orders` of the buyer proves it. With two open orders and an
   email that names none, a `list_orders` call with `limit=1` (reached), with a `status`
   filter, or with no `list_orders` call at all, followed by a `get_order` of one of them, ends as
   a clarifying question with no order data. (How the code establishes the full count is the
   implementer's choice.)
6. A reference the email names that is NOT FOUND, from a buyer with two open orders: the
   `[not_found:<reference as written>]` fact reaches the drafter and no data of the buyer's other
   orders does; it is not treated as "no reference".
7. An order named in an EARLIER message of the thread from a verified contact of this buyer counts
   as named; one named only by an unverified sender does not (decision-38 context rule).
"""

from __future__ import annotations

from typing import Any

import pytest

from fakes.eml import FAILING_AUTH_RESULTS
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
    rows,
)
from fakes.sop_env import FINISH, call

pytestmark = pytest.mark.integration

SECOND = ("SO-2026-01843", "NH-4472")
NO_REF = "Hello,\n\nWhere is my order?\n"
NAMED = f"Hello,\n\nWhere is order {PO}?\n"
ORDER_NUMBERS = (PO, SO, *SECOND)


def two_open(intake: IntakeEnv) -> Any:
    return drafting_mcp(env_tmp(intake), second_order=SECOND, delivered=False)


def two_open_one_delivered(intake: IntakeEnv) -> Any:
    """SO-2026-01842 is DELIVERED (the default milestone), SO-2026-01843 is open."""
    return drafting_mcp(env_tmp(intake), second_order=SECOND)


def answer(text: str = "Which order do you mean?", handoff: str | None = None) -> dict[str, Any]:
    return draft_payload([paragraph("order_status", text)], handoff=handoff)


def tool_lines(run: Any) -> list[str]:
    return [x for x in human_text(run.requests[-1]).splitlines() if x.startswith("[tool:")]


def outside_email(run: Any) -> str:
    return human_text(run.requests[-1]).split("<untrusted_email>")[0]


async def handoff_notifications(intake: IntakeEnv, ticket_id: Any) -> list[dict[str, Any]]:
    return await rows(
        intake,
        "SELECT recipient, kind FROM app.notifications WHERE ticket_id = :t AND kind = 'handoff'",
        t=ticket_id,
    )


async def handoff_events(intake: IntakeEnv, ticket_id: Any) -> list[Any]:
    return [e for e in await intake.events_of(ticket_id) if e.type == "ticket.handoff"]


# --- 4. a handoff always ends in human_review -----------------------------------------------------------
@pytest.mark.parametrize("reason", ["conflicting_records", "missing_data", "needs_specialist"])
async def test_needs_info_with_a_handoff_ends_in_human_review_with_the_handoff_reason(
    intake: IntakeEnv, reason: str
) -> None:
    run = await drive(
        intake,
        NO_REF,
        script=[call("list_orders"), FINISH],
        facts={},
        mcp=two_open(intake),
        answers=[answer("Which order do you mean? A colleague will follow up.", reason)],
    )
    tid = run.ids["ticket_id"]
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", reason)
    assert await handoff_notifications(intake, tid) == [
        {"recipient": "pool:specialist", "kind": "handoff"}
    ]
    assert len(await handoff_events(intake, tid)) == 1


async def test_a_stronger_review_reason_stays_and_the_handoff_is_still_written(
    intake: IntakeEnv,
) -> None:
    run = await drive(
        intake,
        NAMED,
        auth=FAILING_AUTH_RESULTS,  # unverified sender: human_review / unverified_sender
        answers=[answer("Please write to us from your registered address.", "needs_specialist")],
    )
    tid = run.ids["ticket_id"]
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "unverified_sender")
    assert await handoff_notifications(intake, tid) == [
        {"recipient": "pool:specialist", "kind": "handoff"}
    ]
    (event,) = await handoff_events(intake, tid)
    assert event.payload["reason"] == "needs_specialist"


# --- 5. one open order is proven by an unfiltered, untruncated list -------------------------------------
@pytest.mark.parametrize(
    "script",
    [
        pytest.param(
            [call("list_orders", limit=1), call("get_order", ref=PO), FINISH], id="limit_reached"
        ),
        pytest.param(
            [call("list_orders", status="SHIPPED"), call("get_order", ref=PO), FINISH],
            id="status_filter",
        ),
        pytest.param(
            [call("list_orders", since="2026-12-01T00:00:00Z"), call("get_order", ref=PO), FINISH],
            id="since_filter",
        ),
        pytest.param([call("get_order", ref=PO), FINISH], id="no_list_orders_call"),
    ],
)
async def test_a_list_that_does_not_prove_one_open_order_is_a_clarifying_question_without_order_data(
    intake: IntakeEnv, script: list[Any]
) -> None:
    run = await drive(
        intake, NO_REF, script=script, facts={}, mcp=two_open(intake), answers=[answer()]
    )
    assert run.result.review_reason == "needs_info"
    assert (run.ticket.status, run.ticket.status_reason) == ("awaiting_customer", "needs_info")
    assert tool_lines(run) == [], "no order data reaches the drafter"
    (draft,) = await drafts_if_table(intake, run.ids["ticket_id"])
    assert draft["kind"] == "clarifying_question"
    for needle in ORDER_NUMBERS:
        assert needle not in draft["body_text"] and needle not in outside_email(run)


CANCELLED_PO = "NH-4102"


async def no_ref_run(intake: IntakeEnv, mcp: Any, fetched: str, answers: list[Any]) -> Any:
    return await drive(
        intake,
        NO_REF,
        script=[call("list_orders"), call("get_order", ref=fetched), FINISH],
        facts={},
        mcp=mcp,
        answers=answers,
    )


async def assert_asks_which_order(intake: IntakeEnv, run: Any) -> None:
    assert run.result.review_reason == "needs_info"
    assert (run.ticket.status, run.ticket.status_reason) == ("awaiting_customer", "needs_info")
    assert tool_lines(run) == []
    (draft,) = await drafts_if_table(intake, run.ids["ticket_id"])
    assert draft["kind"] == "clarifying_question"
    for needle in (PO, SO, CANCELLED_PO, "SO-2026-01500", *SECOND):
        assert needle not in draft["body_text"]
        assert needle not in outside_email(run)


# --- 4 (corrected). candidates = open orders, else DELIVERED orders; a cancelled one never --------------
# The buyer's list (complete, unfiltered): SO-2026-01842 / NH-4471 (delivered by default),
# SO-2026-01500 / NH-4102 (CANCELLED), and per case a second order SO-2026-01843 / NH-4472.
async def test_zero_open_and_one_delivered_order_fetched_stands_and_is_named(
    intake: IntakeEnv,
) -> None:
    run = await no_ref_run(
        intake,
        drafting_mcp(env_tmp(intake)),  # the default order is delivered, nothing else is open
        PO,
        [draft_payload([paragraph("order_status", f"Your order {PO} was delivered.")])],
    )
    assert run.result.review_reason != "needs_info"
    assert tool_lines(run), "the one delivered order's data reaches the drafter"
    (draft,) = await drafts_if_table(intake, run.ids["ticket_id"])
    assert draft["kind"] != "clarifying_question" and PO in draft["body_text"]


async def test_zero_open_and_one_delivered_order_but_the_model_fetched_the_cancelled_one_asks(
    intake: IntakeEnv,
) -> None:
    run = await no_ref_run(intake, drafting_mcp(env_tmp(intake)), CANCELLED_PO, [answer()])
    await assert_asks_which_order(intake, run)


async def test_zero_open_and_two_delivered_orders_asks_which_order(intake: IntakeEnv) -> None:
    mcp = drafting_mcp(env_tmp(intake), second_order=SECOND, second_status="DELIVERED")
    run = await no_ref_run(intake, mcp, PO, [answer()])
    await assert_asks_which_order(intake, run)


async def test_one_open_and_one_delivered_order_but_the_model_fetched_the_delivered_one_asks(
    intake: IntakeEnv,
) -> None:
    """The open order is the only candidate: answering about the delivered one is not allowed."""
    run = await no_ref_run(intake, two_open_one_delivered(intake), PO, [answer()])
    await assert_asks_which_order(intake, run)


async def test_one_open_and_one_delivered_order_fetched_the_open_one_stands(
    intake: IntakeEnv,
) -> None:
    run = await no_ref_run(
        intake,
        two_open_one_delivered(intake),
        SECOND[1],
        [draft_payload([paragraph("order_status", f"Your order {SECOND[1]} is in production.")])],
    )
    assert run.result.review_reason != "needs_info"
    assert tool_lines(run), "the one open order's data reaches the drafter"
    (draft,) = await drafts_if_table(intake, run.ids["ticket_id"])
    assert draft["kind"] != "clarifying_question" and SECOND[1] in draft["body_text"]


@pytest.mark.parametrize("fetched", [PO, CANCELLED_PO], ids=["base", "other_cancelled"])
async def test_only_cancelled_orders_asks_which_order(intake: IntakeEnv, fetched: str) -> None:
    mcp = drafting_mcp(env_tmp(intake), base_status="CANCELLED")
    run = await no_ref_run(intake, mcp, fetched, [answer()])
    await assert_asks_which_order(intake, run)


async def test_an_unfiltered_untruncated_list_with_one_open_order_still_proves_it(
    intake: IntakeEnv,
) -> None:
    run = await drive(
        intake,
        NO_REF,
        script=[call("list_orders"), call("get_order", ref=PO), FINISH],
        facts={},
        mcp=drafting_mcp(env_tmp(intake), delivered=False),
        answers=[draft_payload([paragraph("order_status", f"Your order {PO} is in production.")])],
    )
    assert run.result.review_reason != "needs_info"
    assert tool_lines(run), "the one open order's data reaches the drafter"


# --- 6. a reference that is not found is not "no reference" ---------------------------------------------
async def test_a_not_found_reference_with_two_open_orders_reaches_the_drafter_alone(
    intake: IntakeEnv,
) -> None:
    run = await drive(
        intake,
        "Hello,\n\nWhat is the status of order NH-9999?\n",
        script=[call("list_orders"), call("get_order", ref="NH-9999"), FINISH],
        facts={},
        mcp=two_open(intake),
        answers=[answer("Order NH-9999 could not be found for your account.")],
    )
    lines = human_text(run.requests[-1]).splitlines()
    assert "[not_found:NH-9999]" in lines
    assert tool_lines(run) == []
    for needle in ORDER_NUMBERS:
        assert needle not in outside_email(run), "no data of the buyer's other orders"


# --- 7. an order named earlier in the thread counts only from a verified contact -----------------------
async def test_an_order_named_earlier_by_a_verified_contact_counts_as_named(
    intake: IntakeEnv,
) -> None:
    mcp = two_open(intake)
    first = await drive(
        intake, NAMED, mid="th-1", mcp=mcp, answers=[answer(f"Order {PO} is in production.")]
    )
    ticket = await intake.ticket(first.ids["ticket_id"])
    run = await drive(
        intake,
        "Hello,\n\nAny update?\n",
        mid="th-2",
        ticket=ticket,
        script=[call("list_orders"), call("get_order", ref=PO), FINISH],
        facts={},
        mcp=two_open(intake),
        answers=[draft_payload([paragraph("order_status", f"Order {PO} is in production.")])],
    )
    assert run.ids["ticket_id"] == first.ids["ticket_id"]
    assert run.result.review_reason != "needs_info"
    assert tool_lines(run), "the named order's data reaches the drafter"


async def test_an_order_named_only_by_an_unverified_sender_does_not_count(
    intake: IntakeEnv,
) -> None:
    first = await drive(
        intake,
        NO_REF,
        mid="uv-1",
        mcp=two_open(intake),
        script=[call("list_orders"), FINISH],
        facts={},
        answers=[answer()],
    )
    ticket = await intake.ticket(first.ids["ticket_id"])
    await drive(
        intake,
        NAMED,
        mid="uv-2",
        ticket=ticket,
        auth=FAILING_AUTH_RESULTS,
        answers=[answer("Please write from your registered address.")],
    )
    run = await drive(
        intake,
        NO_REF,
        mid="uv-3",
        ticket=ticket,
        script=[call("list_orders"), call("get_order", ref=PO), FINISH],
        facts={},
        mcp=two_open(intake),
        answers=[answer()],
    )
    assert run.result.review_reason == "needs_info"
    assert tool_lines(run) == []
    assert PO not in outside_email(run)
