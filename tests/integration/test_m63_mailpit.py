# ruff: noqa: PT018, E501
"""M6.3 against the live dev Mailpit (v1.34.1, part of `make up` / `make up-lite`): the SMTP
adapter, threading and disclosure of a sent reply, and the SLA holding reply really sent.

These tests never skip: if Mailpit is unreachable they FAIL with a message that says so.
They belong to `make check`: Mailpit is a core compose service (no profile), like the Postgres and
Valkey the other integration tests already need, and nothing here needs Odoo, a model or the
network (SMTP goes to 127.0.0.1). Messages are found and deleted by a unique ticket reference
in the subject; the inbox is never wiped.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest

from common.config import Settings
from fakes.intake_env import IntakeEnv
from fakes.m61_env import cleanup, drive, own_sender
from fakes.m63_env import (
    REPO,
    SENDER,
    Late,
    Mailpit,
    outbound_messages_of,
    unique_ref,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def mailpit() -> Mailpit:
    return Mailpit.from_env().require_up()


def smtp_adapter() -> Any:
    settings = Settings(_env_file=REPO / ".env")  # pyright: ignore[reportCallIssue]
    host = settings.smtp_host or "127.0.0.1"
    port = settings.smtp_port if settings.smtp_host else 11025
    return Late("agent.outbound_smtp").SmtpOutboundMail(host, port, settings.smtp_from)


@pytest.fixture
def swept(mailpit: Mailpit) -> Iterator[list[str]]:
    """Refs whose messages are deleted at the end of the test."""
    refs: list[str] = []
    yield refs
    for ref in refs:
        mailpit.delete(f'subject:"{ref}"')
    cleanup()


async def test_mailpit_is_reachable_and_the_adapter_reads_the_settings(mailpit: Mailpit) -> None:
    assert mailpit.require_up().base.startswith("http://")
    adapter = smtp_adapter()
    assert type(adapter).__name__ == "SmtpOutboundMail"


async def test_a_sent_mail_arrives_in_mailpit_with_threading_and_the_returned_message_id(
    mailpit: Mailpit, swept: list[str]
) -> None:
    from agent.outbound import OutboundEmail

    ref = unique_ref()
    swept.append(ref)
    returned = await smtp_adapter().send(
        OutboundEmail(
            to=SENDER,
            subject=f"[{ref}] Re: Your shipment",
            body_text="Your order is on its way.\nThis reply was written by an AI assistant."
            " Reply with the word HUMAN to reach a person.",
            in_reply_to="<buyer-77@nordhavn.example>",
            references=("<buyer-70@nordhavn.example>", "<buyer-77@nordhavn.example>"),
            ticket_id=uuid4(),
        )
    )
    (found,) = mailpit.of_ticket(ref)
    detail = mailpit.message(found["ID"])
    headers = mailpit.headers(found["ID"])
    assert [a["Address"] for a in detail["To"]] == [SENDER]
    assert detail["Subject"] == f"[{ref}] Re: Your shipment"
    assert headers["In-Reply-To"] == ["<buyer-77@nordhavn.example>"]
    assert headers["References"] == ["<buyer-70@nordhavn.example> <buyer-77@nordhavn.example>"]
    assert headers["Message-Id"] == [returned]
    assert "HUMAN" in detail["Text"] and "AI assistant" in detail["Text"]


async def test_an_unreachable_server_raises_outbound_failed_and_sends_nothing() -> None:
    from agent.outbound import OutboundEmail

    adapter = Late("agent.outbound_smtp").SmtpOutboundMail(
        "127.0.0.1", 1, "support@harborline.example"
    )
    with pytest.raises(Late("agent.outbound").OutboundFailed):
        await adapter.send(OutboundEmail(to=SENDER, subject="s", body_text="b", ticket_id=uuid4()))


# --- a run's reply, end to end through the graph and the adapter ------------------------------------
async def test_a_reply_of_a_run_reaches_the_verified_address_threaded_and_disclosed(
    intake: IntakeEnv, mailpit: Mailpit, swept: list[str]
) -> None:
    d = await drive(
        intake,
        "Hello,\n\nWhere is our order with PO NH-4471?\n",
        mid="mp-order-1",
        autonomy="L1",
        outbound=smtp_adapter(),
        # a Reply-To that differs from From must never redirect a reply
        extra_headers={"Reply-To": "someone.else@elsewhere.example"},
    )
    ticket = await intake.ticket(d.ids["ticket_id"])
    swept.append(ticket.ref)
    (found,) = mailpit.of_ticket(ticket.ref)
    detail = mailpit.message(found["ID"])
    headers = mailpit.headers(found["ID"])
    assert [a["Address"] for a in detail["To"]] == [own_sender(intake)]
    assert f"[{ticket.ref}]" in detail["Subject"]
    assert headers["In-Reply-To"] == [d.ids["rfc_message_id"]]
    assert d.ids["rfc_message_id"] in headers["References"][0]
    assert "AI" in detail["Text"] and "HUMAN" in detail["Text"]
    (stored,) = await outbound_messages_of(intake, d.ids["ticket_id"])
    assert headers["Message-Id"] == [stored["message_id"]]  # the thread the buyer answers onto
    assert (await intake.ticket(d.ids["ticket_id"])).status == "resolved"


async def test_a_held_reply_sends_nothing_to_mailpit(
    intake: IntakeEnv, mailpit: Mailpit, swept: list[str]
) -> None:
    d = await drive(
        intake,
        "Hello,\n\nWhere is our order with PO NH-4471?\n",
        mid="mp-order-l0",
        autonomy="L0",
        outbound=smtp_adapter(),
    )
    ticket = await intake.ticket(d.ids["ticket_id"])
    swept.append(ticket.ref)
    assert mailpit.of_ticket(ticket.ref) == []
    assert (ticket.status, ticket.status_reason) == ("human_review", "autonomy_review")


# --- the SLA holding reply really sends (M5.6 through the same adapter) ---------------------------------
async def test_the_sla_holding_reply_goes_through_the_adapter_into_mailpit(
    mailpit: Mailpit, swept: list[str]
) -> None:
    from fakes.m56_env import DUE_AT, SlaWorld

    sla = SlaWorld.open()
    try:
        req = await sla.request()
        row = await sla.ticket_row(req.ticket_id)
        ref = f"HL-#{row['ticket_no']}"
        swept.append(ref)
        sla.at(DUE_AT)
        await sla.tick(ctx=sla.ctx(outbound=smtp_adapter()))
        await sla.tick(ctx=sla.ctx(outbound=smtp_adapter()))  # a second run sends nothing more
        (found,) = mailpit.of_ticket(ref)
        detail = mailpit.message(found["ID"])
        headers = mailpit.headers(found["ID"])
        assert [a["Address"] for a in detail["To"]] == [sla.address]
        assert headers["In-Reply-To"] == [req.rfc_id]
        assert headers["References"] == [req.rfc_id]
        (outbound_row,) = await sla.outbound_rows(req.ticket_id)
        assert outbound_row["status"] == "sent" and outbound_row["sent_at"] == DUE_AT
        assert re.search(r"HL-#\d+", detail["Subject"])
    finally:
        await sla.close()


async def test_a_refusing_mail_server_marks_the_holding_reply_failed_and_never_retries() -> None:
    from fakes.m56_env import DUE_AT, SlaWorld

    sla = SlaWorld.open()
    try:
        req = await sla.request()
        sla.at(DUE_AT)
        dead = Late("agent.outbound_smtp").SmtpOutboundMail(
            "127.0.0.1", 1, "support@harborline.example"
        )
        await sla.tick(ctx=sla.ctx(outbound=dead))
        sla.advance(timedelta(hours=1))
        await sla.tick(ctx=sla.ctx(outbound=dead))
        (row,) = await sla.outbound_rows(req.ticket_id)
        assert row["status"] == "failed"
    finally:
        await sla.close()
