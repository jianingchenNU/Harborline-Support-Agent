# ruff: noqa: PT018, E501
"""features/09 and features/01 (M6.3): sending, the send gate by autonomy, the rate limit.

Bound here:
- 09 "Outbound email threading and disclosure", "Buyer asks for a human", "Autonomy L0 holds
  replies for review";
- 01 "Reply rate limit protects against mail loops";
- 01 "Automatic emails never get a reply" again (the M3.2 binding in test_intake.py stays), now
  against the live dev Mailpit through the real SMTP adapter: nothing may arrive there.

They run the real pipeline on the intake env (dev Postgres in one rolled-back transaction, fake
models, the recording outbound port) except the Mailpit scenario, which sends through the SMTP
adapter. Interface and rulings: `fakes/m63_env.py`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from pytest_bdd import given, parsers, scenario, then, when

from common.config import Settings
from fakes.intake_env import IntakeEnv
from fakes.m61_env import Drafted, cleanup, drive, own_sender
from fakes.m63_env import (
    REPO,
    Late,
    Mailpit,
    events_of_type,
    outbound_messages_of,
    reply_rows,
    rows,
    seed_automatic_replies,
    sent_mail,
    ticket_row,
)

F01, F09 = "01_intake.feature", "09_reply_generation.feature"
BODY = "Hello,\n\nWhere is our order with PO NH-4471?\n"


@scenario(F09, "Outbound email threading and disclosure")
def test_outbound_threading_and_disclosure() -> None: ...


@scenario(F09, "Buyer asks for a human")
def test_buyer_asks_for_a_human() -> None: ...


@scenario(F09, "Autonomy L0 holds replies for review")
def test_autonomy_l0_holds_replies() -> None: ...


@scenario(F01, "Reply rate limit protects against mail loops")
def test_reply_rate_limit() -> None: ...


@scenario(F01, "Automatic emails never get a reply")
def test_automatic_emails_get_no_reply_in_mailpit() -> None: ...


@pytest.fixture(autouse=True)
def _cleanup() -> Iterator[None]:
    yield
    cleanup()


def level_of(ctx: dict[str, Any]) -> str:
    return str(ctx.get("autonomy_level", "L1"))


# --- 01 Background (the intake form of the buyer and contact) -----------------------------------------
@given(
    parsers.parse(
        'the ERP is seeded with buyer "{company}" (buyer_id "{buyer}", currency "{currency}")'
    )
)
def _erp_seeded(ctx: dict[str, Any], company: str, buyer: str, currency: str) -> None:
    ctx.update(company=company, buyer=buyer, currency=currency)


@given(parsers.parse('buyer "{buyer}" has a verified contact "{email}"'))
def _verified_contact(ctx: dict[str, Any], buyer: str, email: str) -> None:
    assert buyer == ctx["buyer"]
    ctx["contact"] = email


@given("the email webhook secret is configured")
def _secret(intake: IntakeEnv) -> None:
    assert len(intake.secret.encode()) >= 32


# --- 09 Outbound email threading and disclosure -------------------------------------------------------------
@when(parsers.parse('a reply is sent for ticket "{ref}"'))
def _reply_is_sent(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], ref: str
) -> None:
    ticket = run(
        intake.add_ticket(
            ticket_no=int(ref.removeprefix("HL-#")),
            status="awaiting_customer",
            buyer_id=ctx["buyer"],
            primary_intent="order_status",
        )
    )
    result: Drafted = run(drive(intake, BODY, mid="bdd-thread", ticket=ticket, autonomy="L1"))
    assert len(sent_mail(intake)) == 1, "no reply was sent"
    ctx.update(result=result, ticket=ticket, email=sent_mail(intake)[0])


@then(parsers.parse('the subject contains "{token}"'))
def _subject_contains(ctx: dict[str, Any], token: str) -> None:
    assert token in ctx["email"].subject


@then("In-Reply-To equals the buyer's last Message-ID")
def _in_reply_to(ctx: dict[str, Any]) -> None:
    result: Drafted = ctx["result"]
    assert ctx["email"].in_reply_to == result.ids["rfc_message_id"]
    assert ctx["email"].references[-1] == result.ids["rfc_message_id"]
    assert ctx["email"].to == own_sender(result.env)  # this test's own verified address


@then(
    parsers.parse(
        'the signature discloses AI assistance and how to reach a human by replying "{word}"'
    )
)
def _signature(ctx: dict[str, Any], word: str) -> None:
    body: str = ctx["email"].body_text
    assert re.search(r"\bAI\b", body) and word in body
    assert re.search(r"repl(y|ying)", body, re.IGNORECASE)


# --- 09 Buyer asks for a human ----------------------------------------------------------------------------------
@when(parsers.parse('the buyer replies "{word}"'))
def _buyer_replies(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], word: str
) -> None:
    first: Drafted = run(drive(intake, BODY, mid="bdd-human-0", autonomy="L1"))
    (out,) = run(outbound_messages_of(intake, first.ids["ticket_id"]))  # our reply, in the thread
    asked: Drafted = run(
        drive(intake, f"{word}\n", mid="bdd-human-1", autonomy="L1", in_reply_to=out["message_id"])
    )
    assert asked.ids["ticket_id"] == first.ids["ticket_id"]
    ctx.update(first=first, asked=asked, thread=out["message_id"])


@then("the ticket is assigned to the specialist queue")
def _specialist_queue(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    ticket_id = ctx["first"].ids["ticket_id"]
    row = run(ticket_row(intake, ticket_id))
    assert (row["status"], row["status_reason"]) == ("human_review", "human_requested")
    assert "human_requested" in row["flags"]
    notes = run(
        rows(
            intake,
            "SELECT recipient FROM app.notifications WHERE ticket_id = :t AND kind = 'human_requested'",
            t=ticket_id,
        )
    )
    assert [n["recipient"] for n in notes] == ["pool:specialist"]
    assert len(run(events_of_type(intake, ticket_id, "ticket.human_requested"))) == 1


@then("the agent sends no further automatic replies on this ticket")
def _no_further_replies(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    assert sent_mail(intake) == []  # the HUMAN message itself got no reply
    later: Drafted = run(
        drive(
            intake,
            "Any news on PO NH-4471?\n",
            mid="bdd-human-2",
            autonomy="L3",
            in_reply_to=ctx["thread"],
        )
    )
    assert later.ids["ticket_id"] == ctx["first"].ids["ticket_id"]
    assert sent_mail(intake) == [] and later.requests == []
    assert len(run(reply_rows(intake, later.ids["ticket_id"]))) == 1  # only the first run's


# --- 09 Autonomy L0 ----------------------------------------------------------------------------------------------------
@when("an order status email is processed")
def _order_status_email(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    ctx["result"] = run(
        drive(
            intake,
            BODY,
            mid="bdd-l0",
            autonomy=ctx["autonomy_for"],
            expect=("processed", "parked", "human_review"),
        )
    )


@then(
    parsers.re(
        r'a draft is created and the ticket status is "(?P<status>[a-z_]+)" with reason "(?P<reason>[a-z_]+)"$'
    )
)
def _draft_and_status(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], status: str, reason: str
) -> None:
    result: Drafted = ctx["result"]
    assert [d["kind"] for d in result.drafts] == ["reply"] and result.drafts[0]["status"] == "held"
    row = run(ticket_row(intake, result.ids["ticket_id"]))
    assert (row["status"], row["status_reason"]) == (status, reason)


@then("no email is sent")
def _no_email(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    result: Drafted = ctx["result"]
    assert sent_mail(intake) == []
    assert run(reply_rows(intake, result.ids["ticket_id"])) == []


# --- 01 Reply rate limit ------------------------------------------------------------------------------------------------
@given(
    parsers.parse('{n:d} automatic replies were sent to "{address}" in the last 24 hours'),
)
def _replies_sent(intake: IntakeEnv, run: Callable[[Any], Any], n: int, address: str) -> None:
    run(seed_automatic_replies(intake, address, n, hours_ago=1.0))


@when(parsers.parse('a new email from "{address}" would be auto-answered'))
def _would_be_answered(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], address: str
) -> None:
    ctx["result"] = run(
        drive(
            intake,
            BODY,
            mid="bdd-rate",
            sender=address,
            autonomy="L1",
            expect=("processed", "parked", "human_review"),
        )
    )


@then(parsers.parse('the reply is held for human review with reason "{reason}"'))
def _held_with_reason(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], reason: str
) -> None:
    result: Drafted = ctx["result"]
    row = run(ticket_row(intake, result.ids["ticket_id"]))
    assert (row["status"], row["status_reason"]) == ("human_review", reason)
    assert sent_mail(intake) == [] and result.drafts[0]["status"] == "held"
    (held,) = run(events_of_type(intake, result.ids["ticket_id"], "draft.held"))
    assert held["payload"]["reason"] == reason


# --- 01 Automatic emails never get a reply (against Mailpit) --------------------------------------------------------
@pytest.fixture
def mailpit() -> Mailpit:
    return Mailpit.from_env().require_up()


@when(parsers.parse('an email arrives with header "{header}" value "{value}"'))
def _auto_email(
    intake: IntakeEnv,
    run: Callable[[Any], Any],
    mailpit: Mailpit,
    ctx: dict[str, Any],
    header: str,
    value: str,
) -> None:
    settings = Settings(_env_file=REPO / ".env")  # pyright: ignore[reportCallIssue]
    host = settings.smtp_host or "127.0.0.1"
    port = settings.smtp_port if settings.smtp_host else 11025
    smtp = Late("agent.outbound_smtp").SmtpOutboundMail(host, port, settings.smtp_from)
    result: Drafted = run(
        drive(
            intake,
            BODY,
            mid=f"bdd-auto-{header.lower()}",
            extra_headers={header: value},
            outbound=smtp,
            autonomy="L3",
            expect=("processed", "parked", "human_review"),
        )
    )
    ticket = run(intake.ticket(result.ids["ticket_id"]))
    ctx.update(result=result, ref=ticket.ref)
    try:
        ctx["mailpit_count"] = len(mailpit.of_ticket(ticket.ref))
    finally:
        mailpit.delete(f'subject:"{ticket.ref}"')


@then(parsers.parse('the ticket is closed with reason "{reason}"'))
def _closed_with_reason(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], reason: str
) -> None:
    row = run(ticket_row(intake, ctx["result"].ids["ticket_id"]))
    assert (row["status"], row["status_reason"]) == ("closed", reason)


@then("no outbound email is sent")
def _no_outbound_email(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    ticket_id = ctx["result"].ids["ticket_id"]
    assert ctx["mailpit_count"] == 0  # nothing reached the mail server
    assert run(reply_rows(intake, ticket_id)) == []
    assert run(outbound_messages_of(intake, ticket_id)) == []
